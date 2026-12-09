"""
webapp/cirurgia_db.py — Bloco cirúrgico.

Cada cirurgia (um "caso") guarda tudo o que acontece com o animal no bloco:

  * Agenda: procedimento, dia e hora, sala/mesa, duração estimada, valor.
  * Equipe: cirurgião(ã), anestesista, auxiliares, volante — com CRMV.
  * Pré-operatório: jejum, exames (com resultado e anexo), risco ASA, peso no
    dia, avaliação clínica, alergias e o termo de autorização (PDF para
    assinar + upload do termo assinado).
  * Anestesia e materiais: cada fármaco/fio/material com dose, via, horário e
    quem aplicou. Se vier do estoque da clínica, dá baixa (uso); apagar o
    lançamento devolve (entrada).
  * Trans-operatório: monitoração (FC, FR, SpO2, ETCO2, PA, temperatura,
    plano anestésico, fluido) e os tempos (sala, indução, incisão, fim,
    extubação, alta do bloco) com cronômetro.
  * Descrição cirúrgica, pós-operatório (orientações, receita, retornos,
    destino), relatório e termo em PDF, ticket e registro no prontuário
    (public.surgeries, aba "Cirurgias" da ficha do pet).

Horários: o banco guarda em UTC; aqui tudo é mostrado e digitado no horário de
Brasília (UTC−3).
"""

import base64
import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from . import db

log = logging.getLogger(__name__)

BRT = timezone(timedelta(hours=-3))

STATUS = {
    # chave: (rótulo, classe da pílula, ícone)
    "agendada":    ("Agendada",        "pill-blue",  "bi-calendar-event"),
    "preop":       ("Pré-operatório",  "pill-amber", "bi-clipboard2-check"),
    "cirurgia":    ("Em cirurgia",     "pill-red",   "bi-heart-pulse"),
    "recuperacao": ("Recuperação",     "pill-soft",  "bi-lungs"),
    "alta":        ("Alta do bloco",   "pill-green", "bi-door-open"),
    "cancelada":   ("Cancelada",       "pill-gray",  "bi-x-circle"),
}
FLUXO = ["agendada", "preop", "cirurgia", "recuperacao", "alta"]
ATIVOS = ("preop", "cirurgia", "recuperacao")

PROCEDIMENTOS = [
    "Orquiectomia (castração de macho)",
    "Ovariosalpingohisterectomia — OSH (castração de fêmea)",
    "OSH terapêutica (piometra)",
    "Mastectomia unilateral total",
    "Mastectomia regional / parcial",
    "Nodulectomia",
    "Biópsia excisional",
    "Profilaxia dentária (tartarectomia)",
    "Extração dentária",
    "Cesariana",
    "Osteossíntese",
    "Estabilização de ruptura de ligamento cruzado",
    "Colocefalectomia",
    "Amputação de membro",
    "Enterotomia",
    "Enterectomia com anastomose",
    "Gastrotomia (corpo estranho)",
    "Cistotomia",
    "Esplenectomia",
    "Celiotomia exploratória",
    "Herniorrafia",
    "Correção de prolapso",
    "Enucleação",
    "Flap de terceira pálpebra",
    "Correção de entrópio",
    "Otohematoma",
    "Caudectomia",
    "Dermorrafia / sutura de ferida",
]

FUNCOES = {
    "cirurgiao":      "Cirurgião(ã)",
    "anestesista":    "Anestesista",
    "aux_anestesia":  "Auxiliar de anestesia",
    "auxiliar":       "Auxiliar",
    "instrumentador": "Instrumentador(a)",
    "volante":        "Volante",
}

ASA = {
    "I":   "ASA I — paciente saudável",
    "II":  "ASA II — doença sistêmica leve",
    "III": "ASA III — doença sistêmica grave",
    "IV":  "ASA IV — doença grave, risco de vida constante",
    "V":   "ASA V — moribundo, pouca chance sem a cirurgia",
}

EXAMES_PADRAO = ["Hemograma", "Bioquímico (ALT, FA, ureia, creatinina)", "Glicemia", "Proteínas totais / albumina",
                 "Coagulograma", "Eletrocardiograma", "Ecocardiograma", "Raio-X de tórax", "Ultrassonografia abdominal",
                 "Urinálise", "Teste rápido FIV/FeLV"]
EXAME_STATUS = {
    "solicitado": ("Aguardando", "pill-amber"),
    "normal":     ("Normal",     "pill-green"),
    "alterado":   ("Alterado",   "pill-red"),
    "dispensado": ("Dispensado", "pill-gray"),
}

# Fármacos da anestesia e itens da cirurgia (fios e materiais).
ITENS = {
    # tipo: (rótulo, ícone, pílula, grupo)
    "mpa":         ("Medicação pré-anestésica (MPA)", "bi-capsule",        "pill-blue",  "anestesia"),
    "inducao":     ("Indução",                        "bi-moon-stars",     "pill-blue",  "anestesia"),
    "manutencao":  ("Manutenção",                     "bi-wind",           "pill-blue",  "anestesia"),
    "bloqueio":    ("Bloqueio local / locorregional", "bi-crosshair",      "pill-soft",  "anestesia"),
    "analgesia":   ("Analgesia",                      "bi-bandaid",        "pill-soft",  "anestesia"),
    "antibiotico": ("Antibiótico profilático",        "bi-shield-plus",    "pill-soft",  "anestesia"),
    "emergencia":  ("Emergência",                     "bi-lightning",      "pill-red",   "anestesia"),
    "outro":       ("Outro fármaco",                  "bi-droplet",        "pill-gray",  "anestesia"),
    "fio":         ("Fio de sutura",                  "bi-slash-lg",       "pill-amber", "material"),
    "material":    ("Material",                       "bi-box-seam",       "pill-amber", "material"),
}
TIPOS_ANESTESIA = [k for k, v in ITENS.items() if v[3] == "anestesia"]
TIPOS_MATERIAL = [k for k, v in ITENS.items() if v[3] == "material"]
VIAS = ["Intravenosa (IV)", "Intramuscular (IM)", "Subcutânea (SC)", "Inalatória", "Epidural", "Intradérmica / infiltrativa",
        "Perineural", "Intraperitoneal", "Tópica", "Oral (VO)", "Intraóssea"]
MANUTENCAO = ["Inalatória (isoflurano)", "Inalatória (sevoflurano)", "Anestesia total intravenosa (TIVA)",
              "Anestesia parcial intravenosa (PIVA)", "Dissociativa", "Sedação + anestesia local", "Epidural / raquianestesia"]
VIA_AEREA = ["Intubação orotraqueal", "Máscara facial", "Máscara laríngea / supraglótico", "Sem via aérea avançada"]
PLANOS = ["Superficial", "Adequado (plano cirúrgico)", "Profundo", "Muito profundo"]
FIOS = ["Nylon 2-0", "Nylon 3-0", "Nylon 4-0", "Poliglactina 910 (Vicryl) 0", "Poliglactina 910 (Vicryl) 2-0",
        "Poliglactina 910 (Vicryl) 3-0", "Polidioxanona (PDS) 2-0", "Polidioxanona (PDS) 3-0", "Poliglecaprone (Monocryl) 3-0",
        "Categute cromado 2-0", "Algodão 2-0"]

TEMPOS = [
    # coluna, rótulo, ícone
    ("room_in_at",         "Entrada na sala",               "bi-door-closed"),
    ("induction_at",       "Indução anestésica",            "bi-moon-stars"),
    ("incision_at",        "Início da cirurgia (incisão)",  "bi-scissors"),
    ("surgery_end_at",     "Fim da cirurgia",               "bi-check2-square"),
    ("extubation_at",      "Extubação / recuperação",       "bi-lungs"),
    ("block_discharge_at", "Alta do bloco",                 "bi-door-open"),
]
TEMPOS_COLUNAS = [t[0] for t in TEMPOS]

DESTINOS = {
    "alta":         ("Alta para casa",  "pill-green"),
    "internamento": ("Internamento",    "pill-amber"),
    "obito":        ("Óbito",           "pill-red"),
    "transferido":  ("Transferido",     "pill-gray"),
}

# Sinais monitorados no trans-operatório: coluna, rótulo, unidade, faixa de referência aproximada (cão/gato anestesiado)
SINAIS = [
    ("heart_rate",  "FC",          "bpm",  (60, 160)),
    ("resp_rate",   "FR",          "mpm",  (8, 30)),
    ("spo2",        "SpO₂",        "%",    (95, 100)),
    ("etco2",       "ETCO₂",       "mmHg", (35, 45)),
    ("map",         "PAM",         "mmHg", (60, 100)),
    ("temperature", "Temperatura", "°C",   (36.5, 39.2)),
]

ANEXO_MAX = 10 * 1024 * 1024
ANEXOS_POR_VEZ = 6
TIPO_AGENDA_RETORNO = "Retorno pós-cirúrgico"

_PRONTO = False


def _init():
    global _PRONTO
    if _PRONTO:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.surgical_cases (
                    id uuid primary key default gen_random_uuid(),
                    client_id uuid references public.clients(id) on delete set null,
                    animal_id uuid references public.animals(id) on delete set null,
                    pet_name text not null,
                    species text,
                    tutor_name text,
                    phone text,
                    procedure text not null,
                    procedure_details text,
                    room text,
                    scheduled_at timestamptz not null,
                    duration_min integer,
                    price numeric(12,2),
                    urgent boolean not null default false,
                    status text not null default 'agendada'
                        check (status in ('agendada', 'preop', 'cirurgia', 'recuperacao', 'alta', 'cancelada')),
                    fasting_solid_h numeric(5,1),
                    fasting_water_h numeric(5,1),
                    asa text,
                    asa_emergency boolean not null default false,
                    weight numeric(8,3),
                    heart_rate integer,
                    resp_rate integer,
                    temperature numeric(4,1),
                    tpc text,
                    mucosa text,
                    hydration text,
                    allergies text,
                    preop_notes text,
                    consent_signed boolean not null default false,
                    consent_signed_at timestamptz,
                    consent_by text,
                    anesthesia_type text,
                    airway text,
                    anesthesia_notes text,
                    room_in_at timestamptz,
                    induction_at timestamptz,
                    incision_at timestamptz,
                    surgery_end_at timestamptz,
                    extubation_at timestamptz,
                    block_discharge_at timestamptz,
                    technique text,
                    findings text,
                    complications text,
                    histopath boolean not null default false,
                    histopath_notes text,
                    postop_orders text,
                    prescription_lines text,
                    receita_id text,
                    return_date date,
                    return_time time,
                    stitches_date date,
                    return_appt_id uuid,
                    stitches_appt_id uuid,
                    destination text,
                    hospitalization_id uuid,
                    ticket_id uuid,
                    surgery_record_id uuid,
                    cancel_reason text,
                    finished_at timestamptz,
                    created_by text,
                    created_at timestamptz not null default now(),
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.surgical_team (
                    id uuid primary key default gen_random_uuid(),
                    case_id uuid not null references public.surgical_cases(id) on delete cascade,
                    role text not null,
                    name text not null,
                    crmv text,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.surgical_exams (
                    id uuid primary key default gen_random_uuid(),
                    case_id uuid not null references public.surgical_cases(id) on delete cascade,
                    exam text not null,
                    status text not null default 'solicitado',
                    result text,
                    created_by text,
                    created_at timestamptz not null default now(),
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.surgical_items (
                    id uuid primary key default gen_random_uuid(),
                    case_id uuid not null references public.surgical_cases(id) on delete cascade,
                    kind text not null,
                    name text not null,
                    dose text,
                    route text,
                    given_at timestamptz not null default now(),
                    given_by text,
                    product_id uuid references public.petshop_products(id) on delete set null,
                    product_qty numeric(12,3),
                    charge boolean not null default false,
                    charge_total numeric(12,2),
                    notes text,
                    created_by text,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.surgical_vitals (
                    id uuid primary key default gen_random_uuid(),
                    case_id uuid not null references public.surgical_cases(id) on delete cascade,
                    measured_at timestamptz not null default now(),
                    heart_rate integer,
                    resp_rate integer,
                    spo2 integer,
                    etco2 integer,
                    sys integer,
                    dia integer,
                    map integer,
                    temperature numeric(4,1),
                    plane text,
                    fluid text,
                    notes text,
                    created_by text,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.surgical_attachments (
                    id uuid primary key default gen_random_uuid(),
                    case_id uuid not null references public.surgical_cases(id) on delete cascade,
                    exam_id uuid references public.surgical_exams(id) on delete cascade,
                    kind text not null default 'outro',
                    file_name text not null,
                    mime_type text not null,
                    data bytea not null,
                    caption text,
                    created_by text,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.surgical_events (
                    id uuid primary key default gen_random_uuid(),
                    case_id uuid not null references public.surgical_cases(id) on delete cascade,
                    kind text not null,
                    description text not null,
                    happened_at timestamptz not null default now(),
                    created_by text
                )
            """)
            # Ficha anestésica avulsa (sedação para exame, procedimento sem cirurgia): ver anestesia_db.py.
            cur.execute("alter table public.surgical_cases add column if not exists anesthesia_only boolean not null default false")
            cur.execute("create index if not exists idx_surg_cases_status on public.surgical_cases (status, scheduled_at)")
            cur.execute("create index if not exists idx_surg_cases_animal on public.surgical_cases (animal_id)")
            cur.execute("create index if not exists idx_surg_cases_client on public.surgical_cases (client_id)")
            for t in ("surgical_team", "surgical_exams", "surgical_items", "surgical_vitals", "surgical_attachments",
                      "surgical_events"):
                cur.execute(f"create index if not exists idx_{t}_case on public.{t} (case_id)")
            for t in ("surgical_cases", "surgical_team", "surgical_exams", "surgical_items", "surgical_vitals",
                      "surgical_attachments", "surgical_events"):
                cur.execute(f"alter table public.{t} enable row level security")
        conn.commit()
    _PRONTO = True


# ─── Utilitários ─────────────────────────────────────────────────────────────

def agora():
    return datetime.now(BRT)


def local(dt):
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(BRT)


def fmt_dh(dt):
    d = local(dt)
    return d.strftime("%d/%m/%Y %H:%M") if d else ""


def fmt_h(dt):
    d = local(dt)
    return d.strftime("%H:%M") if d else ""


def iso_local(dt):
    """Valor para <input type=datetime-local>."""
    d = local(dt)
    return d.strftime("%Y-%m-%dT%H:%M") if d else ""


def fmt_duracao(seg):
    if seg is None:
        return ""
    seg = int(seg)
    h, resto = divmod(abs(seg), 3600)
    m = resto // 60
    if h and m:
        return f"{h}h {m:02d}min"
    if h:
        return f"{h}h"
    return f"{m}min" if m else "menos de 1 min"


def brl(v):
    return f"{float(v or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _dec_txt(v):
    if v is None:
        return ""
    return f"{Decimal(v).normalize():f}".replace(".", ",")


def _txt(dados, chave, limite=300):
    return (dados.get(chave) or "").strip()[:limite] or None


def _num(texto, campo, tipo=Decimal, minimo=0, maximo=None):
    t = (str(texto) if texto is not None else "").strip().replace(",", ".")
    if not t:
        return None
    try:
        v = Decimal(t) if tipo is Decimal else int(float(t))
    except Exception:
        raise ValueError(f"{campo}: valor inválido.")
    if minimo is not None and v < minimo:
        raise ValueError(f"{campo} não pode ser menor que {minimo}.")
    if maximo is not None and v > maximo:
        raise ValueError(f"{campo} parece alto demais ({texto}). Confira.")
    return v


def _valor(texto, campo="Valor"):
    """'1.234,56' / 'R$ 80' -> Decimal com 2 casas (ou None)."""
    t = (texto or "").strip().replace("R$", "").replace(" ", "")
    if not t:
        return None
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        v = Decimal(t)
    except Exception:
        raise ValueError(f"{campo} inválido. Ex.: 850,00")
    if v < 0:
        raise ValueError(f"{campo} não pode ser negativo.")
    return v.quantize(Decimal("0.01"))


def _parse_dt(texto):
    texto = (texto or "").strip()
    if not texto:
        return None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M"):
        try:
            return datetime.strptime(texto, fmt).replace(tzinfo=BRT)
        except ValueError:
            continue
    raise ValueError("Dia e hora inválidos. Ex.: 02/12/2026 14:30.")


def _quando(texto):
    """Horário de algo que já aconteceu. Vazio = agora (relógio do banco)."""
    d = _parse_dt(texto)
    if d and d > agora() + timedelta(minutes=5):
        raise ValueError("O horário não pode estar no futuro.")
    return d


def _data(texto, campo):
    texto = (texto or "").strip()
    if not texto:
        return None
    d = db._parse_date(texto)
    if not d:
        raise ValueError(f"{campo}: data inválida.")
    if hasattr(d, "date") and not isinstance(d, date):
        d = d.date()
    return d


def _evento(cur, caso_id, tipo, texto, usuario="", quando=None):
    cur.execute("""insert into public.surgical_events (case_id, kind, description, happened_at, created_by)
                   values (%s::uuid, %s, %s, coalesce(%s, now()), %s)""",
                (caso_id, tipo, texto[:2000], quando, usuario or None))


def _registrar_evento(caso_id, tipo, texto, usuario=""):
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            _evento(cur, caso_id, tipo, texto, usuario)
        conn.commit()


def _feed(c, titulo, detalhe=""):
    """Feed de atividades da equipe (nunca quebra o fluxo)."""
    try:
        from . import atividades
        atividades.registrar("cirurgia", titulo, detalhe=detalhe, id_cliente=c.get("id_cliente") or None,
                             id_animal=c.get("id_animal") or None, link=("cirurgia_ver", {"caso_id": c["id"]}),
                             origem="equipe")
    except Exception:
        log.exception("cirurgia: falha no feed")


def _exec(sql, params):
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
        conn.commit()


# ─── Casos ───────────────────────────────────────────────────────────────────

_SQL_CASO = """
    select c.*, now() as agora_db,
           (select count(*) from public.surgical_vitals v where v.case_id = c.id) as n_sinais,
           (select count(*) from public.surgical_items i where i.case_id = c.id) as n_itens,
           (select string_agg(t.name, ', ' order by t.created_at) from public.surgical_team t
             where t.case_id = c.id and t.role = 'cirurgiao') as cirurgioes,
           (select string_agg(t.name, ', ' order by t.created_at) from public.surgical_team t
             where t.case_id = c.id and t.role = 'anestesista') as anestesistas
      from public.surgical_cases c
"""


def _seg(inicio, fim, agora_db, rodando):
    if not inicio:
        return None
    ate = fim or (agora_db if rodando else None)
    if not ate:
        return None
    return max(int((ate - inicio).total_seconds()), 0)


def _map_caso(r):
    rotulo, classe, icone = STATUS.get(r["status"], ("?", "pill-gray", "bi-dot"))
    agora_db = r.get("agora_db") or datetime.now(timezone.utc)
    ativo = r["status"] in ATIVOS
    prev = local(r["scheduled_at"])
    # Tempo cirúrgico: incisão -> fim. Tempo anestésico: indução -> extubação.
    rodando_cir = bool(r.get("incision_at")) and not r.get("surgery_end_at") and ativo
    fim_anest = r.get("extubation_at") or (None if ativo else (r.get("block_discharge_at") or r.get("surgery_end_at")))
    rodando_anest = bool(r.get("induction_at")) and not fim_anest and ativo
    seg_cir = _seg(r.get("incision_at"), r.get("surgery_end_at"), agora_db, rodando_cir)
    seg_anest = _seg(r.get("induction_at"), fim_anest, agora_db, rodando_anest)
    seg_bloco = _seg(r.get("room_in_at"), r.get("block_discharge_at"), agora_db, ativo)
    tempos = []
    for col, rot, ic in TEMPOS:
        tempos.append({"col": col, "rotulo": rot, "icone": ic, "hora": fmt_h(r.get(col)),
                       "quando": fmt_dh(r.get(col)), "iso": iso_local(r.get(col)), "marcado": bool(r.get(col))})
    destino = DESTINOS.get(r.get("destination") or "")
    hoje = agora().date()
    return {
        "id": str(r["id"]),
        "id_cliente": str(r["client_id"]) if r.get("client_id") else "",
        "id_animal": str(r["animal_id"]) if r.get("animal_id") else "",
        "pet": r["pet_name"], "especie": r.get("species") or "", "tutor": r.get("tutor_name") or "",
        "fone": r.get("phone") or "",
        "procedimento": r["procedure"], "detalhes": r.get("procedure_details") or "",
        "sala": r.get("room") or "",
        "previsto": prev.strftime("%d/%m/%Y %H:%M"), "previsto_hora": prev.strftime("%H:%M"),
        "previsto_dia": prev.strftime("%d/%m"), "previsto_iso": prev.strftime("%Y-%m-%dT%H:%M"),
        "previsto_data": prev.date(),
        "hoje": prev.date() == hoje, "passado": prev.date() < hoje,
        "dia_semana": ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"][prev.weekday()],
        "duracao_min": r.get("duration_min") or "",
        "duracao_txt": fmt_duracao((r.get("duration_min") or 0) * 60) if r.get("duration_min") else "",
        "valor": r.get("price"), "valor_txt": brl(r["price"]) if r.get("price") is not None else "",
        "urgente": r.get("urgent"),
        "status": r["status"], "status_rotulo": rotulo, "status_classe": classe, "status_icone": icone,
        "ativo": ativo, "finalizado": r["status"] == "alta", "cancelado": r["status"] == "cancelada",
        "editavel": r["status"] not in ("alta", "cancelada"),
        # pré-operatório
        "jejum_solido": _dec_txt(r.get("fasting_solid_h")), "jejum_hidrico": _dec_txt(r.get("fasting_water_h")),
        "asa": r.get("asa") or "", "asa_e": r.get("asa_emergency"),
        "asa_txt": ((ASA.get(r.get("asa") or "", r.get("asa") or "")) + (" — emergência (E)" if r.get("asa_emergency") else ""))
                   if r.get("asa") else "",
        "asa_curto": (f"ASA {r['asa']}" + ("E" if r.get("asa_emergency") else "")) if r.get("asa") else "",
        "peso": _dec_txt(r.get("weight")),
        "fc": r.get("heart_rate") if r.get("heart_rate") is not None else "",
        "fr": r.get("resp_rate") if r.get("resp_rate") is not None else "",
        "temperatura": _dec_txt(r.get("temperature")),
        "tpc": r.get("tpc") or "", "mucosas": r.get("mucosa") or "", "hidratacao": r.get("hydration") or "",
        "alergias": r.get("allergies") or "", "obs_preop": r.get("preop_notes") or "",
        "termo_assinado": r.get("consent_signed"), "termo_em": fmt_dh(r.get("consent_signed_at")),
        "termo_por": r.get("consent_by") or "",
        # anestesia
        "anestesia": r.get("anesthesia_type") or "", "via_aerea": r.get("airway") or "",
        "obs_anestesia": r.get("anesthesia_notes") or "",
        # tempos
        "tempos": tempos, "t": {t["col"]: t for t in tempos},
        "seg_cirurgia": seg_cir, "seg_anestesia": seg_anest, "seg_bloco": seg_bloco,
        "rodando_cirurgia": rodando_cir, "rodando_anestesia": rodando_anest,
        "tempo_cirurgia": fmt_duracao(seg_cir) if seg_cir is not None else "",
        "tempo_anestesia": fmt_duracao(seg_anest) if seg_anest is not None else "",
        "tempo_bloco": fmt_duracao(seg_bloco) if seg_bloco is not None else "",
        # descrição
        "tecnica": r.get("technique") or "", "achados": r.get("findings") or "",
        "intercorrencias": r.get("complications") or "",
        "histopato": r.get("histopath"), "histopato_obs": r.get("histopath_notes") or "",
        # pós
        "orientacoes": r.get("postop_orders") or "", "receita_linhas": r.get("prescription_lines") or "",
        "receita_id": r.get("receita_id") or "",
        "retorno": r["return_date"].strftime("%d/%m/%Y") if r.get("return_date") else "",
        "retorno_iso": r["return_date"].isoformat() if r.get("return_date") else "",
        "retorno_hora": r["return_time"].strftime("%H:%M") if r.get("return_time") else "",
        "pontos": r["stitches_date"].strftime("%d/%m/%Y") if r.get("stitches_date") else "",
        "pontos_iso": r["stitches_date"].isoformat() if r.get("stitches_date") else "",
        "retorno_ag": str(r["return_appt_id"]) if r.get("return_appt_id") else "",
        "pontos_ag": str(r["stitches_appt_id"]) if r.get("stitches_appt_id") else "",
        "destino": r.get("destination") or "", "destino_rotulo": destino[0] if destino else "",
        "destino_classe": destino[1] if destino else "",
        "internacao_id": str(r["hospitalization_id"]) if r.get("hospitalization_id") else "",
        "ticket_id": str(r["ticket_id"]) if r.get("ticket_id") else "",
        "prontuario_id": str(r["surgery_record_id"]) if r.get("surgery_record_id") else "",
        "motivo_cancelamento": r.get("cancel_reason") or "",
        "finalizado_em": fmt_dh(r.get("finished_at")),
        "criado_por": r.get("created_by") or "", "criado_em": fmt_dh(r.get("created_at")),
        "cirurgioes": r.get("cirurgioes") or "", "anestesistas": r.get("anestesistas") or "",
        "n_sinais": r.get("n_sinais") or 0, "n_itens": r.get("n_itens") or 0,
        "so_anestesia": bool(r.get("anesthesia_only")),
    }


def get_caso(caso_id):
    _init()
    if not db._uuid_or_none(caso_id):
        return None
    r = db._pg_fetchone(_SQL_CASO + " where c.id = %s::uuid", (caso_id,))
    return _map_caso(r) if r else None


def _caso_ok(caso_id, editavel=True):
    c = get_caso(caso_id)
    if not c:
        raise ValueError("Cirurgia não encontrada.")
    if editavel and not c["editavel"]:
        raise ValueError("Esta cirurgia já foi " + ("cancelada." if c["cancelado"] else
                         "finalizada. Reabra para alterar."))
    return c


def criar_caso(dados, id_cliente, id_animal, usuario=""):
    _init()
    client = db._resolve_client_pg(id_cliente) if id_cliente else None
    animal = db._resolve_animal_pg(id_animal) if id_animal else None
    if not client or not animal:
        raise ValueError("Escolha o cliente e o pet.")
    proc = _txt(dados, "procedimento", 200)
    if not proc:
        raise ValueError("Informe o procedimento.")
    quando = _parse_dt(dados.get("quando"))
    if not quando:
        raise ValueError("Informe o dia e a hora previstos.")
    if quando < agora() - timedelta(days=60):
        raise ValueError("A data prevista está muito no passado. Confira.")
    if quando > agora() + timedelta(days=400):
        raise ValueError("A data prevista está muito longe. Confira.")
    duracao = _num(dados.get("duracao"), "Duração estimada", int, 0, 24 * 60)
    preco = _valor(dados.get("valor"), "Valor / orçamento")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.surgical_cases
                     (client_id, animal_id, pet_name, species, tutor_name, phone, procedure, procedure_details,
                      room, scheduled_at, duration_min, price, urgent, created_by, technique)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id""",
                (client["id"], animal["id"], animal.get("name") or "?", animal.get("species"),
                 client.get("name"), client.get("mobile") or client.get("phone"), proc,
                 _txt(dados, "detalhes", 2000), _txt(dados, "sala", 60), quando, duracao, preco,
                 dados.get("urgente") == "1", usuario or None, _txt(dados, "tecnica", 6000)))
            novo = str(cur.fetchone()[0])
            for papel in ("cirurgiao", "anestesista"):
                nome = _txt(dados, f"{papel}_nome", 120)
                if nome:
                    cur.execute("""insert into public.surgical_team (case_id, role, name, crmv)
                                   values (%s::uuid, %s, %s, %s)""",
                                (novo, papel, nome, _txt(dados, f"{papel}_crmv", 40)))
            _evento(cur, novo, "agenda", f"Cirurgia agendada: {proc} para {quando.strftime('%d/%m/%Y %H:%M')}"
                    + (f" (sala {_txt(dados, 'sala', 60)})" if _txt(dados, "sala", 60) else "") + ".", usuario)
        conn.commit()
    c = get_caso(novo)
    _feed(c, f"Cirurgia agendada: {proc} — {c['pet'].title()}", f"{c['previsto']}")
    return novo


def atualizar_agenda(caso_id, dados, usuario=""):
    c = _caso_ok(caso_id)
    proc = _txt(dados, "procedimento", 200)
    if not proc:
        raise ValueError("Informe o procedimento.")
    quando = _parse_dt(dados.get("quando"))
    if not quando:
        raise ValueError("Informe o dia e a hora previstos.")
    duracao = _num(dados.get("duracao"), "Duração estimada", int, 0, 24 * 60)
    preco = _valor(dados.get("valor"), "Valor / orçamento")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.surgical_cases set procedure = %s, procedure_details = %s, room = %s,
                             scheduled_at = %s, duration_min = %s, price = %s, urgent = %s, updated_at = now()
                           where id = %s::uuid""",
                        (proc, _txt(dados, "detalhes", 2000), _txt(dados, "sala", 60), quando, duracao, preco,
                         dados.get("urgente") == "1", caso_id))
            mud = []
            if proc != c["procedimento"]:
                mud.append(f"procedimento: {proc}")
            if quando.strftime("%Y-%m-%dT%H:%M") != c["previsto_iso"]:
                mud.append(f"nova data: {quando.strftime('%d/%m/%Y %H:%M')}")
            if mud:
                _evento(cur, caso_id, "agenda", "Agenda alterada — " + "; ".join(mud) + ".", usuario)
        conn.commit()


def _listar(where, params=(), ordem="c.scheduled_at", limite=200):
    _init()
    rows = db._pg_fetchall(_SQL_CASO + f" where {where} order by {ordem} limit {int(limite)}", params)
    return [_map_caso(r) for r in rows]


def painel():
    """Tudo o que o painel do bloco mostra."""
    _init()
    hoje = agora().date()
    ini_dia = datetime(hoje.year, hoje.month, hoje.day, tzinfo=BRT)
    so_cir = " and not c.anesthesia_only"      # fichas anestésicas avulsas ficam no painel /anestesia
    andamento = _listar("c.status in ('preop', 'cirurgia', 'recuperacao')" + so_cir)
    hoje_ag = _listar("c.status = 'agendada' and c.scheduled_at >= %s and c.scheduled_at < %s" + so_cir,
                      (ini_dia, ini_dia + timedelta(days=1)))
    atrasadas = _listar("c.status = 'agendada' and c.scheduled_at < %s" + so_cir, (ini_dia,), "c.scheduled_at desc", 30)
    proximas = _listar("c.status = 'agendada' and c.scheduled_at >= %s and c.scheduled_at < %s" + so_cir,
                       (ini_dia + timedelta(days=1), ini_dia + timedelta(days=31)))
    recentes = _listar("c.status in ('alta', 'cancelada')" + so_cir, (), "coalesce(c.finished_at, c.updated_at) desc", 20)
    ini_mes = datetime(hoje.year, hoje.month, 1, tzinfo=BRT)
    mes = db._pg_fetchone(
        """select count(*) filter (where status <> 'cancelada') as total,
                  count(*) filter (where status = 'alta') as feitas,
                  count(*) filter (where status = 'cancelada') as canceladas,
                  count(*) filter (where status = 'alta' and nullif(trim(coalesce(complications, '')), '') is not null)
                      as intercorrencias,
                  avg(extract(epoch from surgery_end_at - incision_at))
                      filter (where status = 'alta' and incision_at is not null and surgery_end_at > incision_at) as media_seg,
                  avg(extract(epoch from extubation_at - induction_at))
                      filter (where status = 'alta' and induction_at is not null and extubation_at > induction_at) as media_anest,
                  coalesce(sum(price) filter (where status = 'alta'), 0) as faturado
             from public.surgical_cases
            where scheduled_at >= %s and scheduled_at < %s and not anesthesia_only""",
        (ini_mes, (ini_mes + timedelta(days=32)).replace(day=1)))
    colunas = []
    for st in ("agendada", "preop", "cirurgia", "recuperacao"):
        lista = hoje_ag if st == "agendada" else [c for c in andamento if c["status"] == st]
        colunas.append({"status": st, "rotulo": STATUS[st][0], "classe": STATUS[st][1], "icone": STATUS[st][2],
                        "casos": lista})
    return {
        "colunas": colunas, "andamento": andamento, "hoje": hoje_ag, "atrasadas": atrasadas,
        "proximas": proximas, "recentes": recentes,
        "mes": {
            "total": mes["total"] or 0, "feitas": mes["feitas"] or 0, "canceladas": mes["canceladas"] or 0,
            "intercorrencias": mes["intercorrencias"] or 0,
            "media": fmt_duracao(mes["media_seg"]) if mes["media_seg"] else "—",
            "media_anest": fmt_duracao(mes["media_anest"]) if mes["media_anest"] else "",
            "faturado": brl(mes["faturado"]),
            "nome": ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro",
                     "outubro", "novembro", "dezembro"][hoje.month - 1],
        },
    }


def casos_do_animal(id_animal):
    _init()
    animal = db._resolve_animal_pg(id_animal) if id_animal else None
    if not animal:
        return []
    return _listar("c.animal_id = %s", (animal["id"],), "c.scheduled_at desc", 50)


# ─── Status e tempos ─────────────────────────────────────────────────────────

# Ao entrar em cada etapa, o tempo correspondente é marcado (se ainda estiver vazio).
_AUTO_TEMPO = {"cirurgia": "room_in_at", "recuperacao": "surgery_end_at"}


def mudar_status(caso_id, novo, usuario="", motivo=""):
    c = get_caso(caso_id)
    if not c:
        raise ValueError("Cirurgia não encontrada.")
    if novo not in STATUS or novo == "alta":
        raise ValueError("Etapa inválida.")
    if c["status"] == novo:
        return
    if novo == "cancelada":
        if c["finalizado"]:
            raise ValueError("Esta cirurgia já foi finalizada.")
        motivo = (motivo or "").strip()[:500]
        if not motivo:
            raise ValueError("Diga o motivo do cancelamento.")
    elif c["cancelado"]:
        if novo != "agendada":
            raise ValueError("Reative a cirurgia primeiro.")
    elif c["finalizado"]:
        raise ValueError("Esta cirurgia já foi finalizada. Use “Reabrir”.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            col = _AUTO_TEMPO.get(novo)
            extra = f", {col} = coalesce({col}, now())" if col else ""
            cur.execute(f"""update public.surgical_cases set status = %s, cancel_reason = %s, updated_at = now() {extra}
                            where id = %s::uuid""",
                        (novo, motivo if novo == "cancelada" else None, caso_id))
            if novo == "cancelada":
                texto = f"Cirurgia cancelada. Motivo: {motivo}"
            elif c["cancelado"]:
                texto = "Cirurgia reativada (voltou para a agenda)."
            else:
                texto = f"Etapa: {STATUS[c['status']][0]} → {STATUS[novo][0]}."
            _evento(cur, caso_id, "status", texto, usuario)
        conn.commit()
    if novo == "cirurgia":
        _feed(c, f"Cirurgia em andamento: {c['procedimento']} — {c['pet'].title()}")
    elif novo == "cancelada":
        _feed(c, f"Cirurgia cancelada: {c['procedimento']} — {c['pet'].title()}", motivo)


def marcar_tempo(caso_id, coluna, quando_txt="", usuario="", limpar=False):
    if coluna not in TEMPOS_COLUNAS:
        raise ValueError("Tempo inválido.")
    c = _caso_ok(caso_id, editavel=False)
    if c["cancelado"]:
        raise ValueError("A cirurgia está cancelada.")
    rotulo = dict((t[0], t[1]) for t in TEMPOS)[coluna]
    quando = None if limpar else _quando(quando_txt)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if limpar:
                cur.execute(f"update public.surgical_cases set {coluna} = null, updated_at = now() where id = %s::uuid",
                            (caso_id,))
                _evento(cur, caso_id, "tempo", f"{rotulo}: horário apagado.", usuario)
            else:
                cur.execute(f"""update public.surgical_cases set {coluna} = coalesce(%s, now()), updated_at = now()
                                where id = %s::uuid returning {coluna}""", (quando, caso_id))
                marcado = cur.fetchone()[0]
                _evento(cur, caso_id, "tempo", f"{rotulo}: {fmt_h(marcado)}.", usuario, marcado)
                # Avança a etapa junto com o tempo (só para frente).
                etapa = {"room_in_at": "cirurgia", "induction_at": "cirurgia", "incision_at": "cirurgia",
                         "surgery_end_at": "recuperacao", "extubation_at": "recuperacao"}.get(coluna)
                if etapa and c["status"] in FLUXO and FLUXO.index(c["status"]) < FLUXO.index(etapa):
                    # Quem chegou à indução/incisão já entrou na sala: completa a entrada se estiver vazia.
                    cur.execute("""update public.surgical_cases set status = %s,
                                     room_in_at = coalesce(room_in_at, least(%s, coalesce(induction_at, %s)))
                                   where id = %s::uuid""", (etapa, marcado, marcado, caso_id))
                    _evento(cur, caso_id, "status", f"Etapa: {STATUS[c['status']][0]} → {STATUS[etapa][0]}.", usuario)
        conn.commit()
    if coluna == "incision_at" and not limpar:
        _feed(c, f"Cirurgia iniciada: {c['procedimento']} — {c['pet'].title()}")


# ─── Equipe ──────────────────────────────────────────────────────────────────

def equipe(caso_id):
    _init()
    rows = db._pg_fetchall("select * from public.surgical_team where case_id = %s::uuid order by created_at",
                           (caso_id,))
    ordem = list(FUNCOES)
    lista = [{"id": str(r["id"]), "funcao": r["role"], "funcao_rotulo": FUNCOES.get(r["role"], r["role"]),
              "nome": r["name"], "crmv": r.get("crmv") or ""} for r in rows]
    lista.sort(key=lambda m: ordem.index(m["funcao"]) if m["funcao"] in ordem else 99)
    return lista


def adicionar_membro(caso_id, dados, usuario=""):
    _caso_ok(caso_id, editavel=False)
    funcao = dados.get("funcao")
    if funcao not in FUNCOES:
        raise ValueError("Escolha a função.")
    nome = _txt(dados, "nome", 120)
    if not nome:
        raise ValueError("Informe o nome.")
    crmv = _txt(dados, "crmv", 40)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("insert into public.surgical_team (case_id, role, name, crmv) values (%s::uuid, %s, %s, %s)",
                        (caso_id, funcao, nome, crmv))
            _evento(cur, caso_id, "equipe", f"Equipe: {FUNCOES[funcao]} — {nome}" + (f" (CRMV {crmv})" if crmv else "")
                    + ".", usuario)
        conn.commit()


def remover_membro(membro_id, usuario=""):
    _init()
    r = db._pg_fetchone("select * from public.surgical_team where id = %s::uuid", (membro_id,)) \
        if db._uuid_or_none(membro_id) else None
    if not r:
        raise ValueError("Membro não encontrado.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.surgical_team where id = %s::uuid", (membro_id,))
            _evento(cur, str(r["case_id"]), "equipe",
                    f"Equipe: {FUNCOES.get(r['role'], r['role'])} — {r['name']} removido(a).", usuario)
        conn.commit()
    return str(r["case_id"])


def vets_usados():
    """Nomes (e CRMV) já usados nas equipes, para sugerir."""
    _init()
    rows = db._pg_fetchall(
        """select distinct on (lower(name)) name, crmv from public.surgical_team
            order by lower(name), (crmv is null), created_at desc limit 60""")
    return [{"nome": r["name"], "crmv": r.get("crmv") or ""} for r in rows]


def _cirurgiao(caso_id):
    eq = equipe(caso_id)
    return next((m for m in eq if m["funcao"] == "cirurgiao"), None)


# ─── Pré-operatório ──────────────────────────────────────────────────────────

def salvar_preop(caso_id, dados, usuario=""):
    _caso_ok(caso_id, editavel=False)
    asa = dados.get("asa") or None
    if asa and asa not in ASA:
        raise ValueError("Risco ASA inválido.")
    vals = (
        _num(dados.get("jejum_solido"), "Jejum sólido (h)", Decimal, 0, 72),
        _num(dados.get("jejum_hidrico"), "Jejum hídrico (h)", Decimal, 0, 72),
        asa, dados.get("asa_e") == "1",
        _num(dados.get("peso"), "Peso (kg)", Decimal, 0, 200),
        _num(dados.get("fc"), "FC", int, 0, 400),
        _num(dados.get("fr"), "FR", int, 0, 200),
        _num(dados.get("temperatura"), "Temperatura", Decimal, 25, 45),
        _txt(dados, "tpc", 40), _txt(dados, "mucosas", 80), _txt(dados, "hidratacao", 80),
        _txt(dados, "alergias", 1000), _txt(dados, "obs_preop", 2000),
        caso_id,
    )
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.surgical_cases set fasting_solid_h = %s, fasting_water_h = %s, asa = %s,
                             asa_emergency = %s, weight = %s, heart_rate = %s, resp_rate = %s, temperature = %s,
                             tpc = %s, mucosa = %s, hydration = %s, allergies = %s, preop_notes = %s,
                             updated_at = now()
                           where id = %s::uuid""", vals)
            partes = [p for p in (
                f"ASA {asa}{'E' if vals[3] else ''}" if asa else "",
                f"peso {_dec_txt(vals[4])} kg" if vals[4] is not None else "",
                f"jejum {_dec_txt(vals[0])}h sólido / {_dec_txt(vals[1]) or '—'}h hídrico" if vals[0] is not None else "",
            ) if p]
            _evento(cur, caso_id, "preop", "Avaliação pré-operatória salva" + (f": {', '.join(partes)}." if partes else "."),
                    usuario)
        conn.commit()


def _ler_arquivos(arquivos):
    from .portal_db import _tipo_anexo
    arquivos = [a for a in (arquivos or []) if a and a.filename]
    if len(arquivos) > ANEXOS_POR_VEZ:
        raise ValueError(f"Envie no máximo {ANEXOS_POR_VEZ} arquivos por vez.")
    lidos = []
    for a in arquivos:
        dados = a.read(ANEXO_MAX + 1)
        if len(dados) > ANEXO_MAX:
            raise ValueError(f"“{a.filename}” é muito grande (máximo 10 MB).")
        mime = _tipo_anexo(dados, a.filename)
        if not mime:
            raise ValueError(f"“{a.filename}”: envie PDF ou foto (JPG, PNG, WEBP).")
        lidos.append((a.filename[:200], mime, dados))
    return lidos


def _gravar_anexos(cur, caso_id, lidos, tipo="outro", exame_id=None, legenda=None, usuario=""):
    for nome, mime, dados in lidos:
        cur.execute("""insert into public.surgical_attachments
                         (case_id, exam_id, kind, file_name, mime_type, data, caption, created_by)
                       values (%s::uuid, %s, %s, %s, %s, %s, %s, %s)""",
                    (caso_id, exame_id, tipo, nome, mime, db.psycopg2.Binary(dados), legenda, usuario or None))


def exames(caso_id):
    _init()
    rows = db._pg_fetchall("select * from public.surgical_exams where case_id = %s::uuid order by created_at",
                           (caso_id,))
    por_exame = {}
    for a in anexos(caso_id):
        if a["exame_id"]:
            por_exame.setdefault(a["exame_id"], []).append(a)
    return [{"id": str(r["id"]), "exame": r["exam"], "status": r["status"],
             "status_rotulo": EXAME_STATUS.get(r["status"], ("?", ""))[0],
             "status_classe": EXAME_STATUS.get(r["status"], ("", "pill-gray"))[1],
             "resultado": r.get("result") or "", "quando": fmt_dh(r.get("updated_at")),
             "anexos": por_exame.get(str(r["id"]), [])} for r in rows]


def adicionar_exame(caso_id, dados, arquivos=None, usuario=""):
    _caso_ok(caso_id, editavel=False)
    nome = _txt(dados, "exame", 160)
    if not nome:
        raise ValueError("Informe o exame.")
    status = dados.get("status") if dados.get("status") in EXAME_STATUS else "solicitado"
    lidos = _ler_arquivos(arquivos)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""insert into public.surgical_exams (case_id, exam, status, result, created_by)
                           values (%s::uuid, %s, %s, %s, %s) returning id""",
                        (caso_id, nome, status, _txt(dados, "resultado", 2000), usuario or None))
            ex_id = cur.fetchone()[0]
            _gravar_anexos(cur, caso_id, lidos, "exame", ex_id, nome, usuario)
            _evento(cur, caso_id, "exame", f"Exame pré-operatório: {nome} — {EXAME_STATUS[status][0].lower()}"
                    + (f" ({len(lidos)} anexo{'s' if len(lidos) > 1 else ''})" if lidos else "") + ".", usuario)
        conn.commit()


def atualizar_exame(exame_id, dados, arquivos=None, usuario=""):
    _init()
    r = db._pg_fetchone("select * from public.surgical_exams where id = %s::uuid", (exame_id,)) \
        if db._uuid_or_none(exame_id) else None
    if not r:
        raise ValueError("Exame não encontrado.")
    status = dados.get("status") if dados.get("status") in EXAME_STATUS else r["status"]
    lidos = _ler_arquivos(arquivos)
    resultado = _txt(dados, "resultado", 2000)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.surgical_exams set status = %s, result = %s, updated_at = now()
                           where id = %s::uuid""", (status, resultado, exame_id))
            _gravar_anexos(cur, str(r["case_id"]), lidos, "exame", r["id"], r["exam"], usuario)
            _evento(cur, str(r["case_id"]), "exame", f"Exame {r['exam']}: {EXAME_STATUS[status][0].lower()}"
                    + (f". {resultado}" if resultado else "") + (f" (+{len(lidos)} anexo)" if lidos else "") + ".",
                    usuario)
        conn.commit()
    return str(r["case_id"])


def remover_exame(exame_id, usuario=""):
    _init()
    r = db._pg_fetchone("select * from public.surgical_exams where id = %s::uuid", (exame_id,)) \
        if db._uuid_or_none(exame_id) else None
    if not r:
        raise ValueError("Exame não encontrado.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.surgical_exams where id = %s::uuid", (exame_id,))
            _evento(cur, str(r["case_id"]), "exame", f"Exame {r['exam']} removido da lista.", usuario)
        conn.commit()
    return str(r["case_id"])


def marcar_termo(caso_id, assinado, arquivos=None, usuario=""):
    _caso_ok(caso_id, editavel=False)
    lidos = _ler_arquivos(arquivos)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if assinado:
                cur.execute("""update public.surgical_cases set consent_signed = true,
                                 consent_signed_at = coalesce(consent_signed_at, now()), consent_by = %s, updated_at = now()
                               where id = %s::uuid""", (usuario or None, caso_id))
                _gravar_anexos(cur, caso_id, lidos, "termo", None, "Termo de autorização assinado", usuario)
                _evento(cur, caso_id, "termo", "Termo de autorização marcado como assinado"
                        + (" (termo assinado anexado)" if lidos else "") + ".", usuario)
            else:
                cur.execute("""update public.surgical_cases set consent_signed = false, consent_signed_at = null,
                                 consent_by = null, updated_at = now() where id = %s::uuid""", (caso_id,))
                _evento(cur, caso_id, "termo", "Marcação de termo assinado desfeita.", usuario)
        conn.commit()


# ─── Anexos ──────────────────────────────────────────────────────────────────

def _tamanho(n):
    return f"{n / 1024 / 1024:.1f} MB".replace(".", ",") if n > 1024 * 1024 else f"{max(1, n // 1024)} KB"


def anexos(caso_id):
    _init()
    rows = db._pg_fetchall(
        """select id, exam_id, kind, file_name, mime_type, caption, created_at, length(data) as tamanho
             from public.surgical_attachments where case_id = %s::uuid order by created_at""", (caso_id,))
    return [{"id": str(r["id"]), "exame_id": str(r["exam_id"]) if r.get("exam_id") else "", "tipo": r["kind"],
             "nome": r["file_name"], "pdf": r["mime_type"] == "application/pdf", "legenda": r.get("caption") or "",
             "quando": fmt_dh(r["created_at"]), "tamanho": _tamanho(r["tamanho"])} for r in rows]


def anexar(caso_id, arquivos, legenda="", usuario=""):
    _caso_ok(caso_id, editavel=False)
    lidos = _ler_arquivos(arquivos)
    if not lidos:
        raise ValueError("Escolha pelo menos um arquivo.")
    legenda = (legenda or "").strip()[:300] or None
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            _gravar_anexos(cur, caso_id, lidos, "outro", None, legenda, usuario)
            _evento(cur, caso_id, "anexo", f"{len(lidos)} arquivo{'s anexados' if len(lidos) > 1 else ' anexado'}"
                    + (f": {legenda}" if legenda else "") + ".", usuario)
        conn.commit()
    return len(lidos)


def get_anexo(anexo_id):
    _init()
    if not db._uuid_or_none(anexo_id):
        return None
    return db._pg_fetchone("select case_id, file_name, mime_type, data from public.surgical_attachments "
                           "where id = %s::uuid", (anexo_id,))


def apagar_anexo(anexo_id, usuario=""):
    _init()
    r = db._pg_fetchone("select case_id, file_name from public.surgical_attachments where id = %s::uuid",
                        (anexo_id,)) if db._uuid_or_none(anexo_id) else None
    if not r:
        raise ValueError("Anexo não encontrado.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.surgical_attachments where id = %s::uuid", (anexo_id,))
            _evento(cur, str(r["case_id"]), "anexo", f"Anexo apagado: {r['file_name']}.", usuario)
        conn.commit()
    return str(r["case_id"])


# ─── Anestesia ───────────────────────────────────────────────────────────────

def salvar_anestesia(caso_id, dados, usuario=""):
    _caso_ok(caso_id, editavel=False)
    tipo, via = _txt(dados, "anestesia", 120), _txt(dados, "via_aerea", 200)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.surgical_cases set anesthesia_type = %s, airway = %s, anesthesia_notes = %s,
                             updated_at = now() where id = %s::uuid""",
                        (tipo, via, _txt(dados, "obs_anestesia", 2000), caso_id))
            _evento(cur, caso_id, "anestesia", "Protocolo anestésico: " + (", ".join(p for p in (tipo, via) if p) or "—")
                    + ".", usuario)
        conn.commit()


def _map_item(r):
    rotulo, icone, classe, grupo = ITENS.get(r["kind"], ("?", "bi-dot", "pill-gray", "anestesia"))
    qtd = r.get("product_qty")
    return {
        "id": str(r["id"]), "tipo": r["kind"], "rotulo": rotulo, "icone": icone, "classe": classe, "grupo": grupo,
        "nome": r["name"], "dose": r.get("dose") or "", "via": r.get("route") or "",
        "hora": fmt_h(r["given_at"]), "quando": fmt_dh(r["given_at"]), "por": r.get("given_by") or "",
        "obs": r.get("notes") or "",
        "produto_id": str(r["product_id"]) if r.get("product_id") else "",
        "produto_nome": r.get("product_name") or "",
        "qtd": qtd, "qtd_txt": _dec_txt(qtd) if qtd else "", "unidade": r.get("product_unit") or "",
        "estoque": (f"{_dec_txt(qtd)} {r.get('product_unit') or ''} baixado(s) do estoque".replace("  ", " ")
                    if qtd and r.get("product_id") else ""),
        "cobrar": r.get("charge"), "cobrar_total": r.get("charge_total"),
        "cobrar_txt": brl(r["charge_total"]) if r.get("charge") and r.get("charge_total") is not None else "",
    }


def itens(caso_id):
    _init()
    rows = db._pg_fetchall(
        """select i.*, p.name as product_name, p.unit as product_unit
             from public.surgical_items i left join public.petshop_products p on p.id = i.product_id
            where i.case_id = %s::uuid order by i.given_at, i.created_at""", (caso_id,))
    return [_map_item(r) for r in rows]


def adicionar_item(caso_id, dados, usuario=""):
    """Fármaco (anestesia) ou fio/material. Se vier do estoque da clínica, dá baixa (uso).
    Devolve o id do lançamento."""
    from . import petshop_db as pdb
    c = _caso_ok(caso_id, editavel=False)
    if c["cancelado"]:
        raise ValueError("A cirurgia está cancelada.")
    tipo = dados.get("tipo")
    if tipo not in ITENS:
        raise ValueError("Escolha o tipo.")
    produto = pdb.get_produto(dados.get("produto_id"), "clinica") if dados.get("produto_id") else None
    if dados.get("produto_id") and not produto:
        raise ValueError("Produto do estoque não encontrado.")
    nome = _txt(dados, "nome", 160) or (produto or {}).get("nome")
    if not nome:
        raise ValueError("Informe o fármaco / material.")
    qtd = None
    if produto:
        qtd = pdb._numero(dados.get("produto_qtd"), "a quantidade usada do estoque", obrigatorio=True, positivo=True)
    quando = _quando(dados.get("quando"))
    por = _txt(dados, "por", 120) or usuario or None
    cobrar = dados.get("cobrar") == "1"
    total = None
    if cobrar:
        total = _valor(dados.get("cobrar_valor"), "Valor a cobrar")
        if total is None and produto and produto.get("preco") is not None and qtd:
            total = (Decimal(produto["preco"]) * qtd).quantize(Decimal("0.01"))
        if total is None:
            raise ValueError("Para cobrar no ticket, informe o valor (o produto não tem preço de venda).")
    if produto:
        # Baixa primeiro: se não houver saldo, nada é gravado.
        pdb.movimentar(produto["id"], "uso", str(qtd),
                       obs=f"Bloco cirúrgico · {c['pet'].title()} · {c['procedimento']}"[:300], usuario=usuario)
    try:
        with db._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """insert into public.surgical_items
                         (case_id, kind, name, dose, route, given_at, given_by, product_id, product_qty, charge,
                          charge_total, notes, created_by)
                       values (%s::uuid, %s, %s, %s, %s, coalesce(%s, now()), %s, %s, %s, %s, %s, %s, %s)
                       returning given_at, id""",
                    (caso_id, tipo, nome, _txt(dados, "dose", 80), _txt(dados, "via", 60), quando, por,
                     (produto or {}).get("id"), qtd, cobrar, total, _txt(dados, "obs", 500), usuario or None))
                hora, novo_id = cur.fetchone()
                partes = [p for p in (nome, _txt(dados, "dose", 80), _txt(dados, "via", 60)) if p]
                _evento(cur, caso_id, "anestesia" if ITENS[tipo][3] == "anestesia" else "material",
                        f"{ITENS[tipo][0]}: {' · '.join(partes)}" + (f" — por {por}" if por else "")
                        + (f" ({_dec_txt(qtd)} {produto['unidade']} do estoque)" if produto else "") + ".",
                        usuario, hora)
            conn.commit()
        return str(novo_id)
    except Exception:
        if produto:   # devolve a baixa se a gravação falhar
            try:
                pdb.movimentar(produto["id"], "entrada", str(qtd), obs="Estorno · falha ao lançar no bloco cirúrgico",
                               usuario=usuario)
            except Exception:
                log.exception("cirurgia: falha ao estornar estoque")
        raise


def remover_item(item_id, usuario=""):
    """Apaga o lançamento. A baixa do estoque é devolvida (entrada)."""
    from . import petshop_db as pdb
    _init()
    r = db._pg_fetchone("select * from public.surgical_items where id = %s::uuid", (item_id,)) \
        if db._uuid_or_none(item_id) else None
    if not r:
        raise ValueError("Lançamento não encontrado.")
    if r.get("product_id") and r.get("product_qty"):
        pdb.movimentar(str(r["product_id"]), "entrada", str(r["product_qty"]),
                       obs="Devolução · lançamento do bloco cirúrgico apagado", usuario=usuario)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.surgical_items where id = %s::uuid", (item_id,))
            _evento(cur, str(r["case_id"]), "anestesia" if ITENS.get(r["kind"], ("", "", "", "anestesia"))[3] == "anestesia"
                    else "material", f"Lançamento apagado: {r['name']}"
                    + (" (estoque devolvido)" if r.get("product_id") and r.get("product_qty") else "") + ".", usuario)
        conn.commit()
    return str(r["case_id"])


# ─── Monitoração (trans-operatório) ──────────────────────────────────────────

def _map_sinal(r):
    pa = ""
    if r.get("sys") is not None or r.get("dia") is not None:
        pa = f"{r.get('sys') if r.get('sys') is not None else '—'}/{r.get('dia') if r.get('dia') is not None else '—'}"
    return {
        "id": str(r["id"]), "hora": fmt_h(r["measured_at"]), "quando": fmt_dh(r["measured_at"]),
        "ts": r["measured_at"],
        "fc": r.get("heart_rate"), "fr": r.get("resp_rate"), "spo2": r.get("spo2"), "etco2": r.get("etco2"),
        "pas": r.get("sys"), "pad": r.get("dia"), "pam": r.get("map"), "pa": pa,
        "temp": _dec_txt(r.get("temperature")), "temp_num": float(r["temperature"]) if r.get("temperature") is not None else None,
        "plano": r.get("plane") or "", "fluido": r.get("fluid") or "", "obs": r.get("notes") or "",
        "por": r.get("created_by") or "",
    }


def sinais(caso_id):
    _init()
    rows = db._pg_fetchall("select * from public.surgical_vitals where case_id = %s::uuid order by measured_at",
                           (caso_id,))
    return [_map_sinal(r) for r in rows]


def adicionar_sinais(caso_id, dados, usuario=""):
    c = _caso_ok(caso_id, editavel=False)
    if c["cancelado"]:
        raise ValueError("A cirurgia está cancelada.")
    fc = _num(dados.get("fc"), "FC", int, 0, 400)
    fr = _num(dados.get("fr"), "FR", int, 0, 200)
    spo2 = _num(dados.get("spo2"), "SpO2", int, 0, 100)
    etco2 = _num(dados.get("etco2"), "ETCO2", int, 0, 150)
    pas = _num(dados.get("pas"), "PA sistólica", int, 0, 350)
    pad = _num(dados.get("pad"), "PA diastólica", int, 0, 300)
    pam = _num(dados.get("pam"), "PA média", int, 0, 300)
    if pam is None and pas is not None and pad is not None:
        pam = round((pas + 2 * pad) / 3)        # média estimada
    temp = _num(dados.get("temperatura"), "Temperatura", Decimal, 25, 45)
    plano, fluido, obs = _txt(dados, "plano", 60), _txt(dados, "fluido", 160), _txt(dados, "obs", 500)
    if all(v is None for v in (fc, fr, spo2, etco2, pas, pad, pam, temp)) and not (plano or fluido or obs):
        raise ValueError("Informe ao menos um parâmetro.")
    quando = _quando(dados.get("quando"))
    _exec("""insert into public.surgical_vitals
               (case_id, measured_at, heart_rate, resp_rate, spo2, etco2, sys, dia, map, temperature, plane, fluid,
                notes, created_by)
             values (%s::uuid, coalesce(%s, now()), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
          (caso_id, quando, fc, fr, spo2, etco2, pas, pad, pam, temp, plano, fluido, obs, usuario or None))


def remover_sinais(sinal_id):
    _init()
    r = db._pg_fetchone("select case_id from public.surgical_vitals where id = %s::uuid", (sinal_id,)) \
        if db._uuid_or_none(sinal_id) else None
    if not r:
        raise ValueError("Registro não encontrado.")
    _exec("delete from public.surgical_vitals where id = %s::uuid", (sinal_id,))
    return str(r["case_id"])


def graficos(lista):
    """Um mini-gráfico (SVG) por parâmetro — cada um com a sua escala (nunca dois eixos)."""
    if not lista:
        return []
    W, H, L, R, T, B = 320, 120, 34, 10, 10, 22
    t0 = lista[0]["ts"]
    t1 = lista[-1]["ts"]
    span = max((t1 - t0).total_seconds(), 60)
    campos = {"heart_rate": "fc", "resp_rate": "fr", "spo2": "spo2", "etco2": "etco2", "map": "pam",
              "temperature": "temp_num"}
    out = []
    for col, rot, un, faixa in SINAIS:
        pts = [(s["ts"], s[campos[col]], s["hora"]) for s in lista if s[campos[col]] is not None]
        if not pts:
            continue
        vals = [float(p[1]) for p in pts]
        lo, hi = min(vals + [faixa[0]]), max(vals + [faixa[1]])
        pad = (hi - lo) * 0.08 or 1
        lo, hi = lo - pad, hi + pad
        if col == "spo2":
            hi = min(hi, 101)

        def X(ts):
            return round(L + (ts - t0).total_seconds() / span * (W - L - R), 1) if len(lista) > 1 else (L + W - R) / 2

        def Y(v):
            return round(T + (hi - float(v)) / (hi - lo) * (H - T - B), 1)

        pontos = [{"x": X(ts), "y": Y(v), "v": (f"{v}".replace(".", ",") if not isinstance(v, float) else
                                                 f"{v:.1f}".replace(".", ",")), "hora": h}
                  for ts, v, h in pts]
        fora = [p for p, v in zip(pontos, vals) if v < faixa[0] or v > faixa[1]]
        for p in fora:
            p["fora"] = True
        ticks = []
        for v in (lo + pad, (lo + hi) / 2, hi - pad):
            ticks.append({"y": Y(v), "rot": (f"{v:.1f}" if col == "temperature" else f"{v:.0f}").replace(".", ",")})
        out.append({
            "col": col, "rotulo": rot, "unidade": un, "w": W, "h": H, "l": L, "r": R, "t": T, "b": B,
            "path": " ".join(f"{'M' if i == 0 else 'L'}{p['x']},{p['y']}" for i, p in enumerate(pontos)),
            "pontos": pontos, "ticks": ticks,
            "faixa": {"y1": Y(faixa[1]), "y2": Y(faixa[0]),
                      "txt": f"{faixa[0]}–{faixa[1]}".replace(".", ",")},
            "x0": lista[0]["hora"], "x1": lista[-1]["hora"],
            "ultimo": pontos[-1]["v"], "fora": len(fora),
        })
    return out


# ─── Descrição cirúrgica ─────────────────────────────────────────────────────

def salvar_descricao(caso_id, dados, usuario=""):
    _caso_ok(caso_id, editavel=False)
    inter = _txt(dados, "intercorrencias", 3000)
    _exec_ev = [
        """update public.surgical_cases set technique = %s, findings = %s, complications = %s, histopath = %s,
             histopath_notes = %s, updated_at = now() where id = %s::uuid""",
        (_txt(dados, "tecnica", 6000), _txt(dados, "achados", 3000), inter, dados.get("histopato") == "1",
         _txt(dados, "histopato_obs", 1000), caso_id)]
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(*_exec_ev)
            _evento(cur, caso_id, "descricao", "Descrição cirúrgica salva"
                    + (". Intercorrência registrada." if inter else ".")
                    + (" Peça enviada para histopatológico." if dados.get("histopato") == "1" else ""), usuario)
        conn.commit()


# ─── Pós-operatório ──────────────────────────────────────────────────────────

def _agendar(cur, c, ag_id, dia, hora, obs, profissional):
    """Cria (ou atualiza, se ainda estiver só agendado) o retorno em public.appointments. Devolve o id."""
    if ag_id:
        cur.execute("""update public.appointments set appointment_date = %s, start_time = %s, notes = %s,
                         employee_name = %s, updated_at = now()
                       where id = %s::uuid and status in ('scheduled', 'waiting') returning id""",
                    (dia, hora, obs, profissional, ag_id))
        if cur.fetchone():
            return ag_id
    cur.execute(
        """insert into public.appointments
             (client_id, animal_id, appointment_date, start_time, end_time, agenda_type, employee_name, notes,
              status, source)
           values (%s, %s, %s, %s, null, %s, %s, %s, 'scheduled', 'manual') returning id""",
        (c["id_cliente"], c["id_animal"] or None, dia, hora, TIPO_AGENDA_RETORNO, profissional, obs))
    return str(cur.fetchone()[0])


def _desmarcar(cur, ag_id):
    if ag_id:
        cur.execute("""update public.appointments set status = 'cancelled', updated_at = now()
                       where id = %s::uuid and status in ('scheduled', 'waiting')""", (ag_id,))


def salvar_posop(caso_id, dados, usuario=""):
    c = _caso_ok(caso_id, editavel=False)
    if c["cancelado"]:
        raise ValueError("A cirurgia está cancelada.")
    retorno = _data(dados.get("retorno"), "Retorno")
    pontos = _data(dados.get("pontos"), "Retirada de pontos")
    hora = None
    if (dados.get("retorno_hora") or "").strip():
        from .gestao_db import _hora
        hora = _hora(dados.get("retorno_hora"))
    destino = dados.get("destino") or None
    if destino and destino not in DESTINOS:
        raise ValueError("Destino inválido.")
    agendar = dados.get("agendar") == "1"
    cir = _cirurgiao(caso_id)
    prof = (cir or {}).get("nome") or usuario or None
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            ret_ag, pts_ag = c["retorno_ag"] or None, c["pontos_ag"] or None
            if agendar and c["id_cliente"]:
                juntos = retorno and pontos and retorno == pontos
                if retorno:
                    ret_ag = _agendar(cur, c, ret_ag, retorno, hora,
                                      f"Retorno pós-cirúrgico — {c['procedimento']}"
                                      + (" + retirada de pontos" if juntos else ""), prof)
                else:
                    _desmarcar(cur, ret_ag)
                    ret_ag = None
                if pontos and not juntos:
                    pts_ag = _agendar(cur, c, pts_ag, pontos, hora,
                                      f"Retirada de pontos — {c['procedimento']}", prof)
                else:
                    _desmarcar(cur, pts_ag)
                    pts_ag = None
            cur.execute("""update public.surgical_cases set postop_orders = %s, prescription_lines = %s,
                             return_date = %s, return_time = %s, stitches_date = %s, destination = coalesce(%s, destination),
                             return_appt_id = %s, stitches_appt_id = %s, updated_at = now()
                           where id = %s::uuid""",
                        (_txt(dados, "orientacoes", 6000), _txt(dados, "receita_linhas", 4000), retorno, hora, pontos,
                         destino, ret_ag, pts_ag, caso_id))
            partes = [p for p in (
                f"retorno {retorno.strftime('%d/%m/%Y')}" if retorno else "",
                f"retirada de pontos {pontos.strftime('%d/%m/%Y')}" if pontos else "",
                f"destino: {DESTINOS[destino][0].lower()}" if destino else "",
            ) if p]
            _evento(cur, caso_id, "posop", "Pós-operatório salvo" + (f": {', '.join(partes)}" if partes else "")
                    + (" (agendado na agenda)" if agendar and (retorno or pontos) else "") + ".", usuario)
        conn.commit()


def gerar_receita(caso_id, usuario=""):
    """Cria a receita (fluxo de receitas existente) com as linhas do pós-operatório."""
    c = _caso_ok(caso_id, editavel=False)
    if not c["receita_linhas"].strip():
        raise ValueError("Escreva a prescrição (um medicamento por linha) e salve antes de gerar a receita.")
    if not c["id_cliente"]:
        raise ValueError("Cliente não encontrado.")
    cir = _cirurgiao(caso_id) or {}
    rid = db.salvar_receita({
        "id_cliente": c["id_cliente"], "id_animal": c["id_animal"], "tipo": "simples",
        "data": agora().strftime("%d/%m/%Y"),
        "veterinario": cir.get("nome") or usuario, "crmv": cir.get("crmv") or "",
        "uso_oral": c["receita_linhas"], "uso_topico": "",
        "observacao": c["orientacoes"][:2000] if c["orientacoes"] else f"Pós-operatório — {c['procedimento']}",
    })
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.surgical_cases set receita_id = %s, updated_at = now() where id = %s::uuid",
                        (str(rid), caso_id))
            _evento(cur, caso_id, "posop", "Receita do pós-operatório gerada.", usuario)
        conn.commit()
    return str(rid)


# ─── Finalizar, ticket, prontuário, internar ─────────────────────────────────

def _resumo_prontuario(c, eq, its):
    linhas = [f"Procedimento: {c['procedimento']}" + (f" — {c['detalhes']}" if c["detalhes"] else "")]
    if eq:
        linhas.append("Equipe: " + "; ".join(f"{m['funcao_rotulo']}: {m['nome']}" + (f" (CRMV {m['crmv']})" if m["crmv"] else "")
                                              for m in eq))
    if c["asa_txt"]:
        linhas.append(f"Risco anestésico: {c['asa_txt']}")
    if c["peso"]:
        linhas.append(f"Peso no dia: {c['peso']} kg")
    anest = [i for i in its if i["grupo"] == "anestesia"]
    if c["anestesia"] or anest:
        linhas.append("Anestesia: " + ", ".join(p for p in (c["anestesia"], c["via_aerea"]) if p)
                      + ("" if not anest else (" — " if c["anestesia"] else "")
                         + "; ".join(" ".join(p for p in (i["nome"], i["dose"], i["via"]) if p) for i in anest)))
    tempos = [f"{t['rotulo']} {t['hora']}" for t in c["tempos"] if t["marcado"]]
    if tempos:
        linhas.append("Tempos: " + ", ".join(tempos))
    if c["tempo_cirurgia"]:
        linhas.append(f"Tempo cirúrgico: {c['tempo_cirurgia']}" + (f"; anestésico: {c['tempo_anestesia']}" if c["tempo_anestesia"] else ""))
    if c["tecnica"]:
        linhas.append(f"Técnica: {c['tecnica']}")
    if c["achados"]:
        linhas.append(f"Achados: {c['achados']}")
    mats = [i for i in its if i["grupo"] == "material"]
    if mats:
        linhas.append("Fios/materiais: " + "; ".join(i["nome"] + (f" ({i['qtd_txt']} {i['unidade']})" if i["qtd_txt"] else "")
                                                     for i in mats))
    linhas.append(f"Intercorrências: {c['intercorrencias'] or 'sem intercorrências'}")
    if c["histopato"]:
        linhas.append("Peça enviada para histopatológico" + (f": {c['histopato_obs']}" if c["histopato_obs"] else ""))
    if c["orientacoes"]:
        linhas.append(f"Orientações pós-operatórias: {c['orientacoes']}")
    if c["retorno"] or c["pontos"]:
        linhas.append("Retorno: " + ", ".join(p for p in (c["retorno"], f"retirada de pontos {c['pontos']}" if c["pontos"] else "") if p))
    if c["destino_rotulo"]:
        linhas.append(f"Destino: {c['destino_rotulo']}")
    return "\n".join(linhas)


def registrar_prontuario(caso_id):
    """Cria (ou atualiza) o registro em public.surgeries — aba Cirurgias da ficha e portal do tutor."""
    c = get_caso(caso_id)
    if not c or not c["id_cliente"]:
        return None
    eq = equipe(caso_id)
    cir = next((m for m in eq if m["funcao"] == "cirurgiao"), None)
    vet = (cir["nome"] + (f" (CRMV {cir['crmv']})" if cir["crmv"] else "")) if cir else (c["criado_por"] or None)
    notas = _resumo_prontuario(c, eq, itens(caso_id))
    dia = local(db._pg_fetchone("select coalesce(incision_at, room_in_at, scheduled_at) as d from public.surgical_cases "
                                "where id = %s::uuid", (caso_id,))["d"]).date()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            rid = None
            if c["prontuario_id"]:
                cur.execute("""update public.surgeries set surgery_date = %s, title = %s, veterinarian = %s, notes = %s,
                                 updated_at = now() where id = %s::uuid returning id""",
                            (dia, c["procedimento"], vet, notas, c["prontuario_id"]))
                row = cur.fetchone()
                rid = str(row[0]) if row else None
            if not rid:
                cur.execute("""insert into public.surgeries
                                 (client_id, animal_id, surgery_date, title, veterinarian, notes, source, source_payload)
                               values (%s, %s, %s, %s, %s, %s, 'manual', %s) returning id""",
                            (c["id_cliente"], c["id_animal"] or None, dia, c["procedimento"], vet, notas,
                             db.Json({"bloco_cirurgico_id": c["id"]})))
                rid = str(cur.fetchone()[0])
                cur.execute("update public.surgical_cases set surgery_record_id = %s where id = %s::uuid", (rid, caso_id))
        conn.commit()
    return rid


def gerar_ticket(caso_id, usuario=""):
    """Ticket pendente com o procedimento + itens marcados para cobrar. Devolve o id."""
    c = get_caso(caso_id)
    if not c:
        raise ValueError("Cirurgia não encontrada.")
    if c["ticket_id"]:
        raise ValueError("O ticket desta cirurgia já foi gerado.")
    if c["cancelado"]:
        raise ValueError("A cirurgia está cancelada.")
    if not c["id_cliente"]:
        raise ValueError("Cliente não encontrado.")
    linhas = []
    serv = Decimal(c["valor"] or 0)
    if c["valor"] is not None:
        linhas.append({"descricao": f"Cirurgia — {c['procedimento']}", "tipo": "clinica", "qtd": 1,
                       "valor": brl(serv), "desconto": "0,00", "subtotal": brl(serv)})
    prod = Decimal(0)
    for i in itens(caso_id):
        if i["cobrar"] and i["cobrar_total"] is not None:
            v = Decimal(i["cobrar_total"])
            prod += v
            linhas.append({"descricao": i["nome"] + (f" ({i['qtd_txt']} {i['unidade']})" if i["qtd_txt"] else
                                                      (f" ({i['dose']})" if i["dose"] else "")),
                           "tipo": "produto", "qtd": 1, "valor": brl(v), "desconto": "0,00", "subtotal": brl(v)})
    if not linhas:
        raise ValueError("Informe o valor da cirurgia (agenda) ou marque itens para cobrar antes de gerar o ticket.")
    total = serv + prod
    cliente = db.get_cliente(c["id_cliente"]) or {}
    cir = _cirurgiao(caso_id) or {}
    ticket = {
        "id": None, "data": agora().strftime("%d/%m/%Y"), "veterinario": cir.get("nome") or usuario,
        "id_cliente": c["id_cliente"], "id_animal": c["id_animal"],
        "nome_cliente": cliente.get("nome", ""), "cpf": cliente.get("cpf", ""),
        "celular": cliente.get("celular", ""), "email": cliente.get("email", ""),
        "endereco": cliente.get("endereco", ""), "cidade": cliente.get("cidade", ""),
        "nome_animal": c["pet"], "itens": linhas,
        "total_servicos": brl(serv), "total_produtos": brl(prod), "total_bruto": brl(total),
        "total_descontos": "0,00", "total_liquido": brl(total),
        "status": "pending", "observacao": f"Bloco cirúrgico — {c['procedimento']} ({c['id']})",
    }
    ticket_id = db.salvar_ticket(ticket)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.surgical_cases set ticket_id = %s, updated_at = now() where id = %s::uuid",
                        (ticket_id, caso_id))
            _evento(cur, caso_id, "cobranca", f"Ticket gerado: R$ {brl(total)} (pendente).", usuario)
        conn.commit()
    return ticket_id


def finalizar(caso_id, dados, usuario=""):
    """Alta do bloco: grava o destino, registra no prontuário e (se pedido) gera o ticket."""
    c = get_caso(caso_id)
    if not c:
        raise ValueError("Cirurgia não encontrada.")
    if not c["editavel"]:
        raise ValueError("Esta cirurgia já foi finalizada ou cancelada.")
    destino = dados.get("destino") or c["destino"] or "alta"
    if destino not in DESTINOS:
        raise ValueError("Escolha o destino.")
    obs = _txt(dados, "obs", 1000)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.surgical_cases set status = 'alta', destination = %s,
                             block_discharge_at = coalesce(block_discharge_at, now()),
                             surgery_end_at = coalesce(surgery_end_at, case when incision_at is not null then now() end),
                             finished_at = now(), updated_at = now()
                           where id = %s::uuid""", (destino, caso_id))
            _evento(cur, caso_id, "alta", f"Alta do bloco cirúrgico. Destino: {DESTINOS[destino][0]}."
                    + (f" {obs}" if obs else ""), usuario)
        conn.commit()
    avisos = []
    try:
        registrar_prontuario(caso_id)
    except Exception:
        log.exception("cirurgia: falha ao registrar no prontuário")
        avisos.append("não consegui registrar no prontuário (tente “Atualizar prontuário”)")
    ticket_id = None
    if dados.get("gerar_ticket") == "1" and not c["ticket_id"]:
        try:
            ticket_id = gerar_ticket(caso_id, usuario)
        except ValueError as e:
            avisos.append(f"ticket não gerado: {e}")
    c2 = get_caso(caso_id)
    _feed(c2, f"Cirurgia finalizada: {c2['procedimento']} — {c2['pet'].title()}",
          f"Destino: {DESTINOS[destino][0]}" + (f" · tempo cirúrgico {c2['tempo_cirurgia']}" if c2["tempo_cirurgia"] else ""))
    return ticket_id, avisos


def reabrir(caso_id, usuario=""):
    c = get_caso(caso_id)
    if not c or not c["finalizado"]:
        raise ValueError("Só dá para reabrir uma cirurgia finalizada.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.surgical_cases set status = 'recuperacao', finished_at = null,
                             block_discharge_at = null, updated_at = now() where id = %s::uuid""", (caso_id,))
            _evento(cur, caso_id, "status", "Cirurgia reaberta (voltou para recuperação). Ao finalizar de novo, "
                    "o registro do prontuário é atualizado.", usuario)
        conn.commit()


def internar(caso_id, usuario=""):
    """Interna o animal no módulo de internamento (pós-operatório)."""
    from . import internacao_db as idb
    c = get_caso(caso_id)
    if not c:
        raise ValueError("Cirurgia não encontrada.")
    if c["internacao_id"]:
        i = idb.get_internacao(c["internacao_id"])
        if i:
            return c["internacao_id"]
    cir = _cirurgiao(caso_id) or {}
    novo = idb.internar({"motivo": f"Pós-operatório: {c['procedimento']}"
                                   + (f". Intercorrências: {c['intercorrencias']}" if c["intercorrencias"] else ""),
                         "vet": cir.get("nome") or usuario, "peso": c["peso"]},
                        c["id_cliente"], c["id_animal"], usuario)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.surgical_cases set hospitalization_id = %s, destination = 'internamento',
                             updated_at = now() where id = %s::uuid""", (novo, caso_id))
            _evento(cur, caso_id, "posop", "Animal internado para o pós-operatório.", usuario)
        conn.commit()
    return novo


def apagar_caso(caso_id, usuario=""):
    """Apaga a cirurgia lançada por engano: devolve o estoque, desmarca os retornos ainda
    agendados e apaga o registro do prontuário criado por ela. O ticket (financeiro) fica."""
    from . import petshop_db as pdb
    c = get_caso(caso_id)
    if not c:
        raise ValueError("Cirurgia não encontrada.")
    for i in itens(caso_id):
        if i["produto_id"] and i["qtd"]:
            pdb.movimentar(i["produto_id"], "entrada", str(i["qtd"]),
                           obs="Devolução · cirurgia apagada no bloco cirúrgico", usuario=usuario)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            for ag in (c["retorno_ag"], c["pontos_ag"]):
                if ag:
                    cur.execute("delete from public.appointments where id = %s::uuid and status in ('scheduled', 'waiting')",
                                (ag,))
            if c["prontuario_id"]:
                cur.execute("delete from public.surgeries where id = %s::uuid and source_payload->>'bloco_cirurgico_id' = %s",
                            (c["prontuario_id"], c["id"]))
            cur.execute("delete from public.surgical_cases where id = %s::uuid", (caso_id,))
        conn.commit()
    return c


# ─── Linha do tempo e relatórios ─────────────────────────────────────────────

EVENTOS = {
    "agenda":    ("Agenda",          "bi-calendar-event",   "pill-blue"),
    "status":    ("Etapa",           "bi-signpost-split",   "pill-gray"),
    "tempo":     ("Tempo",           "bi-stopwatch",        "pill-soft"),
    "equipe":    ("Equipe",          "bi-people",           "pill-gray"),
    "preop":     ("Pré-operatório",  "bi-clipboard2-check", "pill-amber"),
    "exame":     ("Exame",           "bi-file-medical",     "pill-amber"),
    "termo":     ("Termo",           "bi-pen",              "pill-amber"),
    "anestesia": ("Anestesia",       "bi-capsule",          "pill-blue"),
    "material":  ("Material",        "bi-box-seam",         "pill-amber"),
    "descricao": ("Descrição",       "bi-journal-text",     "pill-soft"),
    "posop":     ("Pós-operatório",  "bi-house-heart",      "pill-green"),
    "cobranca":  ("Cobrança",        "bi-receipt",          "pill-green"),
    "anexo":     ("Anexo",           "bi-paperclip",        "pill-gray"),
    "alta":      ("Alta do bloco",   "bi-door-open",        "pill-green"),
}


def eventos(caso_id):
    _init()
    rows = db._pg_fetchall("select * from public.surgical_events where case_id = %s::uuid "
                           "order by happened_at desc, id", (caso_id,))
    out = []
    for r in rows:
        rot, ic, cl = EVENTOS.get(r["kind"], ("Registro", "bi-dot", "pill-gray"))
        d = local(r["happened_at"])
        out.append({"tipo": r["kind"], "rotulo": rot, "icone": ic, "classe": cl, "texto": r["description"],
                    "hora": d.strftime("%H:%M"), "dia": d.strftime("%d/%m/%Y"), "quando": d.strftime("%d/%m/%Y %H:%M"),
                    "por": r.get("created_by") or ""})
    return out


def _cliente_animal(c):
    cliente = db.get_cliente(c["id_cliente"]) if c["id_cliente"] else None
    animal = None
    if cliente and c["id_animal"]:
        animal = next((a for a in db.get_animais_cliente(c["id_cliente"]) if a.get("id_animal") == c["id_animal"]), None)
    return cliente, animal


def relatorio(caso_id):
    c = get_caso(caso_id)
    if not c:
        return None
    cliente, animal = _cliente_animal(c)
    lista_sinais = sinais(caso_id)
    its = itens(caso_id)
    fotos = []
    rows = db._pg_fetchall(
        """select file_name, mime_type, data, created_at, caption from public.surgical_attachments
            where case_id = %s::uuid and mime_type <> 'application/pdf' order by created_at limit 12""", (caso_id,))
    for r in rows:
        fotos.append({"nome": r["file_name"], "quando": fmt_dh(r["created_at"]), "legenda": r.get("caption") or "",
                      "src": f"data:{r['mime_type']};base64," + base64.b64encode(bytes(r["data"])).decode("ascii")})
    return {
        "c": c, "cliente": cliente, "animal": animal, "equipe": equipe(caso_id), "exames": exames(caso_id),
        "anestesia_itens": [i for i in its if i["grupo"] == "anestesia"],
        "materiais": [i for i in its if i["grupo"] == "material"],
        "sinais": lista_sinais, "graficos": graficos(lista_sinais),
        "eventos": list(reversed(eventos(caso_id))), "anexos": anexos(caso_id), "fotos": fotos,
        "emitido": agora().strftime("%d/%m/%Y às %H:%M"),
    }


def termo(caso_id):
    c = get_caso(caso_id)
    if not c:
        return None
    cliente, animal = _cliente_animal(c)
    return {"c": c, "cliente": cliente, "animal": animal, "equipe": equipe(caso_id),
            "cirurgiao": _cirurgiao(caso_id), "emitido": agora().strftime("%d/%m/%Y"),
            "hoje_extenso": _extenso(agora().date())}


def _extenso(d):
    meses = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
             "novembro", "dezembro"]
    return f"{d.day} de {meses[d.month - 1]} de {d.year}"
