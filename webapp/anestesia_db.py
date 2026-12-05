"""
webapp/anestesia_db.py — Ficha anestésica.

Segue a ficha em papel que a anestesista imprime (cabeçalho com Nº da ficha,
exames laboratoriais, avaliação pré-anestésica, MPA, indução, medicação
transanestésica, anestesia local e assinaturas) e completa com o que uma ficha
de verdade costuma ter: monitoração a cada 5–10 min, cálculo de dose por peso,
recuperação anestésica e intercorrências.

Nada é digitado duas vezes — a ficha usa os MESMOS dados do Bloco cirúrgico
(cirurgia_db.py):
  * caso, peso, ASA, procedimento, tempos (indução/extubação) → surgical_cases
  * equipe (anestesista, auxiliar de anestesia, cirurgião, auxiliar) → surgical_team
  * fármacos (MPA, indução, trans, bloqueio) com baixa no estoque → surgical_items
  * monitoração → surgical_vitals (mesmos gráficos)
  * fotos e anexos → surgical_attachments (kind = 'anestesia')
O que só a ficha anestésica tem fica em public.anesthesia_records (1 por caso).

Ficha avulsa (sedação para exame, procedimento sem cirurgia) = um caso de
surgical_cases com anesthesia_only = true. Ela não aparece no painel do bloco
cirúrgico, só no painel /anestesia.

Horários: banco em UTC; tela em Brasília (24h, hh:mm).
"""

import base64
import logging
import re
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from . import cirurgia_db as cdb
from . import db

log = logging.getLogger(__name__)

# ─── Listas da ficha ─────────────────────────────────────────────────────────

ESTADOS = ["Alerta", "Tranquilo", "Deprimido", "Excitado", "Agressivo"]
DORES = ["Sem dor", "Leve", "Moderada", "Severa"]
SEDACOES = ["Nenhuma", "Leve", "Satisfatória", "Intensa"]
QUALIDADES = {
    # chave: descrição curta
    "Excelente": "acordou tranquilo, sem excitação",
    "Boa": "excitação leve, breve",
    "Regular": "excitação / vocalização moderada",
    "Ruim": "delírio, disforia ou recuperação muito prolongada",
}
INTERCORRENCIAS_RAPIDAS = ["Hipotensão", "Hipertensão", "Bradicardia", "Taquicardia", "Arritmia", "Hipotermia",
                           "Hipoxemia", "Hipercapnia", "Apneia", "Plano superficial", "Plano profundo",
                           "Vômito / regurgitação", "Reação alérgica", "Laringoespasmo", "Parada cardiorrespiratória"]
TECNICAS_LOCAIS = ["Infiltrativa / linha de incisão", "Epidural lombossacra", "Bloqueio intratesticular",
                   "Bloqueio do plexo braquial", "Bloqueio femoral + isquiático", "Bloqueio infraorbitário",
                   "Bloqueio maxilar", "Bloqueio mandibular / alveolar inferior", "Bloqueio mentoniano",
                   "TAP block (transverso do abdome)", "Bloqueio intercostal", "Splash intraperitoneal",
                   "Anestesia tópica"]
PROCEDIMENTOS_AVULSOS = ["Sedação para radiografia", "Sedação para ultrassonografia", "Sedação para tomografia",
                         "Sedação para ecocardiograma", "Sedação para coleta de material / citologia",
                         "Sedação para curativo", "Sedação para contenção / tricotomia", "Anestesia para endoscopia",
                         "Anestesia para profilaxia dentária", "Sedação para retirada de pontos",
                         "Sedação para exame oftálmico", "Sedação para sondagem uretral"]

# Rótulos das etapas quando a ficha é avulsa (sem cirurgia).
STATUS_AVULSA = {
    "agendada":    ("Agendada",       "pill-blue",  "bi-calendar-event"),
    "preop":       ("Pré-anestésico", "pill-amber", "bi-clipboard2-check"),
    "cirurgia":    ("Em anestesia",   "pill-red",   "bi-heart-pulse"),
    "recuperacao": ("Recuperação",    "pill-soft",  "bi-lungs"),
    "alta":        ("Finalizada",     "pill-green", "bi-check2-circle"),
    "cancelada":   ("Cancelada",      "pill-gray",  "bi-x-circle"),
}

# Etapas da ficha → tipos de surgical_items.
ETAPAS = {
    "mpa":     ("Medicação pré-anestésica", ["mpa"]),
    "inducao": ("Indução",                  ["inducao"]),
    "trans":   ("Medicação transanestésica", ["manutencao", "analgesia", "antibiotico", "emergencia", "outro"]),
    "local":   ("Anestesia local",          ["bloqueio"]),
}
TIPOS_TRANS = ETAPAS["trans"][1] + ["bloqueio"]

UNIDADES_DOSE = ["mg/kg", "µg/kg", "mg/kg/h", "µg/kg/h", "ml/kg", "ml/kg/h", "mg", "ml"]

# Concentrações de apresentações comuns (mg/ml) — só para preencher o campo; confira o frasco.
FARMACOS = [
    ("Acepromazina 0,2%", 2), ("Acepromazina 1%", 10), ("Metadona", 10), ("Morfina", 10), ("Butorfanol", 10),
    ("Tramadol", 50), ("Fentanil", 0.05), ("Dexmedetomidina", 0.5), ("Xilazina 2%", 20), ("Midazolam", 5),
    ("Diazepam", 5), ("Cetamina 10%", 100), ("Propofol 1%", 10), ("Etomidato", 2), ("Alfaxalona", 10),
    ("Tiletamina + zolazepam (50 mg/ml)", 50), ("Lidocaína 2% sem vasoconstritor", 20), ("Bupivacaína 0,5%", 5),
    ("Ropivacaína 0,75%", 7.5), ("Atropina 0,5 mg/ml", 0.5), ("Efedrina", 50), ("Adrenalina", 1),
    ("Dipirona 50%", 500), ("Meloxicam 0,2%", 2), ("Ondansetrona", 2), ("Maropitant", 10), ("Dexametasona", 2),
    ("Furosemida 1%", 10), ("Cefalotina (reconstituída)", 100), ("Isoflurano", None), ("Sevoflurano", None),
]

# Exames laboratoriais da ficha. Faixas de referência aproximadas (cão, gato) — confira com o laboratório.
LABS = [
    # chave, rótulo, unidade, (cão), (gato)
    ("ht",    "Ht",    "%",       (37, 55),    (30, 45)),
    ("pt",    "PT",    "g/dL",    (5.4, 7.5),  (6.0, 8.0)),
    ("alb",   "Alb",   "g/dL",    (2.6, 3.3),  (2.1, 3.3)),
    ("plaq",  "Plaq",  "mil/µL",  (200, 500),  (300, 800)),
    ("fa",    "FA",    "U/L",     (20, 156),   (10, 80)),
    ("ureia", "Ureia", "mg/dL",   (21, 60),    (42, 64)),
    ("alt",   "ALT",   "U/L",     (21, 102),   (6, 83)),
    ("creat", "Creat", "mg/dL",   (0.5, 1.5),  (0.8, 1.8)),
]
LABS_CHAVES = [x[0] for x in LABS] + ["outros"]

_PRONTO = False


def _init():
    global _PRONTO
    if _PRONTO:
        return
    cdb._init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.anesthesia_records (
                    id uuid primary key default gen_random_uuid(),
                    case_id uuid not null unique references public.surgical_cases(id) on delete cascade,
                    number integer not null unique,
                    labs jsonb not null default '{}'::jsonb,
                    labs_date date,
                    preeval_at timestamptz,
                    mental_state text,
                    pain text,
                    preeval_notes text,
                    premed_at timestamptz,
                    sedation text,
                    premed_notes text,
                    intubated boolean,
                    tube_size text,
                    fluid text,
                    fluid_rate text,
                    induction_notes text,
                    local_at timestamptz,
                    local_technique text,
                    local_volume text,
                    lidocaine boolean not null default false,
                    lidocaine_pct text,
                    bupivacaine boolean not null default false,
                    bupivacaine_pct text,
                    local_success boolean,
                    local_notes text,
                    sternal_at timestamptz,
                    recovery_quality text,
                    recovery_temp numeric(4,1),
                    recovery_notes text,
                    incidents text,
                    anest_signed_by text,
                    anest_signed_at timestamptz,
                    surg_signed_by text,
                    surg_signed_at timestamptz,
                    created_by text,
                    created_at timestamptz not null default now(),
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("alter table public.anesthesia_records enable row level security")
            # Cálculo de dose guardado junto do fármaco (o texto da dose continua em surgical_items.dose).
            for col, tipo in (("dose_value", "numeric(12,4)"), ("dose_unit", "text"), ("conc_mg_ml", "numeric(12,4)"),
                              ("total_mg", "numeric(12,4)"), ("volume_ml", "numeric(12,4)")):
                cur.execute(f"alter table public.surgical_items add column if not exists {col} {tipo}")
        conn.commit()
    _PRONTO = True


# ─── Utilitários ─────────────────────────────────────────────────────────────

_RE_HORA = re.compile(r"^\s*(\d{1,2})\s*[:hH.]?\s*(\d{2})?\s*$")


def _hora_txt(texto):
    """'14:30', '1430', '14h30', '9:05' → (h, m). Vazio → None."""
    t = (texto or "").strip()
    if not t:
        return None
    m = _RE_HORA.match(t)
    if not m:
        raise ValueError(f"Horário inválido: “{t}”. Use 24h, ex.: 14:30.")
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if h > 23 or mi > 59:
        raise ValueError(f"Horário inválido: “{t}”. Use 24h, ex.: 14:30.")
    return h, mi


def _referencia(caso_id):
    """Dia de referência da ficha (para transformar 'hh:mm' em data e hora)."""
    r = db._pg_fetchone("select scheduled_at, room_in_at, induction_at from public.surgical_cases where id = %s::uuid",
                        (caso_id,))
    if not r:
        return cdb.agora()
    ref = r.get("induction_at") or r.get("room_in_at")
    if ref:
        return cdb.local(ref)
    prev = cdb.local(r["scheduled_at"])
    agora = cdb.agora()
    return prev if prev.date() <= agora.date() else agora


def _hora_dt(caso_id, texto, ref=None):
    """'hh:mm' no dia da ficha. Se ficar mais de 6h antes da referência, é do dia seguinte (virou a meia-noite)."""
    hm = _hora_txt(texto)
    if not hm:
        return None
    ref = ref or _referencia(caso_id)
    d = ref.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
    if d < ref - timedelta(hours=6):
        d += timedelta(days=1)
    return d


def _dec(texto, campo, minimo=None, maximo=None):
    t = (str(texto) if texto is not None else "").strip().replace(",", ".")
    if not t:
        return None
    try:
        v = Decimal(t)
    except InvalidOperation:
        raise ValueError(f"{campo}: valor inválido.")
    if minimo is not None and v < minimo:
        raise ValueError(f"{campo} não pode ser menor que {minimo}.")
    if maximo is not None and v > maximo:
        raise ValueError(f"{campo} parece alto demais ({texto}). Confira.")
    return v


def fmt_num(v, casas=2):
    """Número curto em pt-BR: 3,6 · 0,36 · 0,025 · 12."""
    if v is None:
        return ""
    v = float(v)
    if v == 0:
        return "0"
    if abs(v) < 0.1:
        casas = max(casas, 3)
    t = f"{v:.{casas}f}".rstrip("0").rstrip(".")
    return t.replace(".", ",")


def _sim_nao(v):
    return "S" if v is True else "N" if v is False else ""


def _bool_sn(texto):
    return True if texto == "S" else False if texto == "N" else None


def _especie_chave(especie):
    e = (especie or "").lower()
    if "fel" in e or "gat" in e:
        return "gato"
    return "cao"


def labs_avaliados(labs, especie):
    """Cada exame da grade com valor, faixa de referência da espécie e se está fora."""
    chave = _especie_chave(especie)
    out = []
    for k, rot, un, cao, gato in LABS:
        faixa = gato if chave == "gato" else cao
        bruto = (labs or {}).get(k) or ""
        estado = ""
        try:
            v = float(str(bruto).replace(",", ".")) if str(bruto).strip() else None
        except ValueError:
            v = None
        if v is not None:
            if k == "plaq" and v > 5000:      # digitou por µL (ex.: 250000)
                v = v / 1000
            estado = "baixo" if v < faixa[0] else "alto" if v > faixa[1] else "ok"
        out.append({"chave": k, "rotulo": rot, "unidade": un, "valor": bruto, "estado": estado,
                    "ref": f"{fmt_num(faixa[0])}–{fmt_num(faixa[1])}", "min": faixa[0], "max": faixa[1]})
    return out


def _status_rotulos(c):
    if c["so_anestesia"]:
        rot, classe, icone = STATUS_AVULSA.get(c["status"], ("?", "pill-gray", "bi-dot"))
        c.update({"status_rotulo": rot, "status_classe": classe, "status_icone": icone})
    return c


# ─── Registro (1 por caso) ───────────────────────────────────────────────────

def _registro_row(caso_id):
    return db._pg_fetchone("select * from public.anesthesia_records where case_id = %s::uuid", (caso_id,))


def _criar_registro(caso_id, usuario=""):
    """Cria a ficha com o próximo número (maior número + 1; respeita números ajustados à mão)."""
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("select pg_advisory_xact_lock(hashtext('anesthesia_records_number'))")
            cur.execute("""insert into public.anesthesia_records (case_id, number, created_by)
                           select %s::uuid, coalesce(max(number), 0) + 1, %s from public.anesthesia_records
                           on conflict (case_id) do nothing""", (caso_id, usuario or None))
        conn.commit()
    return _registro_row(caso_id)


def registro(caso_id, criar=False, usuario=""):
    _init()
    if not db._uuid_or_none(caso_id):
        return None
    r = _registro_row(caso_id)
    if not r and criar:
        r = _criar_registro(caso_id, usuario)
    return _map_registro(r) if r else None


def _map_registro(r):
    labs = r.get("labs") or {}
    return {
        "id": str(r["id"]), "numero": r["number"], "labs": labs,
        "labs_data": r["labs_date"].strftime("%d/%m/%Y") if r.get("labs_date") else "",
        "labs_data_iso": r["labs_date"].isoformat() if r.get("labs_date") else "",
        "aval_hora": cdb.fmt_h(r.get("preeval_at")), "estado": r.get("mental_state") or "",
        "dor": r.get("pain") or "", "aval_obs": r.get("preeval_notes") or "",
        "mpa_hora": cdb.fmt_h(r.get("premed_at")), "sedacao": r.get("sedation") or "",
        "mpa_obs": r.get("premed_notes") or "",
        "intubado": _sim_nao(r.get("intubated")), "sonda": r.get("tube_size") or "",
        "fluido": r.get("fluid") or "", "fluido_vel": r.get("fluid_rate") or "",
        "inducao_obs": r.get("induction_notes") or "",
        "local_hora": cdb.fmt_h(r.get("local_at")), "local_tecnica": r.get("local_technique") or "",
        "local_volume": r.get("local_volume") or "",
        "lido": bool(r.get("lidocaine")), "lido_pct": r.get("lidocaine_pct") or "",
        "bupi": bool(r.get("bupivacaine")), "bupi_pct": r.get("bupivacaine_pct") or "",
        "local_exito": _sim_nao(r.get("local_success")), "local_obs": r.get("local_notes") or "",
        "esternal_hora": cdb.fmt_h(r.get("sternal_at")), "esternal_at": r.get("sternal_at"),
        "rec_qualidade": r.get("recovery_quality") or "",
        "rec_temp": cdb._dec_txt(r.get("recovery_temp")), "rec_obs": r.get("recovery_notes") or "",
        "intercorrencias": r.get("incidents") or "",
        "ass_anest_por": r.get("anest_signed_by") or "", "ass_anest_em": cdb.fmt_dh(r.get("anest_signed_at")),
        "ass_cir_por": r.get("surg_signed_by") or "", "ass_cir_em": cdb.fmt_dh(r.get("surg_signed_at")),
        "criado_em": cdb.fmt_dh(r.get("created_at")), "atualizado_em": cdb.fmt_dh(r.get("updated_at")),
    }


def _caso(caso_id):
    c = cdb.get_caso(caso_id)
    if not c:
        raise ValueError("Ficha não encontrada.")
    return _status_rotulos(c)


def _evento(caso_id, texto, usuario=""):
    try:
        cdb._registrar_evento(caso_id, "anestesia", texto, usuario)
    except Exception:
        log.exception("anestesia: falha ao registrar evento")


# ─── Equipe (mesma tabela da cirurgia) ───────────────────────────────────────

PAPEIS_FICHA = [("anestesista", "Anestesista"), ("aux_anestesia", "Auxiliar"),
                ("cirurgiao", "Cirurgião(ã)"), ("auxiliar", "Auxiliar")]


def equipe_ficha(caso_id):
    eq = cdb.equipe(caso_id)
    out = {}
    for papel, _ in PAPEIS_FICHA:
        m = next((x for x in eq if x["funcao"] == papel), None)
        out[papel] = m or {"id": "", "nome": "", "crmv": ""}
    return out


def _salvar_equipe(cur, caso_id, dados):
    for papel, _ in PAPEIS_FICHA:
        nome = cdb._txt(dados, f"{papel}_nome", 120)
        crmv = cdb._txt(dados, f"{papel}_crmv", 40)
        cur.execute("""select id from public.surgical_team where case_id = %s::uuid and role = %s
                        order by created_at limit 1""", (caso_id, papel))
        atual = cur.fetchone()
        if atual and nome:
            cur.execute("update public.surgical_team set name = %s, crmv = %s where id = %s", (nome, crmv, atual[0]))
        elif atual and not nome:
            cur.execute("delete from public.surgical_team where id = %s", (atual[0],))
        elif nome:
            cur.execute("insert into public.surgical_team (case_id, role, name, crmv) values (%s::uuid, %s, %s, %s)",
                        (caso_id, papel, nome, crmv))


# ─── Salvar seções ───────────────────────────────────────────────────────────

SECOES = ("cabecalho", "exames", "avaliacao", "mpa", "inducao", "manutencao", "local", "recuperacao",
          "intercorrencias")


def _opcao(valor, lista, campo):
    valor = (valor or "").strip()
    if valor and valor not in lista:
        raise ValueError(f"{campo}: opção inválida.")
    return valor or None


def salvar_secao(caso_id, secao, dados, usuario=""):
    if secao not in SECOES:
        raise ValueError("Seção inválida.")
    c = _caso(caso_id)
    registro(caso_id, criar=True, usuario=usuario)
    ref = _referencia(caso_id)
    sets, vals, msg = [], [], ""

    if secao == "cabecalho":
        numero = cdb._num(dados.get("numero"), "Nº da ficha", int, 1, 9999999)
        if numero is None:
            raise ValueError("Informe o Nº da ficha.")
        outro = db._pg_fetchone("select case_id from public.anesthesia_records where number = %s and case_id <> %s::uuid",
                                (numero, caso_id))
        if outro:
            raise ValueError(f"O Nº {numero} já é de outra ficha anestésica.")
        asa = dados.get("asa") or None
        if asa and asa not in cdb.ASA:
            raise ValueError("ASA inválido.")
        peso = cdb._num(dados.get("peso"), "Peso (kg)", Decimal, 0, 200)
        proc = cdb._txt(dados, "procedimento", 200)
        with db._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("update public.anesthesia_records set number = %s, updated_at = now() where case_id = %s::uuid",
                            (numero, caso_id))
                cur.execute("""update public.surgical_cases set asa = %s, asa_emergency = %s, weight = %s,
                                 procedure = case when anesthesia_only and %s is not null then %s else procedure end,
                                 updated_at = now() where id = %s::uuid""",
                            (asa, dados.get("asa_e") == "1", peso, proc, proc, caso_id))
                _salvar_equipe(cur, caso_id, dados)
            conn.commit()
        _evento(caso_id, f"Ficha anestésica Nº {numero}: cabeçalho salvo"
                + (f" (ASA {asa}{'E' if dados.get('asa_e') == '1' else ''}" if asa else " (")
                + (f", peso {cdb._dec_txt(peso)} kg)" if peso is not None else ")") + ".", usuario)
        return

    if secao == "exames":
        labs = {}
        for k in LABS_CHAVES:
            v = (dados.get(f"lab_{k}") or "").strip()[:300 if k == "outros" else 20]
            if v:
                labs[k] = v
        sets += ["labs = %s", "labs_date = %s"]
        vals += [db.Json(labs), cdb._data(dados.get("labs_data"), "Data dos exames")]
        msg = "Exames laboratoriais salvos."
    elif secao == "avaliacao":
        sets += ["preeval_at = %s", "mental_state = %s", "pain = %s", "preeval_notes = %s"]
        vals += [_hora_dt(caso_id, dados.get("hora"), ref), _opcao(dados.get("estado"), ESTADOS, "Estado"),
                 _opcao(dados.get("dor"), DORES, "Dor"), cdb._txt(dados, "obs", 2000)]
        msg = "Avaliação pré-anestésica salva."
    elif secao == "mpa":
        sets += ["premed_at = %s", "sedation = %s", "premed_notes = %s"]
        vals += [_hora_dt(caso_id, dados.get("hora"), ref), _opcao(dados.get("sedacao"), SEDACOES, "Sedação"),
                 cdb._txt(dados, "obs", 2000)]
        msg = "Medicação pré-anestésica salva."
    elif secao == "inducao":
        intub = _bool_sn(dados.get("intubado"))
        sonda = cdb._txt(dados, "sonda", 20)
        sets += ["intubated = %s", "tube_size = %s", "fluid = %s", "fluid_rate = %s", "induction_notes = %s"]
        vals += [intub, sonda, cdb._txt(dados, "fluido", 120), cdb._txt(dados, "fluido_vel", 60),
                 cdb._txt(dados, "obs", 2000)]
        hora = _hora_dt(caso_id, dados.get("hora"), ref)
        if hora and cdb.fmt_h(hora) != c["t"]["induction_at"]["hora"]:
            cdb.marcar_tempo(caso_id, "induction_at", hora.strftime("%Y-%m-%dT%H:%M"), usuario)
        elif not hora and c["t"]["induction_at"]["marcado"] and dados.get("hora") is not None:
            cdb.marcar_tempo(caso_id, "induction_at", "", usuario, limpar=True)
        # Via aérea do bloco cirúrgico acompanha a intubação marcada aqui.
        if intub is not None and (not c["via_aerea"] or c["via_aerea"].startswith(("Intubação", "Sem via aérea"))):
            via = ("Intubação orotraqueal" + (f" — sonda nº {sonda}" if sonda else "")) if intub else "Sem via aérea avançada"
            cdb._exec("update public.surgical_cases set airway = %s, updated_at = now() where id = %s::uuid", (via, caso_id))
        msg = "Indução salva."
    elif secao == "manutencao":
        cdb._exec("""update public.surgical_cases set anesthesia_type = %s, updated_at = now() where id = %s::uuid""",
                  (cdb._txt(dados, "anestesia", 120), caso_id))
        _evento(caso_id, "Manutenção anestésica: " + (cdb._txt(dados, "anestesia", 120) or "—") + ".", usuario)
        return
    elif secao == "local":
        sets += ["local_at = %s", "local_technique = %s", "local_volume = %s", "lidocaine = %s", "lidocaine_pct = %s",
                 "bupivacaine = %s", "bupivacaine_pct = %s", "local_success = %s", "local_notes = %s"]
        vals += [_hora_dt(caso_id, dados.get("hora"), ref), cdb._txt(dados, "tecnica", 160), cdb._txt(dados, "volume", 40),
                 dados.get("lido") == "1", cdb._txt(dados, "lido_pct", 10), dados.get("bupi") == "1",
                 cdb._txt(dados, "bupi_pct", 10), _bool_sn(dados.get("exito")), cdb._txt(dados, "obs", 2000)]
        msg = "Anestesia local salva."
    elif secao == "recuperacao":
        ext = _hora_dt(caso_id, dados.get("extubacao"), ref)
        if ext and cdb.fmt_h(ext) != c["t"]["extubation_at"]["hora"]:
            cdb.marcar_tempo(caso_id, "extubation_at", ext.strftime("%Y-%m-%dT%H:%M"), usuario)
        elif not ext and c["t"]["extubation_at"]["marcado"] and dados.get("extubacao") is not None:
            cdb.marcar_tempo(caso_id, "extubation_at", "", usuario, limpar=True)
        sets += ["sternal_at = %s", "recovery_quality = %s", "recovery_temp = %s", "recovery_notes = %s"]
        vals += [_hora_dt(caso_id, dados.get("esternal"), ext or ref),
                 _opcao(dados.get("qualidade"), list(QUALIDADES), "Qualidade da recuperação"),
                 cdb._num(dados.get("temp"), "Temperatura", Decimal, 25, 45), cdb._txt(dados, "obs", 2000)]
        msg = "Recuperação anestésica salva."
    elif secao == "intercorrencias":
        sets += ["incidents = %s"]
        vals += [cdb._txt(dados, "intercorrencias", 3000)]
        msg = ("Intercorrências anestésicas registradas: " + (dados.get("intercorrencias") or "").strip()[:300]
               if (dados.get("intercorrencias") or "").strip() else "Ficha sem intercorrências anestésicas.")
    cdb._exec(f"update public.anesthesia_records set {', '.join(sets)}, updated_at = now() where case_id = %s::uuid",
              tuple(vals) + (caso_id,))
    _evento(caso_id, msg, usuario)


def assinar(caso_id, quem, usuario="", desfazer=False):
    """'Conferido' eletrônico do anestesista ou do cirurgião (a assinatura de próprio punho vai no papel/PDF)."""
    if quem not in ("anestesista", "cirurgiao"):
        raise ValueError("Assinatura inválida.")
    _caso(caso_id)
    registro(caso_id, criar=True, usuario=usuario)
    col = "anest" if quem == "anestesista" else "surg"
    if desfazer:
        cdb._exec(f"update public.anesthesia_records set {col}_signed_by = null, {col}_signed_at = null, "
                  f"updated_at = now() where case_id = %s::uuid", (caso_id,))
        _evento(caso_id, f"Conferência do(a) {'anestesista' if col == 'anest' else 'cirurgião(ã)'} desfeita.", usuario)
        return
    if not usuario:
        raise ValueError("Entre com o seu usuário para conferir.")
    cdb._exec(f"update public.anesthesia_records set {col}_signed_by = %s, {col}_signed_at = now(), updated_at = now() "
              f"where case_id = %s::uuid", (usuario, caso_id))
    _evento(caso_id, f"Ficha anestésica conferida pelo(a) {'anestesista' if col == 'anest' else 'cirurgião(ã)'}: "
            f"{usuario}.", usuario)


# ─── Fármacos (surgical_items) com cálculo de dose ───────────────────────────

def calcular_dose(dose, unidade, conc, peso):
    """Devolve (total_mg, volume_ml, texto). Taxas (/h) viram mg/h e ml/h."""
    if dose is None:
        return None, None, ""
    dose_f = float(dose)
    taxa = unidade.endswith("/h")
    total = None
    if unidade in ("mg/kg", "mg/kg/h") and peso:
        total = dose_f * float(peso)
    elif unidade in ("µg/kg", "µg/kg/h") and peso:
        total = dose_f * float(peso) / 1000
    elif unidade == "mg":
        total = dose_f
    vol = None
    if unidade == "ml":
        vol = dose_f
    elif unidade in ("ml/kg", "ml/kg/h") and peso:
        vol = dose_f * float(peso)          # fluido: volume direto pelo peso
    elif total is not None and conc:
        vol = total / float(conc)
    partes = [f"{fmt_num(dose_f)} {unidade}"]
    if total is not None and unidade != "mg":
        partes.append(f"{fmt_num(total)} mg{'/h' if taxa else ''}")
    if vol is not None and unidade not in ("ml",):
        partes.append(f"{fmt_num(vol)} ml{'/h' if taxa else ''}")
    texto = " · ".join(partes)
    if conc and vol is not None and not unidade.startswith("ml"):
        texto += f" ({fmt_num(conc)} mg/ml)"
    return total, vol, texto


def adicionar_farmaco(caso_id, etapa, dados, usuario=""):
    if etapa not in ETAPAS:
        raise ValueError("Etapa inválida.")
    c = _caso(caso_id)
    registro(caso_id, criar=True, usuario=usuario)
    tipo = etapa if etapa in ("mpa", "inducao") else ("bloqueio" if etapa == "local" else dados.get("tipo"))
    if tipo not in TIPOS_TRANS and tipo not in ("mpa", "inducao"):
        raise ValueError("Escolha o tipo do fármaco.")
    unidade = dados.get("unidade") or "mg/kg"
    if unidade not in UNIDADES_DOSE:
        raise ValueError("Unidade de dose inválida.")
    dose = _dec(dados.get("dose_valor"), "Dose", 0, 100000)
    conc = _dec(dados.get("conc"), "Concentração (mg/ml)", 0, 100000)
    if conc == 0:
        conc = None
    peso = _dec(c["peso"], "Peso") if c["peso"] else None
    if dose is not None and unidade not in ("mg", "ml") and not peso:  # inclui ml/kg
        raise ValueError("Informe o peso do paciente no cabeçalho da ficha para calcular a dose por kg.")
    total, vol, texto = calcular_dose(dose, unidade, conc, peso)
    texto = texto or cdb._txt(dados, "dose", 80) or ""
    quando = _hora_dt(caso_id, dados.get("hora"))
    item = dict(dados.items()) if hasattr(dados, "items") else dict(dados)
    item.update({"tipo": tipo, "dose": texto[:80], "quando": quando.strftime("%Y-%m-%dT%H:%M") if quando else ""})
    if c["so_anestesia"]:
        item["cobrar"] = ""          # ficha avulsa não gera ticket
    novo = cdb.adicionar_item(caso_id, item, usuario)
    if novo:
        cdb._exec("""update public.surgical_items set dose_value = %s, dose_unit = %s, conc_mg_ml = %s,
                       total_mg = %s, volume_ml = %s where id = %s::uuid""",
                  (dose, unidade if dose is not None else None, conc,
                   Decimal(str(round(total, 4))) if total is not None else None,
                   Decimal(str(round(vol, 4))) if vol is not None else None, novo))
    return novo


def _map_farmaco(i, extra):
    e = extra.get(i["id"], {})
    i = dict(i)
    i.update({
        "dose_valor": fmt_num(e.get("dose_value")) if e.get("dose_value") is not None else "",
        "dose_unidade": e.get("dose_unit") or "",
        "conc": fmt_num(e.get("conc_mg_ml")) if e.get("conc_mg_ml") is not None else "",
        "total_mg": fmt_num(e.get("total_mg")) if e.get("total_mg") is not None else "",
        "volume_ml": fmt_num(e.get("volume_ml")) if e.get("volume_ml") is not None else "",
    })
    return i


def farmacos(caso_id):
    """Fármacos da anestesia do caso, separados pelas etapas da ficha."""
    _init()
    its = [i for i in cdb.itens(caso_id) if i["grupo"] == "anestesia"]
    extra = {str(r["id"]): r for r in db._pg_fetchall(
        """select id, dose_value, dose_unit, conc_mg_ml, total_mg, volume_ml from public.surgical_items
            where case_id = %s::uuid""", (caso_id,))}
    its = [_map_farmaco(i, extra) for i in its]
    return {etapa: [i for i in its if i["tipo"] in tipos] for etapa, (_, tipos) in ETAPAS.items()}


def remover_farmaco(item_id, usuario=""):
    return cdb.remover_item(item_id, usuario)


# ─── Monitoração (surgical_vitals) ───────────────────────────────────────────

def adicionar_sinais(caso_id, dados, usuario=""):
    _caso(caso_id)
    quando = _hora_dt(caso_id, dados.get("hora"))
    d = dict(dados.items()) if hasattr(dados, "items") else dict(dados)
    d["quando"] = quando.strftime("%Y-%m-%dT%H:%M") if quando else ""
    cdb.adicionar_sinais(caso_id, d, usuario)


# ─── Fotos e anexos (surgical_attachments, kind = 'anestesia') ───────────────

def anexos(caso_id):
    return [a for a in cdb.anexos(caso_id) if a["tipo"] == "anestesia"]


def anexar(caso_id, arquivos, legenda="", usuario=""):
    _caso(caso_id)
    lidos = cdb._ler_arquivos(arquivos)
    if not lidos:
        raise ValueError("Escolha ou tire pelo menos uma foto.")
    legenda = (legenda or "").strip()[:300] or None
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cdb._gravar_anexos(cur, caso_id, lidos, "anestesia", None, legenda, usuario)
            cdb._evento(cur, caso_id, "anexo", f"Ficha anestésica: {len(lidos)} arquivo"
                        + ("s anexados" if len(lidos) > 1 else " anexado") + (f" ({legenda})" if legenda else "") + ".",
                        usuario)
        conn.commit()
    return len(lidos)


def apagar_anexo(anexo_id, usuario=""):
    r = db._pg_fetchone("select kind from public.surgical_attachments where id = %s::uuid", (anexo_id,)) \
        if db._uuid_or_none(anexo_id) else None
    if not r:
        raise ValueError("Anexo não encontrado.")
    return cdb.apagar_anexo(anexo_id, usuario)


def _fotos_base64(caso_id, limite=8):
    rows = db._pg_fetchall(
        """select file_name, mime_type, data, created_at, caption from public.surgical_attachments
            where case_id = %s::uuid and kind = 'anestesia' and mime_type <> 'application/pdf'
            order by created_at limit %s""", (caso_id, limite))
    return [{"nome": r["file_name"], "quando": cdb.fmt_dh(r["created_at"]), "legenda": r.get("caption") or "",
             "src": f"data:{r['mime_type']};base64," + base64.b64encode(bytes(r["data"])).decode("ascii")}
            for r in rows]


# ─── Ficha completa ──────────────────────────────────────────────────────────

def _minutos(a, b):
    if not a or not b:
        return None
    return int((b - a).total_seconds() // 60)


def ficha(caso_id, criar=True, usuario=""):
    """Tudo o que a tela e o PDF da ficha anestésica mostram."""
    _init()
    c = cdb.get_caso(caso_id)
    if not c:
        return None
    _status_rotulos(c)
    reg = registro(caso_id, criar=criar and not c["cancelado"], usuario=usuario)
    cliente, animal = cdb._cliente_animal(c)
    lista_sinais = cdb.sinais(caso_id)
    raw = db._pg_fetchone("select induction_at, extubation_at from public.surgical_cases where id = %s::uuid", (caso_id,))
    rec = {}
    if reg:
        min_esternal = _minutos(raw.get("extubation_at"), reg.get("esternal_at"))
        rec = {"min_esternal": min_esternal,
               "tempo_esternal": cdb.fmt_duracao(min_esternal * 60) if min_esternal is not None and min_esternal >= 0 else ""}
    ultimo_sinal_seg = None
    if lista_sinais:
        ultimo_sinal_seg = int((cdb.agora() - cdb.local(lista_sinais[-1]["ts"])).total_seconds())
    especie = c["especie"] or (animal or {}).get("especie") or ""
    peso_ultimo = ""
    if not c["peso"] and c["id_cliente"] and c["id_animal"]:
        try:
            peso_ultimo = db.get_peso_atual(c["id_cliente"], c["id_animal"])
        except Exception:
            peso_ultimo = ""
    return {
        "c": c, "r": reg, "cliente": cliente, "animal": animal, "especie": especie,
        "equipe": equipe_ficha(caso_id), "farmacos": farmacos(caso_id),
        "labs": labs_avaliados((reg or {}).get("labs"), especie),
        "exames_preop": cdb.exames(caso_id),
        "sinais": lista_sinais, "graficos": cdb.graficos(lista_sinais), "ultimo_sinal_seg": ultimo_sinal_seg,
        "anexos": anexos(caso_id), "rec": rec, "peso_ultimo": peso_ultimo,
        "peso_num": c["peso"].replace(",", ".") if c["peso"] else "",
    }


def resumo(caso_id):
    """Resumo para a ficha da cirurgia (só leitura; não cria número)."""
    _init()
    reg = registro(caso_id)
    f = farmacos(caso_id)
    return {"r": reg, "n_farmacos": sum(len(v) for v in f.values()),
            "n_anexos": len(anexos(caso_id))}


def relatorio(caso_id):
    dados = ficha(caso_id, criar=True)
    if not dados:
        return None
    dados["fotos"] = _fotos_base64(caso_id)
    dados["emitido"] = cdb.agora().strftime("%d/%m/%Y às %H:%M")
    return dados


def ficha_em_branco():
    """Para imprimir a ficha vazia (preencher à mão)."""
    vazio = {"status_rotulo": "", "so_anestesia": False, "pet": "", "especie": "", "procedimento": "", "peso": "",
             "asa": "", "asa_e": False, "tempo_anestesia": "", "t": {k: {"hora": ""} for k in cdb.TEMPOS_COLUNAS},
             "id": "", "previsto": "", "anestesia": "", "via_aerea": "", "intercorrencias": ""}
    return {"c": vazio, "r": {}, "cliente": None, "animal": None, "especie": "",
            "equipe": {p: {"nome": "", "crmv": ""} for p, _ in PAPEIS_FICHA},
            "farmacos": {k: [] for k in ETAPAS}, "labs": labs_avaliados({}, ""), "exames_preop": [],
            "sinais": [], "graficos": [], "anexos": [], "rec": {}, "fotos": [], "emitido": "", "branco": True}


# ─── Ficha avulsa (sem cirurgia) ─────────────────────────────────────────────

def criar_avulsa(dados, id_cliente, id_animal, usuario=""):
    """Cria o caso 'só anestesia' + a ficha com número. Devolve o id do caso."""
    _init()
    client = db._resolve_client_pg(id_cliente) if id_cliente else None
    animal = db._resolve_animal_pg(id_animal) if id_animal else None
    if not client or not animal:
        raise ValueError("Escolha o cliente e o pet.")
    proc = cdb._txt(dados, "procedimento", 200)
    if not proc:
        raise ValueError("Informe o procedimento (ex.: sedação para radiografia).")
    dia = cdb._data(dados.get("dia"), "Dia") or cdb.agora().date()
    hm = _hora_txt(dados.get("hora")) or (cdb.agora().hour, cdb.agora().minute)
    quando = datetime(dia.year, dia.month, dia.day, hm[0], hm[1], tzinfo=cdb.BRT)
    if quando < cdb.agora() - timedelta(days=60) or quando > cdb.agora() + timedelta(days=400):
        raise ValueError("Confira o dia do procedimento.")
    peso = cdb._num(dados.get("peso"), "Peso (kg)", Decimal, 0, 200)
    asa = dados.get("asa") or None
    if asa and asa not in cdb.ASA:
        raise ValueError("ASA inválido.")
    status = "preop" if quando <= cdb.agora() + timedelta(minutes=30) else "agendada"
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.surgical_cases
                     (client_id, animal_id, pet_name, species, tutor_name, phone, procedure, procedure_details,
                      scheduled_at, status, weight, asa, asa_emergency, urgent, anesthesia_only, created_by)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, true, %s) returning id""",
                (client["id"], animal["id"], animal.get("name") or "?", animal.get("species"), client.get("name"),
                 client.get("mobile") or client.get("phone"), proc, cdb._txt(dados, "detalhes", 2000), quando, status,
                 peso, asa, dados.get("asa_e") == "1", dados.get("urgente") == "1", usuario or None))
            novo = str(cur.fetchone()[0])
            _salvar_equipe(cur, novo, dados)
            cdb._evento(cur, novo, "agenda", f"Ficha anestésica avulsa aberta: {proc} — {quando.strftime('%d/%m/%Y %H:%M')}.",
                        usuario)
        conn.commit()
    reg = registro(novo, criar=True, usuario=usuario)
    try:
        from . import atividades
        atividades.registrar("cirurgia", f"Ficha anestésica Nº {reg['numero']}: {proc} — {(animal.get('name') or '').title()}",
                             detalhe=quando.strftime("%d/%m/%Y %H:%M"), id_cliente=str(client["id"]),
                             id_animal=str(animal["id"]), link=("anestesia_ver", {"caso_id": novo}), origem="equipe")
    except Exception:
        log.exception("anestesia: falha no feed")
    return novo


def etapa_avulsa(caso_id, acao, usuario="", motivo=""):
    """Etapas da ficha avulsa: iniciar, induzir, recuperar, finalizar, reabrir, cancelar, reativar."""
    c = _caso(caso_id)
    if not c["so_anestesia"]:
        raise ValueError("As etapas desta ficha seguem a cirurgia. Use a tela do bloco cirúrgico.")
    if acao == "iniciar":
        cdb.mudar_status(caso_id, "preop", usuario)
    elif acao == "induzir":
        cdb.marcar_tempo(caso_id, "induction_at", "", usuario)
    elif acao == "recuperar":
        cdb.mudar_status(caso_id, "recuperacao", usuario)
    elif acao == "cancelar":
        cdb.mudar_status(caso_id, "cancelada", usuario, motivo)
    elif acao == "reativar":
        cdb.mudar_status(caso_id, "agendada", usuario)
    elif acao == "finalizar":
        if not c["editavel"]:
            raise ValueError("Esta ficha já foi finalizada ou cancelada.")
        cdb._exec("""update public.surgical_cases set status = 'alta', block_discharge_at = coalesce(block_discharge_at, now()),
                       surgery_end_at = coalesce(surgery_end_at, case when induction_at is not null then now() end),
                       finished_at = now(), updated_at = now() where id = %s::uuid""", (caso_id,))
        _evento(caso_id, "Ficha anestésica finalizada.", usuario)
    elif acao == "reabrir":
        if not c["finalizado"]:
            raise ValueError("Só dá para reabrir uma ficha finalizada.")
        cdb._exec("""update public.surgical_cases set status = 'recuperacao', finished_at = null, block_discharge_at = null,
                       updated_at = now() where id = %s::uuid""", (caso_id,))
        _evento(caso_id, "Ficha anestésica reaberta.", usuario)
    else:
        raise ValueError("Ação inválida.")


def apagar_avulsa(caso_id, usuario=""):
    c = _caso(caso_id)
    if not c["so_anestesia"]:
        raise ValueError("Esta ficha é de uma cirurgia — apague pela tela do bloco cirúrgico.")
    return cdb.apagar_caso(caso_id, usuario)


# ─── Painel ──────────────────────────────────────────────────────────────────

def _numeros(ids):
    if not ids:
        return {}
    rows = db._pg_fetchall("""select case_id, number, incidents from public.anesthesia_records
                               where case_id = any(%s::uuid[])""", (list(ids),))
    return {str(r["case_id"]): r for r in rows}


def _enriquecer(lista):
    nums = _numeros([c["id"] for c in lista])
    for c in lista:
        _status_rotulos(c)
        r = nums.get(c["id"])
        c["ficha_numero"] = r["number"] if r else None
        c["intercorrencia_anest"] = bool(r and (r.get("incidents") or "").strip())
    return lista


def painel(q=""):
    _init()
    hoje = cdb.agora().date()
    ini_dia = datetime(hoje.year, hoje.month, hoje.day, tzinfo=cdb.BRT)
    andamento = cdb._listar("c.status in ('preop', 'cirurgia', 'recuperacao')")
    hoje_ag = cdb._listar("c.status = 'agendada' and c.scheduled_at >= %s and c.scheduled_at < %s",
                          (ini_dia, ini_dia + timedelta(days=1)))
    recentes = cdb._listar("exists (select 1 from public.anesthesia_records r where r.case_id = c.id)"
                           " and c.status not in ('preop', 'cirurgia', 'recuperacao')", (),
                           "(select r.updated_at from public.anesthesia_records r where r.case_id = c.id) desc", 30)
    achados = []
    q = (q or "").strip()
    if q:
        termo = f"%{q}%"
        cond = "(c.pet_name ilike %s or c.tutor_name ilike %s or c.procedure ilike %s)"
        params = [termo, termo, termo]
        if q.isdigit():
            cond = "(" + cond + " or exists (select 1 from public.anesthesia_records r where r.case_id = c.id and r.number = %s))"
            params.append(int(q))
        achados = cdb._listar(cond, tuple(params), "c.scheduled_at desc", 50)
    ini_mes = datetime(hoje.year, hoje.month, 1, tzinfo=cdb.BRT)
    mes = db._pg_fetchone(
        """select count(*) as fichas,
                  count(*) filter (where c.anesthesia_only) as avulsas,
                  count(*) filter (where nullif(trim(coalesce(r.incidents, '')), '') is not null) as intercorrencias,
                  avg(extract(epoch from c.extubation_at - c.induction_at))
                      filter (where c.induction_at is not null and c.extubation_at > c.induction_at) as media_anest,
                  avg(extract(epoch from r.sternal_at - c.extubation_at))
                      filter (where c.extubation_at is not null and r.sternal_at > c.extubation_at) as media_esternal
             from public.anesthesia_records r join public.surgical_cases c on c.id = r.case_id
            where c.status <> 'cancelada' and coalesce(c.induction_at, c.scheduled_at) >= %s
              and coalesce(c.induction_at, c.scheduled_at) < %s""",
        (ini_mes, (ini_mes + timedelta(days=32)).replace(day=1)))
    return {
        "andamento": _enriquecer(andamento), "hoje": _enriquecer(hoje_ag), "recentes": _enriquecer(recentes),
        "achados": _enriquecer(achados), "q": q,
        "mes": {
            "fichas": mes["fichas"] or 0, "avulsas": mes["avulsas"] or 0,
            "intercorrencias": mes["intercorrencias"] or 0,
            "media_anest": cdb.fmt_duracao(mes["media_anest"]) if mes["media_anest"] else "—",
            "media_esternal": cdb.fmt_duracao(mes["media_esternal"]) if mes["media_esternal"] else "",
            "nome": ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro",
                     "outubro", "novembro", "dezembro"][hoje.month - 1],
        },
    }
