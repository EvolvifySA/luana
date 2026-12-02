"""
webapp/internacao_db.py — Internamento.

  * Internação: o animal ocupa um box, com motivo, veterinário responsável,
    data de entrada e, no fim, a alta (ou óbito / transferência).
  * Ocorrências: tudo o que acontece com o animal internado — medicação
    (com dose, via e horário), sinais vitais, alimentação, procedimentos e
    observações — com o veterinário que fez. A medicação pode dar baixa
    direto no estoque da clínica.
  * Soro (fluidoterapia): cronômetro com iniciar, pausar, retomar e
    finalizar; o tempo total fica guardado e cada passo entra nas ocorrências.

Horários: o banco guarda em UTC; aqui tudo é mostrado e digitado no
horário de Brasília (UTC−3, sem horário de verão desde 2019).
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from . import db

BRT = timezone(timedelta(hours=-3))

TIPOS_EVENTO = {
    # tipo: (rótulo, ícone, classe da pílula)
    "medicacao":    ("Medicação",       "bi-capsule",            "pill-blue"),
    "sinais":       ("Sinais vitais",   "bi-heart-pulse",        "pill-red"),
    "alimentacao":  ("Alimentação",     "bi-cup-straw",          "pill-green"),
    "procedimento": ("Procedimento",    "bi-bandaid",            "pill-amber"),
    "ocorrencia":   ("Ocorrência",      "bi-chat-left-text",     "pill-soft"),
    "soro":         ("Soro",            "bi-droplet",            "pill-blue"),
    "anexo":        ("Anexo",           "bi-paperclip",          "pill-gray"),
    "prescricao":   ("Prescrição",      "bi-journal-medical",    "pill-blue"),
    "cancelamento": ("Cancelado",       "bi-x-octagon",          "pill-red"),
    "admissao":     ("Internação",      "bi-hospital",           "pill-gray"),
    "alta":         ("Saída",           "bi-door-open",          "pill-gray"),
}
# Tipos que o veterinário lança à mão (os outros o sistema registra sozinho).
TIPOS_MANUAIS = ["medicacao", "sinais", "alimentacao", "procedimento", "ocorrencia"]
APAGAVEIS = set(TIPOS_MANUAIS) | {"anexo"}
ANEXO_MAX = 10 * 1024 * 1024
ANEXOS_POR_VEZ = 6
VIAS = ["Oral (VO)", "Intravenosa (IV)", "Subcutânea (SC)", "Intramuscular (IM)", "Tópica", "Oftálmica",
        "Otológica", "Retal", "Inalatória"]
SAIDAS = {
    "alta":        ("Alta",        "pill-green"),
    "obito":       ("Óbito",       "pill-red"),
    "transferido": ("Transferido", "pill-gray"),
}
FLUIDOS = ["Ringer lactato", "Soro fisiológico 0,9%", "Soro glicosado 5%", "Glicofisiológico",
           "Plasma-Lyte", "Ringer simples"]

_PRONTO = False


def _init():
    global _PRONTO
    if _PRONTO:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.hospitalizations (
                    id uuid primary key default gen_random_uuid(),
                    client_id uuid references public.clients(id) on delete set null,
                    animal_id uuid references public.animals(id) on delete set null,
                    pet_name text not null,
                    species text,
                    tutor_name text,
                    phone text,
                    box text,
                    reason text,
                    veterinarian text,
                    weight numeric(8,3),
                    admitted_at timestamptz not null default now(),
                    status text not null default 'internado'
                        check (status in ('internado', 'alta', 'obito', 'transferido')),
                    discharged_at timestamptz,
                    discharge_notes text,
                    created_by text,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.hospitalization_events (
                    id uuid primary key default gen_random_uuid(),
                    hospitalization_id uuid not null references public.hospitalizations(id) on delete cascade,
                    kind text not null,
                    happened_at timestamptz not null default now(),
                    veterinarian text,
                    medication text,
                    dose text,
                    route text,
                    temperature numeric(4,1),
                    heart_rate integer,
                    resp_rate integer,
                    description text,
                    product_id uuid references public.petshop_products(id) on delete set null,
                    product_qty numeric(12,3),
                    created_by text,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.hospitalization_fluids (
                    id uuid primary key default gen_random_uuid(),
                    hospitalization_id uuid not null references public.hospitalizations(id) on delete cascade,
                    fluid text not null,
                    rate_ml_h numeric(8,2),
                    notes text,
                    veterinarian text,
                    status text not null default 'rodando' check (status in ('rodando', 'pausado', 'finalizado')),
                    started_at timestamptz not null default now(),
                    running_since timestamptz,
                    elapsed_seconds integer not null default 0,
                    finished_at timestamptz,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.hospitalization_attachments (
                    id uuid primary key default gen_random_uuid(),
                    hospitalization_id uuid not null references public.hospitalizations(id) on delete cascade,
                    event_id uuid references public.hospitalization_events(id) on delete cascade,
                    file_name text not null,
                    mime_type text not null,
                    data bytea not null,
                    created_by text,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("create index if not exists idx_hosp_attach on public.hospitalization_attachments "
                        "(hospitalization_id)")
            cur.execute("alter table public.hospitalization_attachments enable row level security")
            # Mapa de execução: a prescrição gera os horários (doses); cada dose é
            # marcada como feita (com o horário real) ou cancelada (com motivo).
            cur.execute("""
                create table if not exists public.hospitalization_prescriptions (
                    id uuid primary key default gen_random_uuid(),
                    hospitalization_id uuid not null references public.hospitalizations(id) on delete cascade,
                    kind text not null default 'medicacao',
                    description text not null,
                    dose text,
                    route text,
                    interval_hours integer,
                    starts_at timestamptz not null,
                    ends_at timestamptz,
                    product_id uuid references public.petshop_products(id) on delete set null,
                    product_qty numeric(12,3),
                    notes text,
                    prescribed_by text,
                    active boolean not null default true,
                    stopped_at timestamptz,
                    stopped_by text,
                    stop_reason text,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.hospitalization_doses (
                    id uuid primary key default gen_random_uuid(),
                    prescription_id uuid not null references public.hospitalization_prescriptions(id) on delete cascade,
                    hospitalization_id uuid not null references public.hospitalizations(id) on delete cascade,
                    scheduled_at timestamptz not null,
                    status text not null default 'pendente' check (status in ('pendente', 'feito', 'cancelado')),
                    done_at timestamptz,
                    done_by text,
                    note text,
                    event_id uuid references public.hospitalization_events(id) on delete set null,
                    updated_at timestamptz,
                    unique (prescription_id, scheduled_at)
                )
            """)
            cur.execute("create index if not exists idx_hosp_doses_when on public.hospitalization_doses (scheduled_at)")
            cur.execute("create index if not exists idx_hosp_doses_hosp on public.hospitalization_doses (hospitalization_id)")
            cur.execute("create index if not exists idx_hosp_presc_hosp on public.hospitalization_prescriptions (hospitalization_id)")
            for t in ("hospitalization_prescriptions", "hospitalization_doses"):
                cur.execute(f"alter table public.{t} enable row level security")
            cur.execute("create index if not exists idx_hosp_status on public.hospitalizations (status, admitted_at)")
            cur.execute("create index if not exists idx_hosp_animal on public.hospitalizations (animal_id)")
            cur.execute("create index if not exists idx_hosp_events on public.hospitalization_events "
                        "(hospitalization_id, happened_at desc)")
            cur.execute("create index if not exists idx_hosp_fluids on public.hospitalization_fluids (hospitalization_id)")
            for t in ("hospitalizations", "hospitalization_events", "hospitalization_fluids"):
                cur.execute(f"alter table public.{t} enable row level security")
        conn.commit()
    _PRONTO = True


# ─── Horários ────────────────────────────────────────────────────────────────

def agora():
    return datetime.now(BRT)


def local(dt):
    """timestamptz do banco -> horário de Brasília."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(BRT)


def fmt_dh(dt):
    d = local(dt)
    return d.strftime("%d/%m/%Y %H:%M") if d else ""


def fmt_duracao(seg):
    seg = int(seg or 0)
    h, resto = divmod(seg, 3600)
    m = resto // 60
    if h and m:
        return f"{h}h {m:02d}min"
    if h:
        return f"{h}h"
    return f"{m}min" if m else "menos de 1 min"


def _quando(texto):
    """'2026-12-02T14:30' (campo datetime-local) -> datetime em Brasília. Vazio = agora."""
    texto = (texto or "").strip()
    if not texto:
        return None          # o banco usa now() (relógio do banco)
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M"):
        try:
            d = datetime.strptime(texto, fmt).replace(tzinfo=BRT)
            break
        except ValueError:
            continue
    else:
        raise ValueError("Horário inválido. Use dia e hora, ex.: 02/12/2026 14:30.")
    if d > agora() + timedelta(minutes=5):
        raise ValueError("O horário não pode estar no futuro.")
    return d


def _num(texto, campo, tipo=Decimal):
    t = (texto or "").strip().replace(",", ".")
    if not t:
        return None
    try:
        v = tipo(t) if tipo is not int else int(float(t))
    except Exception:
        raise ValueError(f"{campo} inválido(a).")
    if v < 0:
        raise ValueError(f"{campo} não pode ser negativo(a).")
    return v


def _txt(dados, chave, limite=300):
    return (dados.get(chave) or "").strip()[:limite] or None


# ─── Internações ─────────────────────────────────────────────────────────────

def _dias(entrada, saida=None):
    fim = local(saida) if saida else agora()
    seg = (fim - local(entrada)).total_seconds()
    dias = int(seg // 86400)
    horas = int(seg % 86400 // 3600)
    if dias:
        return f"{dias} dia{'s' if dias > 1 else ''}" + (f" e {horas}h" if horas else "")
    return f"{horas}h" if horas else "menos de 1h"


def _map_internacao(r):
    saida = SAIDAS.get(r["status"])
    return {
        "id": str(r["id"]),
        "pet": r["pet_name"], "especie": r.get("species") or "",
        "tutor": r.get("tutor_name") or "", "fone": r.get("phone") or "",
        "id_cliente": str(r["client_id"]) if r.get("client_id") else "",
        "id_animal": str(r["animal_id"]) if r.get("animal_id") else "",
        "box": r.get("box") or "",
        "motivo": r.get("reason") or "",
        "vet": r.get("veterinarian") or "",
        "peso": f"{Decimal(r['weight']).normalize():f}".replace(".", ",") if r.get("weight") else "",
        "entrada": fmt_dh(r["admitted_at"]),
        "tempo": _dias(r["admitted_at"], r.get("discharged_at")),
        "status": r["status"],
        "internado": r["status"] == "internado",
        "saida_rotulo": saida[0] if saida else "", "saida_classe": saida[1] if saida else "",
        "saida": fmt_dh(r.get("discharged_at")),
        "saida_obs": r.get("discharge_notes") or "",
        # Preenchidos pelo painel:
        "ultimo": r.get("ultimo_evento"), "ultimo_quando": fmt_dh(r.get("ultimo_quando")),
        "soros": [],
    }


def internar(dados, id_cliente="", id_animal="", usuario=""):
    _init()
    client = db._resolve_client_pg(id_cliente) if id_cliente else None
    animal = db._resolve_animal_pg(id_animal) if id_animal else None
    pet = (animal or {}).get("name") or _txt(dados, "pet", 120)
    if not pet:
        raise ValueError("Informe o nome do animal.")
    if animal:
        ja = db._pg_fetchone("select id from public.hospitalizations where animal_id = %s and status = 'internado'",
                             (animal["id"],))
        if ja:
            raise ValueError(f"{pet.title()} já está internado(a).")
    entrada = _quando(dados.get("entrada"))
    vet = _txt(dados, "vet", 120) or usuario or None      # responsável (pode ser outro vet)
    motivo = _txt(dados, "motivo", 1000)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.hospitalizations
                     (client_id, animal_id, pet_name, species, tutor_name, phone, box, reason,
                      veterinarian, weight, admitted_at, created_by)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, coalesce(%s, now()), %s) returning id""",
                ((client or {}).get("id"), (animal or {}).get("id"), pet,
                 (animal or {}).get("species") or _txt(dados, "especie", 60),
                 (client or {}).get("name") or _txt(dados, "tutor", 160),
                 (client or {}).get("mobile") or (client or {}).get("phone") or _txt(dados, "fone", 40),
                 _txt(dados, "box", 40), motivo, vet,
                 _num(dados.get("peso"), "Peso"), entrada, usuario or None),
            )
            novo = cur.fetchone()[0]
            cur.execute(
                """insert into public.hospitalization_events
                     (hospitalization_id, kind, happened_at, veterinarian, description, created_by)
                   values (%s, 'admissao', coalesce(%s, now()), %s, %s, %s)""",
                (novo, entrada, usuario or vet, "Animal internado" + (f" no box {_txt(dados, 'box', 40)}" if _txt(dados, 'box', 40) else "")
                 + (f". Motivo: {motivo}" if motivo else "."), usuario or None),
            )
        conn.commit()
    return str(novo)


def _soros_de(ids):
    if not ids:
        return {}
    rows = db._pg_fetchall(
        """select *, (elapsed_seconds + case when status = 'rodando' and running_since is not null then greatest(extract(epoch from now() - running_since), 0) else 0 end)::int as segundos_agora from public.hospitalization_fluids where hospitalization_id = any(%s::uuid[])
            order by (status = 'finalizado'), started_at desc""",
        (list(ids),))
    out = {}
    for r in rows:
        out.setdefault(str(r["hospitalization_id"]), []).append(_map_soro(r))
    return out


def internados():
    """Painel: animais internados agora, com a última ocorrência e o soro."""
    _init()
    rows = db._pg_fetchall(
        """select h.*, e.ultimo_evento, e.ultimo_quando
             from public.hospitalizations h
             left join lateral (
                  select coalesce(nullif(concat_ws(' · ', medication, dose), ''), description, kind) as ultimo_evento,
                         happened_at as ultimo_quando
                    from public.hospitalization_events
                   where hospitalization_id = h.id and kind <> 'admissao'
                   order by happened_at desc limit 1) e on true
            where h.status = 'internado'
            order by nullif(h.box, '') nulls last, h.admitted_at""")
    lista = [_map_internacao(r) for r in rows]
    soros = _soros_de([i["id"] for i in lista])
    atras = {}
    for d in atrasadas():
        atras[d["internacao_id"]] = atras.get(d["internacao_id"], 0) + 1
    for i in lista:
        i["soros"] = [s for s in soros.get(i["id"], []) if s["status"] != "finalizado"]
        i["n_atrasadas"] = atras.get(i["id"], 0)
    return lista


def saidas_recentes(limite=15):
    _init()
    rows = db._pg_fetchall(
        "select * from public.hospitalizations where status <> 'internado' order by discharged_at desc limit %s",
        (limite,))
    return [_map_internacao(r) for r in rows]


def get_internacao(internacao_id):
    _init()
    if not db._uuid_or_none(internacao_id):
        return None
    r = db._pg_fetchone("select * from public.hospitalizations where id = %s::uuid", (internacao_id,))
    if not r:
        return None
    i = _map_internacao(r)
    i["soros"] = _soros_de([i["id"]]).get(i["id"], [])
    return i


def internacoes_cliente(id_cliente):
    """Internações de todos os pets do cliente (mais recente primeiro)."""
    _init()
    client = db._resolve_client_pg(id_cliente) if id_cliente else None
    if not client:
        return []
    rows = db._pg_fetchall("select * from public.hospitalizations where client_id = %s order by admitted_at desc",
                           (client["id"],))
    out = []
    for r in rows:
        m = _map_internacao(r)
        m["entrada_iso"] = r["admitted_at"].isoformat()
        out.append(m)
    return out


def internacoes_do_animal(id_animal):
    _init()
    animal = db._resolve_animal_pg(id_animal) if id_animal else None
    if not animal:
        return []
    rows = db._pg_fetchall("select * from public.hospitalizations where animal_id = %s order by admitted_at desc",
                           (animal["id"],))
    return [_map_internacao(r) for r in rows]


def atualizar_internacao(internacao_id, dados):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """update public.hospitalizations set box = %s, reason = %s, veterinarian = %s, weight = %s
                    where id = %s::uuid""",
                (_txt(dados, "box", 40), _txt(dados, "motivo", 1000), _txt(dados, "vet", 120),
                 _num(dados.get("peso"), "Peso"), internacao_id))
        conn.commit()


def dar_saida(internacao_id, tipo, obs="", vet="", usuario=""):
    """Alta, óbito ou transferência. Soros que ainda estão rodando são finalizados."""
    _init()
    if tipo not in SAIDAS:
        raise ValueError("Escolha alta, óbito ou transferência.")
    i = get_internacao(internacao_id)
    if not i:
        raise ValueError("Internação não encontrada.")
    if not i["internado"]:
        raise ValueError("Este animal já saiu do internamento.")
    for s in i["soros"]:
        if s["status"] != "finalizado":
            soro_acao(s["id"], "finalizar", vet, usuario)
    # Prescrições ativas são encerradas e as doses que faltavam ficam canceladas.
    for p in prescricoes(internacao_id):
        if p["ativa"]:
            suspender_prescricao(p["id"], f"saída do internamento ({SAIDAS[tipo][0].lower()})", usuario)
    obs = (obs or "").strip()[:1000] or None
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """update public.hospitalizations set status = %s, discharged_at = now(), discharge_notes = %s
                    where id = %s::uuid and status = 'internado'""",
                (tipo, obs, internacao_id))
            cur.execute(
                """insert into public.hospitalization_events
                     (hospitalization_id, kind, veterinarian, description, created_by)
                   values (%s::uuid, 'alta', %s, %s, %s)""",
                (internacao_id, usuario or vet or None,
                 SAIDAS[tipo][0] + f" após {i['tempo']} de internação" + (f". {obs}" if obs else "."), usuario or None))
        conn.commit()


def reabrir(internacao_id, usuario=""):
    """Desfaz a saída (ex.: alta dada por engano)."""
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.hospitalizations set status = 'internado', discharged_at = null,
                             discharge_notes = null where id = %s::uuid""", (internacao_id,))
            cur.execute("""insert into public.hospitalization_events
                             (hospitalization_id, kind, description, created_by)
                           values (%s::uuid, 'ocorrencia', 'Saída desfeita: o animal voltou ao internamento.', %s)""",
                        (internacao_id, usuario or None))
        conn.commit()


def apagar_internacao(internacao_id):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.hospitalizations where id = %s::uuid", (internacao_id,))
        conn.commit()


# ─── Ocorrências ─────────────────────────────────────────────────────────────

def _map_evento(r):
    rotulo, icone, classe = TIPOS_EVENTO.get(r["kind"], ("?", "bi-dot", "pill-gray"))
    sinais = []
    if r.get("temperature") is not None:
        sinais.append(f"T {str(r['temperature']).replace('.', ',')} °C")
    if r.get("heart_rate") is not None:
        sinais.append(f"FC {r['heart_rate']} bpm")
    if r.get("resp_rate") is not None:
        sinais.append(f"FR {r['resp_rate']} mpm")
    d = local(r["happened_at"])
    return {
        "id": str(r["id"]), "tipo": r["kind"], "rotulo": rotulo, "icone": icone, "classe": classe,
        "quando": d.strftime("%d/%m/%Y %H:%M"), "hora": d.strftime("%H:%M"), "dia": d.strftime("%d/%m/%Y"),
        "vet": r.get("veterinarian") or "",
        "medicamento": r.get("medication") or "", "dose": r.get("dose") or "", "via": r.get("route") or "",
        "sinais": " · ".join(sinais),
        "descricao": r.get("description") or "",
        "estoque": (f"{str(Decimal(r['product_qty']).normalize()).replace('.', ',')} {r.get('product_unit') or ''} "
                    f"baixado(s) do estoque") if r.get("product_qty") else "",
        "manual": r["kind"] in APAGAVEIS and not r.get("do_mapa"),
        "do_mapa": bool(r.get("do_mapa")),
        "anexos": [],
        # Quando foi lançado no sistema (pode ser depois de quando foi feito).
        "registrado": fmt_dh(r.get("created_at")) if r.get("created_at") else "",
        "por": r.get("created_by") or r.get("veterinarian") or "",
        "temperatura": str(r["temperature"]).replace(".", ",") if r.get("temperature") is not None else "",
        "fc": r.get("heart_rate"), "fr": r.get("resp_rate"),
    }


def relatorio(internacao_id):
    """Tudo da internação, em ordem do mais antigo para o mais novo, para o PDF."""
    import base64
    i = get_internacao(internacao_id)
    if not i:
        return None
    lista = list(reversed(eventos(internacao_id)))
    cliente = db.get_cliente(i["id_cliente"]) if i["id_cliente"] else None
    animal = None
    if cliente and i["id_animal"]:
        animal = next((a for a in db.get_animais_cliente(i["id_cliente"]) if a.get("id_animal") == i["id_animal"]), None)
    # Fotos anexadas entram no PDF; PDFs anexados aparecem só pelo nome.
    fotos = []
    rows = db._pg_fetchall(
        """select a.file_name, a.mime_type, a.data, a.created_at, e.description
             from public.hospitalization_attachments a
             left join public.hospitalization_events e on e.id = a.event_id
            where a.hospitalization_id = %s::uuid and a.mime_type <> 'application/pdf'
            order by a.created_at limit 12""", (internacao_id,))
    for r in rows:
        fotos.append({"nome": r["file_name"], "quando": fmt_dh(r["created_at"]), "legenda": r.get("description") or "",
                      "src": f"data:{r['mime_type']};base64," + base64.b64encode(bytes(r["data"])).decode("ascii")})
    return {
        "i": i, "eventos": lista, "cliente": cliente, "animal": animal,
        "medicacoes": [e for e in lista if e["tipo"] == "medicacao"],
        "sinais": [e for e in lista if e["tipo"] == "sinais"],
        "soros": sorted(i["soros"], key=lambda s: s["inicio_iso"]),
        "anexos": listar_anexos(internacao_id), "fotos": fotos,
        "prescricoes": prescricoes(internacao_id),
        "emitido": agora().strftime("%d/%m/%Y às %H:%M"),
    }


def eventos(internacao_id):
    _init()
    rows = db._pg_fetchall(
        """select e.*, p.unit as product_unit,
                  exists(select 1 from public.hospitalization_doses d where d.event_id = e.id) as do_mapa
             from public.hospitalization_events e
             left join public.petshop_products p on p.id = e.product_id
            where e.hospitalization_id = %s::uuid order by e.happened_at desc, e.created_at desc""",
        (internacao_id,))
    lista = [_map_evento(r) for r in rows]
    por_evento = {}
    for a in listar_anexos(internacao_id):
        por_evento.setdefault(a["evento_id"], []).append(a)
    for e in lista:
        e["anexos"] = por_evento.get(e["id"], [])
    return lista


# ─── Anexos (receita, exame, foto…) ──────────────────────────────────────────

def _ler_arquivos(arquivos):
    """Valida os arquivos enviados -> [(nome, mime, bytes)]. Sem arquivo -> []."""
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


def _gravar_anexos(cur, internacao_id, evento_id, lidos, usuario=""):
    for nome, mime, dados in lidos:
        cur.execute(
            """insert into public.hospitalization_attachments
                 (hospitalization_id, event_id, file_name, mime_type, data, created_by)
               values (%s::uuid, %s, %s, %s, %s, %s)""",
            (internacao_id, evento_id, nome, mime, db.psycopg2.Binary(dados), usuario or None))


def _tamanho(n):
    return f"{n / 1024 / 1024:.1f} MB".replace(".", ",") if n > 1024 * 1024 else f"{max(1, n // 1024)} KB"


def listar_anexos(internacao_id):
    _init()
    rows = db._pg_fetchall(
        """select id, event_id, file_name, mime_type, created_at, length(data) as tamanho
             from public.hospitalization_attachments where hospitalization_id = %s::uuid
            order by created_at desc""",
        (internacao_id,))
    return [{
        "id": str(r["id"]), "evento_id": str(r["event_id"]) if r.get("event_id") else "",
        "nome": r["file_name"], "pdf": r["mime_type"] == "application/pdf",
        "quando": fmt_dh(r["created_at"]), "tamanho": _tamanho(r["tamanho"]),
    } for r in rows]


def get_anexo(anexo_id):
    _init()
    if not db._uuid_or_none(anexo_id):
        return None
    return db._pg_fetchone(
        "select hospitalization_id, file_name, mime_type, data from public.hospitalization_attachments "
        "where id = %s::uuid", (anexo_id,))


def anexar(internacao_id, arquivos, legenda="", vet="", usuario=""):
    """Anexo avulso: entra na linha do tempo como uma ocorrência 'Anexo'."""
    _init()
    if not get_internacao(internacao_id):
        raise ValueError("Internação não encontrada.")
    lidos = _ler_arquivos(arquivos)
    if not lidos:
        raise ValueError("Escolha pelo menos um arquivo.")
    legenda = (legenda or "").strip()[:300]
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.hospitalization_events
                     (hospitalization_id, kind, veterinarian, description, created_by)
                   values (%s::uuid, 'anexo', %s, %s, %s) returning id""",
                (internacao_id, usuario or vet or None, legenda or None, usuario or None))
            evento_id = cur.fetchone()[0]
            _gravar_anexos(cur, internacao_id, evento_id, lidos, usuario)
        conn.commit()
    return len(lidos)


def registrar_evento(internacao_id, dados, usuario="", arquivos=None):
    """Lança uma ocorrência (com anexos, se vierem). Se vier um item do estoque da
    clínica, dá baixa (uso)."""
    _init()
    from . import petshop_db as pdb
    i = get_internacao(internacao_id)
    if not i:
        raise ValueError("Internação não encontrada.")
    tipo = dados.get("tipo")
    if tipo not in TIPOS_MANUAIS:
        raise ValueError("Escolha o tipo da ocorrência.")
    lidos = _ler_arquivos(arquivos)
    quando = _quando(dados.get("quando"))
    vet = usuario or _txt(dados, "vet", 120) or None
    med, dose, via = _txt(dados, "medicamento", 160), _txt(dados, "dose", 80), _txt(dados, "via", 60)
    temp = _num(dados.get("temperatura"), "Temperatura")
    fc = _num(dados.get("fc"), "Frequência cardíaca", int)
    fr = _num(dados.get("fr"), "Frequência respiratória", int)
    desc = _txt(dados, "descricao", 2000)

    produto_id = qtd = None
    if tipo == "medicacao":
        produto = pdb.get_produto(dados.get("produto_id"), "clinica") if dados.get("produto_id") else None
        if produto:
            med = med or produto["nome"]
            qtd = pdb._numero(dados.get("produto_qtd"), "a quantidade do estoque", obrigatorio=True, positivo=True)
            produto_id = produto["id"]
        if not med:
            raise ValueError("Informe o medicamento.")
    elif tipo == "sinais":
        if temp is None and fc is None and fr is None and not desc:
            raise ValueError("Informe ao menos um sinal vital ou uma observação.")
    elif not desc and not lidos:
        raise ValueError("Descreva a ocorrência.")

    if produto_id:
        # Baixa primeiro: se não houver saldo, nada é gravado.
        pdb.movimentar(produto_id, "uso", str(qtd), obs=f"Internamento · {i['pet'].title()}"
                       + (f" (box {i['box']})" if i["box"] else ""), usuario=usuario)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.hospitalization_events
                     (hospitalization_id, kind, happened_at, veterinarian, medication, dose, route,
                      temperature, heart_rate, resp_rate, description, product_id, product_qty, created_by)
                   values (%s::uuid, %s, coalesce(%s, now()), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id""",
                (internacao_id, tipo, quando, vet, med if tipo == "medicacao" else None,
                 dose if tipo == "medicacao" else None, via if tipo == "medicacao" else None,
                 temp, fc, fr, desc, produto_id, qtd, usuario or None))
            _gravar_anexos(cur, internacao_id, cur.fetchone()[0], lidos, usuario)
        conn.commit()


def apagar_evento(evento_id):
    """Apaga uma ocorrência lançada à mão (e os anexos dela). A baixa de estoque é devolvida."""
    _init()
    from . import petshop_db as pdb
    r = db._pg_fetchone("select * from public.hospitalization_events where id = %s::uuid", (evento_id,))
    if not r or r["kind"] not in APAGAVEIS:
        raise ValueError("Esta ocorrência não pode ser apagada.")
    if db._pg_fetchone("select 1 from public.hospitalization_doses where event_id = %s::uuid", (evento_id,)):
        raise ValueError("Esta ocorrência veio do mapa de execução: para desfazer, use o mapa.")
    if r.get("product_id") and r.get("product_qty"):
        pdb.movimentar(str(r["product_id"]), "entrada", str(r["product_qty"]),
                       obs="Devolução · medicação do internamento apagada")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.hospitalization_events where id = %s::uuid", (evento_id,))
        conn.commit()
    return str(r["hospitalization_id"])


def vets_usados():
    """Nomes de veterinários já usados, para sugerir no campo."""
    _init()
    rows = db._pg_fetchall(
        """select veterinarian as v from public.hospitalization_events where veterinarian is not null
           union select veterinarian from public.hospitalizations where veterinarian is not null
           limit 30""")
    return sorted({r["v"] for r in rows if r["v"]})


# ─── Soro (fluidoterapia) ────────────────────────────────────────────────────

def _segundos(r):
    # Contado pelo relógio do banco (segundos_agora), para não depender do relógio do servidor.
    if r.get("segundos_agora") is not None:
        return max(int(r["segundos_agora"]), 0)
    seg = int(r.get("elapsed_seconds") or 0)
    if r["status"] == "rodando" and r.get("running_since"):
        seg += int((datetime.now(timezone.utc) - r["running_since"]).total_seconds())
    return max(seg, 0)


def _map_soro(r):
    seg = _segundos(r)
    taxa = r.get("rate_ml_h")
    return {
        "id": str(r["id"]), "internacao_id": str(r["hospitalization_id"]),
        "fluido": r["fluid"], "taxa": float(taxa) if taxa is not None else None,
        "taxa_txt": (f"{Decimal(taxa).normalize():f}".replace(".", ",") + " ml/h") if taxa is not None else "",
        "obs": r.get("notes") or "", "vet": r.get("veterinarian") or "",
        "status": r["status"],
        "segundos": seg, "duracao": fmt_duracao(seg),
        "volume": round(float(taxa) * seg / 3600) if taxa else None,
        "inicio": fmt_dh(r["started_at"]), "fim": fmt_dh(r.get("finished_at")),
        "inicio_iso": r["started_at"].isoformat(),
    }


def iniciar_soro(internacao_id, dados, usuario=""):
    _init()
    i = get_internacao(internacao_id)
    if not i or not i["internado"]:
        raise ValueError("O animal não está internado.")
    fluido = _txt(dados, "fluido", 120)
    if not fluido:
        raise ValueError("Informe o tipo de soro.")
    taxa = _num(dados.get("taxa"), "Taxa (ml/h)")
    vet = usuario or _txt(dados, "vet", 120) or None
    obs = _txt(dados, "obs", 300)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.hospitalization_fluids
                     (hospitalization_id, fluid, rate_ml_h, notes, veterinarian, status, running_since)
                   values (%s::uuid, %s, %s, %s, %s, 'rodando', now())""",
                (internacao_id, fluido, taxa, obs, vet))
            cur.execute(
                """insert into public.hospitalization_events
                     (hospitalization_id, kind, veterinarian, description, created_by)
                   values (%s::uuid, 'soro', %s, %s, %s)""",
                (internacao_id, vet, f"Soro iniciado: {fluido}"
                 + (f" a {str(taxa).replace('.', ',')} ml/h" if taxa else "") + (f". {obs}" if obs else ""),
                 usuario or None))
        conn.commit()


def soro_acao(soro_id, acao, vet="", usuario=""):
    """pausar | retomar | finalizar."""
    _init()
    if acao not in ("pausar", "retomar", "finalizar"):
        raise ValueError("Ação inválida.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("select *, (elapsed_seconds + case when status = 'rodando' and running_since is not null then greatest(extract(epoch from now() - running_since), 0) else 0 end)::int as segundos_agora from public.hospitalization_fluids where id = %s::uuid for update", (soro_id,))
            row = cur.fetchone()
            if not row:
                raise ValueError("Soro não encontrado.")
            r = dict(zip([c.name for c in cur.description], row))
            seg = _segundos(r)
            if acao == "pausar":
                if r["status"] != "rodando":
                    raise ValueError("O soro não está rodando.")
                cur.execute("""update public.hospitalization_fluids set status = 'pausado', running_since = null,
                                 elapsed_seconds = %s where id = %s::uuid""", (seg, soro_id))
                texto = f"Soro pausado ({r['fluid']}) com {fmt_duracao(seg)} correndo"
            elif acao == "retomar":
                if r["status"] != "pausado":
                    raise ValueError("O soro não está pausado.")
                cur.execute("""update public.hospitalization_fluids set status = 'rodando', running_since = now()
                                where id = %s::uuid""", (soro_id,))
                texto = f"Soro retomado ({r['fluid']})"
            else:
                if r["status"] == "finalizado":
                    raise ValueError("Este soro já foi finalizado.")
                cur.execute("""update public.hospitalization_fluids set status = 'finalizado', running_since = null,
                                 elapsed_seconds = %s, finished_at = now() where id = %s::uuid""", (seg, soro_id))
                vol = round(float(r["rate_ml_h"]) * seg / 3600) if r.get("rate_ml_h") else None
                texto = (f"Soro finalizado ({r['fluid']}). Tempo total: {fmt_duracao(seg)}"
                         + (f", cerca de {vol} ml" if vol else ""))
            cur.execute(
                """insert into public.hospitalization_events
                     (hospitalization_id, kind, veterinarian, description, created_by)
                   values (%s, 'soro', %s, %s, %s)""",
                (r["hospitalization_id"], usuario or vet or None, texto + ".", usuario or None))
        conn.commit()
    return str(r["hospitalization_id"])


# ─── Mapa de execução (prescrições e horários) ───────────────────────────────
# A prescrição gera os horários. Quem faz marca "feito" e o sistema guarda o dia e
# a hora reais, para comparar com o previsto. Horário não se muda: só se cancela
# (com motivo), e tudo vai para o histórico.

TOLERANCIA_MIN = 20           # até 20 min antes/depois conta como "no horário"; passou disso, atrasado
HORIZONTE_H = 48              # prescrição sem fim: horários gerados até 48h à frente
MAX_DIAS = 60
TIPOS_PRESCRICAO = {
    "medicacao":    "Medicação",
    "procedimento": "Procedimento",
    "alimentacao":  "Alimentação",
    "sinais":       "Aferir sinais vitais",
    "ocorrencia":   "Outro cuidado",
}
INTERVALOS = [2, 4, 6, 8, 12, 24, 48]


class DoseAntecipada(ValueError):
    """Dose marcada antes do horário sem a confirmação de quem fez."""


def _quando_prescricao(texto):
    """Início da prescrição: pode ser no futuro (até 7 dias) ou até 2 dias atrás."""
    texto = (texto or "").strip()
    if not texto:
        return None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M"):
        try:
            d = datetime.strptime(texto, fmt).replace(tzinfo=BRT)
            break
        except ValueError:
            continue
    else:
        raise ValueError("Horário da primeira dose inválido.")
    if d > agora() + timedelta(days=7):
        raise ValueError("A primeira dose não pode ser daqui a mais de 7 dias.")
    if d < agora() - timedelta(days=2):
        raise ValueError("A primeira dose não pode ser de mais de 2 dias atrás.")
    return d


def _frequencia(intervalo):
    if not intervalo:
        return "dose única"
    if intervalo == 24:
        return "1 vez ao dia"
    if intervalo == 48:
        return "dia sim, dia não"
    return f"de {intervalo} em {intervalo}h"


def _map_prescricao(r):
    partes = [r["description"], r.get("dose"), r.get("route")]
    feitas, total = r.get("feitas") or 0, r.get("total") or 0
    return {
        "id": str(r["id"]), "internacao_id": str(r["hospitalization_id"]),
        "tipo": r["kind"], "tipo_rotulo": TIPOS_PRESCRICAO.get(r["kind"], "Cuidado"),
        "descricao": r["description"], "dose": r.get("dose") or "", "via": r.get("route") or "",
        "titulo": " · ".join(p for p in partes if p),
        "intervalo": r.get("interval_hours"), "frequencia": _frequencia(r.get("interval_hours")),
        "inicio": fmt_dh(r["starts_at"]), "fim": fmt_dh(r.get("ends_at")),
        "sem_fim": bool(r.get("interval_hours")) and not r.get("ends_at"),
        "obs": r.get("notes") or "", "por": r.get("prescribed_by") or "",
        "ativa": r["active"], "suspensa_em": fmt_dh(r.get("stopped_at")),
        "suspensa_por": r.get("stopped_by") or "", "motivo": r.get("stop_reason") or "",
        "feitas": feitas, "total": total, "atrasadas": r.get("atrasadas") or 0,
        "canceladas": r.get("canceladas") or 0,
        "produto_id": str(r["product_id"]) if r.get("product_id") else "",
        "produto_qtd": f"{Decimal(r['product_qty']).normalize():f}".replace(".", ",") if r.get("product_qty") else "",
        "produto_nome": r.get("product_name") or "",
    }


def _estender(cur, ate_horas=HORIZONTE_H, extra_ate=None):
    """Gera os próximos horários das prescrições sem data de fim (sob demanda)."""
    cur.execute(
        """insert into public.hospitalization_doses (prescription_id, hospitalization_id, scheduled_at)
           select p.id, p.hospitalization_id, g
             from public.hospitalization_prescriptions p
             join public.hospitalizations h on h.id = p.hospitalization_id and h.status = 'internado'
             cross join lateral generate_series(
                   p.starts_at,
                   greatest(now() + make_interval(hours => %s), coalesce(%s::timestamptz, now())),
                   make_interval(hours => p.interval_hours)) g
            where p.active and p.ends_at is null and p.interval_hours > 0
           on conflict (prescription_id, scheduled_at) do nothing""",
        (ate_horas, extra_ate))


def estender_prescricoes(ate=None):
    _init()
    limite = agora() + timedelta(days=MAX_DIAS)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            _estender(cur, extra_ate=min(ate, limite) if ate else None)
        conn.commit()


def criar_prescricao(internacao_id, dados, usuario=""):
    """Prescreve um cuidado: dose única (num horário) ou de X em X horas, por N dias
    ou até ser suspensa."""
    _init()
    from . import petshop_db as pdb
    i = get_internacao(internacao_id)
    if not i or not i["internado"]:
        raise ValueError("O animal não está internado.")
    tipo = dados.get("tipo") or "medicacao"
    if tipo not in TIPOS_PRESCRICAO:
        raise ValueError("Escolha o tipo da prescrição.")
    produto = (pdb.get_produto(dados.get("produto_id"), "clinica")
               if dados.get("produto_id") and tipo == "medicacao" else None)
    desc = _txt(dados, "descricao", 160) or (produto or {}).get("nome")
    if not desc:
        raise ValueError("Informe o que deve ser feito (ex.: o medicamento).")
    dose, via = _txt(dados, "dose", 80), _txt(dados, "via", 60)
    inicio = _quando_prescricao(dados.get("inicio"))
    if not inicio:
        raise ValueError("Informe o dia e a hora da primeira dose.")
    intervalo = _num(dados.get("intervalo"), "Intervalo", int) if dados.get("frequencia") != "unica" else None
    if intervalo is not None and not 1 <= intervalo <= 72:
        raise ValueError("O intervalo deve ser entre 1 e 72 horas.")
    if dados.get("frequencia") == "intervalo" and not intervalo:
        raise ValueError("Informe de quantas em quantas horas.")
    dias = _num(dados.get("dias"), "Duração (dias)", int) if intervalo else None
    if dias is not None and not 1 <= dias <= MAX_DIAS:
        raise ValueError(f"A duração deve ser entre 1 e {MAX_DIAS} dias (ou deixe vazio para até suspender).")
    fim = inicio + timedelta(days=dias) if dias else None
    qtd = None
    if produto:
        qtd = pdb._numero(dados.get("produto_qtd"), "a quantidade por dose", obrigatorio=True, positivo=True)
    obs = _txt(dados, "obs", 500)

    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.hospitalization_prescriptions
                     (hospitalization_id, kind, description, dose, route, interval_hours, starts_at, ends_at,
                      product_id, product_qty, notes, prescribed_by)
                   values (%s::uuid, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id""",
                (internacao_id, tipo, desc, dose, via if tipo == "medicacao" else None, intervalo or None,
                 inicio, fim, (produto or {}).get("id"), qtd, obs, usuario or None))
            presc_id = cur.fetchone()[0]
            if not intervalo:
                cur.execute("""insert into public.hospitalization_doses (prescription_id, hospitalization_id, scheduled_at)
                               values (%s, %s::uuid, %s)""", (presc_id, internacao_id, inicio))
            elif fim:
                cur.execute(
                    """insert into public.hospitalization_doses (prescription_id, hospitalization_id, scheduled_at)
                       select %s, %s::uuid, g from generate_series(%s::timestamptz, %s::timestamptz - interval '1 second',
                                                                  make_interval(hours => %s)) g""",
                    (presc_id, internacao_id, inicio, fim, intervalo))
            else:
                _estender(cur)
            cur.execute("select count(*) from public.hospitalization_doses where prescription_id = %s", (presc_id,))
            n = cur.fetchone()[0]
            titulo = " · ".join(p for p in (desc, dose, via if tipo == "medicacao" else None) if p)
            texto = (f"Prescrito: {titulo}, {_frequencia(intervalo)}"
                     + (f" por {dias} dia{'s' if dias > 1 else ''}" if dias else (" até suspender" if intervalo else ""))
                     + f". Primeira dose: {inicio.strftime('%d/%m %H:%M')}"
                     + (f" ({n} horários)" if fim else "") + (f". {obs}" if obs else "."))
            cur.execute(
                """insert into public.hospitalization_events
                     (hospitalization_id, kind, veterinarian, description, created_by)
                   values (%s::uuid, 'prescricao', %s, %s, %s)""",
                (internacao_id, usuario or None, texto, usuario or None))
        conn.commit()
    return str(presc_id)


def prescricoes(internacao_id):
    _init()
    rows = db._pg_fetchall(
        """select p.*, pr.name as product_name,
                  count(d.id) filter (where d.status = 'feito') as feitas,
                  count(d.id) as total,
                  count(d.id) filter (where d.status = 'cancelado') as canceladas,
                  count(d.id) filter (where d.status = 'pendente'
                                       and d.scheduled_at < now() - make_interval(mins => %s)) as atrasadas
             from public.hospitalization_prescriptions p
             left join public.hospitalization_doses d on d.prescription_id = p.id
             left join public.petshop_products pr on pr.id = p.product_id
            where p.hospitalization_id = %s::uuid
            group by p.id, pr.name
            order by p.active desc, p.created_at""",
        (TOLERANCIA_MIN, internacao_id))
    return [_map_prescricao(r) for r in rows]


def _minutos_txt(seg):
    return fmt_duracao(abs(int(seg)))


def _compacto(seg):
    """9h16 / 45min — para caber no bloquinho do mapa."""
    m = abs(int(seg)) // 60
    h, m = divmod(m, 60)
    return f"{h}h{m:02d}" if h else f"{m}min"


def _map_dose(r):
    prev = local(r["scheduled_at"])
    agora_db = r["agora_db"]
    d = {
        "id": str(r["id"]), "prescricao_id": str(r["prescription_id"]),
        "internacao_id": str(r["hospitalization_id"]),
        "previsto": prev.strftime("%H:%M"), "previsto_dia": prev.strftime("%d/%m"),
        "previsto_iso": prev.isoformat(), "hora": prev.hour,
        "status": r["status"], "por": r.get("done_by") or "", "obs": r.get("note") or "",
        "feito_em": "", "feito_dia": "", "situacao": "", "aviso": "",
        "por_curto": (r.get("done_by") or "").split(" ")[0], "curto": "",
    }
    if r["status"] == "feito":
        feito = local(r["done_at"])
        d["feito_em"], d["feito_dia"] = feito.strftime("%H:%M"), feito.strftime("%d/%m")
        dif = (r["done_at"] - r["scheduled_at"]).total_seconds()
        if dif > TOLERANCIA_MIN * 60:
            d["situacao"], d["aviso"] = "feito_atraso", f"Feito com {_minutos_txt(dif)} de atraso"
            d["curto"] = f"Feito {d['feito_em']} · +{_compacto(dif)}"
        elif dif < -TOLERANCIA_MIN * 60:
            d["situacao"], d["aviso"] = "feito_antes", f"Feito {_minutos_txt(dif)} antes do horário"
            d["curto"] = f"Feito {d['feito_em']} · −{_compacto(dif)}"
        else:
            d["situacao"], d["aviso"] = "feito", "Feito no horário"
            d["curto"] = f"Feito {d['feito_em']}"
    elif r["status"] == "cancelado":
        d["situacao"], d["aviso"] = "cancelado", "Cancelado" + (f": {r['note']}" if r.get("note") else "")
        d["curto"] = "Cancelado"
    else:
        dif = (agora_db - r["scheduled_at"]).total_seconds()
        if dif > TOLERANCIA_MIN * 60:
            d["situacao"], d["aviso"] = "atrasada", f"Passou do horário ({_minutos_txt(dif)} de atraso)"
            d["curto"] = f"Atrasado {_compacto(dif)}"
        elif dif >= -TOLERANCIA_MIN * 60:
            d["situacao"], d["aviso"], d["curto"] = "agora", "Está na hora", "Fazer agora"
        else:
            d["situacao"], d["aviso"], d["curto"] = "futura", f"Daqui a {_minutos_txt(dif)}", "A fazer"
    return d


_SQL_DOSES = """
    select d.*, now() as agora_db from public.hospitalization_doses d
     where {where} order by d.scheduled_at"""


def doses_da_internacao(internacao_id, desde_horas=24, ate_horas=24):
    """Horários de uma internação, de ontem até amanhã (para a ficha)."""
    estender_prescricoes()
    rows = db._pg_fetchall(_SQL_DOSES.format(
        where="d.hospitalization_id = %s::uuid and d.scheduled_at between now() - make_interval(hours => %s) "
              "and now() + make_interval(hours => %s)"),
        (internacao_id, desde_horas, ate_horas))
    return [_map_dose(r) for r in rows]


def atrasadas(estender=True):
    """Doses que passaram do horário e ninguém marcou, de quem está internado."""
    _init()
    if estender:
        estender_prescricoes()
    rows = db._pg_fetchall(
        """select d.*, now() as agora_db, h.pet_name, h.box, p.description, p.dose as dose_txt
             from public.hospitalization_doses d
             join public.hospitalizations h on h.id = d.hospitalization_id and h.status = 'internado'
             join public.hospitalization_prescriptions p on p.id = d.prescription_id
            where d.status = 'pendente' and d.scheduled_at < now() - make_interval(mins => %s)
            order by d.scheduled_at""", (TOLERANCIA_MIN,))
    out = []
    for r in rows:
        m = _map_dose(r)
        m.update(pet=r["pet_name"], box=r.get("box") or "",
                 titulo=" · ".join(p for p in (r["description"], r.get("dose_txt")) if p))
        out.append(m)
    return out


def mapa(dia):
    """Grade do dia: uma linha por animal internado (e por prescrição), colunas 00–23."""
    _init()
    inicio = datetime(dia.year, dia.month, dia.day, tzinfo=BRT)
    fim = inicio + timedelta(days=1)
    estender_prescricoes(fim)
    internacoes = db._pg_fetchall(
        """select h.* from public.hospitalizations h
            where h.status = 'internado'
               or exists (select 1 from public.hospitalization_doses d
                           where d.hospitalization_id = h.id and d.scheduled_at >= %s and d.scheduled_at < %s)
            order by (h.status <> 'internado'), nullif(h.box, '') nulls last, h.admitted_at""",
        (inicio, fim))
    if not internacoes:
        return []
    ids = [str(h["id"]) for h in internacoes]
    presc = db._pg_fetchall(
        """select p.*, null::text as product_name from public.hospitalization_prescriptions p
            where p.hospitalization_id = any(%s::uuid[])
              and (p.active or exists (select 1 from public.hospitalization_doses d where d.prescription_id = p.id
                                         and d.scheduled_at >= %s and d.scheduled_at < %s))
            order by p.created_at""", (ids, inicio, fim))
    doses = db._pg_fetchall(_SQL_DOSES.format(
        where="d.hospitalization_id = any(%s::uuid[]) and d.scheduled_at >= %s and d.scheduled_at < %s"),
        (ids, inicio, fim))
    por_presc = {}
    for r in doses:
        por_presc.setdefault(str(r["prescription_id"]), []).append(_map_dose(r))
    linhas = {i: [] for i in ids}
    for p in presc:
        m = _map_prescricao(p)
        ds = por_presc.get(m["id"], [])
        if not ds and not m["ativa"]:
            continue
        m["horas"] = {}
        for d in ds:
            m["horas"].setdefault(d["hora"], []).append(d)
        m["doses_dia"] = ds
        linhas[m["internacao_id"]].append(m)
    out = []
    for h in internacoes:
        i = _map_internacao(h)
        i["prescricoes"] = linhas[i["id"]]
        todas = [d for p in i["prescricoes"] for d in p["doses_dia"]]
        i["n_atrasadas"] = sum(1 for d in todas if d["situacao"] == "atrasada")
        i["n_pendentes"] = sum(1 for d in todas if d["status"] == "pendente")
        i["n_feitas"] = sum(1 for d in todas if d["status"] == "feito")
        i["n_canceladas"] = sum(1 for d in todas if d["status"] == "cancelado")
        out.append(i)
    return out


def get_dose(dose_id):
    _init()
    if not db._uuid_or_none(dose_id):
        return None
    r = db._pg_fetchone(
        """select d.*, now() as agora_db, p.description, p.dose as dose_txt, p.route, p.kind,
                  p.product_id, p.product_qty, h.pet_name, h.box
             from public.hospitalization_doses d
             join public.hospitalization_prescriptions p on p.id = d.prescription_id
             join public.hospitalizations h on h.id = d.hospitalization_id
            where d.id = %s::uuid""", (dose_id,))
    if not r:
        return None
    m = _map_dose(r)
    m["_r"] = r
    return m


def marcar_dose(dose_id, quando="", confirmar=False, obs="", usuario=""):
    """Marca como feito, com o dia e a hora reais. Antes do horário pede confirmação;
    depois do horário fica registrado o atraso."""
    _init()
    from . import petshop_db as pdb
    d = get_dose(dose_id)
    if not d:
        raise ValueError("Horário não encontrado.")
    r = d.pop("_r")
    if r["status"] == "feito":
        raise ValueError(f"Este horário já foi marcado como feito às {d['feito_em']} por {d['por'] or 'outra pessoa'}.")
    if r["status"] == "cancelado":
        raise ValueError("Este horário foi cancelado.")
    quando_dt = _quando(quando)
    feito = quando_dt.astimezone(timezone.utc) if quando_dt else r["agora_db"]
    dif = (feito - r["scheduled_at"]).total_seconds()
    if dif < -TOLERANCIA_MIN * 60 and not confirmar:
        raise DoseAntecipada(f"Está antes do que foi mandado (previsto para {d['previsto_dia']} às {d['previsto']}). "
                             "Certeza que tem que fazer agora?")
    if dif > TOLERANCIA_MIN * 60:
        situacao = f"feito com {_minutos_txt(dif)} de atraso"
    elif dif < -TOLERANCIA_MIN * 60:
        situacao = f"feito {_minutos_txt(dif)} ANTES do horário (confirmado por quem fez)"
    else:
        situacao = "feito no horário"
    obs = (obs or "").strip()[:500] or None
    qtd = r.get("product_qty") if r.get("product_id") else None
    tipo = r["kind"] if r["kind"] in TIPOS_MANUAIS else "ocorrencia"
    texto = f"Mapa de execução: horário das {d['previsto']} ({d['previsto_dia']}) {situacao}." + (f" {obs}" if obs else "")
    if tipo != "medicacao":
        texto = f"{r['description']}" + (f" · {r['dose_txt']}" if r.get("dose_txt") else "") + f". {texto}"
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("select status from public.hospitalization_doses where id = %s::uuid for update", (dose_id,))
            if cur.fetchone()[0] != "pendente":
                raise ValueError("Outra pessoa acabou de mexer neste horário. Atualize a tela.")
            if qtd:
                pdb.movimentar(str(r["product_id"]), "uso", str(qtd),
                               obs=f"Internamento · {r['pet_name'].title()}"
                               + (f" (box {r['box']})" if r.get("box") else ""), usuario=usuario)
            cur.execute(
                """insert into public.hospitalization_events
                     (hospitalization_id, kind, happened_at, veterinarian, medication, dose, route, description,
                      product_id, product_qty, created_by)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id""",
                (r["hospitalization_id"], tipo, feito, usuario or None,
                 r["description"] if tipo == "medicacao" else None,
                 r.get("dose_txt") if tipo == "medicacao" else None,
                 r.get("route") if tipo == "medicacao" else None,
                 texto, r.get("product_id") if qtd else None, qtd, usuario or None))
            evento = cur.fetchone()[0]
            cur.execute(
                """update public.hospitalization_doses set status = 'feito', done_at = %s, done_by = %s, note = %s,
                          event_id = %s, updated_at = now() where id = %s::uuid""",
                (feito, usuario or None, obs, evento, dose_id))
        conn.commit()
    return str(r["hospitalization_id"])


def desfazer_dose(dose_id, motivo="", usuario=""):
    """Desfaz uma marcação feita por engano. A marcação some, mas o histórico mostra
    que foi desfeita (quem, quando e por quê). A baixa de estoque é devolvida."""
    _init()
    from . import petshop_db as pdb
    motivo = (motivo or "").strip()[:300]
    if not motivo:
        raise ValueError("Diga por que está desfazendo (ex.: marquei no animal errado).")
    d = get_dose(dose_id)
    if not d:
        raise ValueError("Horário não encontrado.")
    r = d.pop("_r")
    if r["status"] != "feito":
        raise ValueError("Este horário não está marcado como feito.")
    if r.get("event_id"):
        ev = db._pg_fetchone("select product_id, product_qty from public.hospitalization_events where id = %s",
                             (r["event_id"],))
        if ev and ev.get("product_id") and ev.get("product_qty"):
            pdb.movimentar(str(ev["product_id"]), "entrada", str(ev["product_qty"]),
                           obs="Devolução · marcação desfeita no mapa de execução")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.hospitalization_events where id = %s", (r["event_id"],))
            cur.execute("""update public.hospitalization_doses set status = 'pendente', done_at = null, done_by = null,
                             note = null, event_id = null, updated_at = now() where id = %s::uuid""", (dose_id,))
            cur.execute(
                """insert into public.hospitalization_events
                     (hospitalization_id, kind, veterinarian, description, created_by)
                   values (%s, 'cancelamento', %s, %s, %s)""",
                (r["hospitalization_id"], usuario or None,
                 f"Marcação desfeita: {r['description']}, horário das {d['previsto']} ({d['previsto_dia']}), "
                 f"que estava como feito às {d['feito_em']} ({d['feito_dia']}) por {d['por'] or '—'}. Motivo: {motivo}",
                 usuario or None))
        conn.commit()
    return str(r["hospitalization_id"])


def cancelar_dose(dose_id, motivo="", usuario=""):
    """Cancela um horário (não muda o horário: ele fica riscado no mapa)."""
    _init()
    motivo = (motivo or "").strip()[:300]
    if not motivo:
        raise ValueError("Informe o motivo do cancelamento.")
    d = get_dose(dose_id)
    if not d:
        raise ValueError("Horário não encontrado.")
    r = d.pop("_r")
    if r["status"] != "pendente":
        raise ValueError("Só dá para cancelar um horário que ainda não foi feito.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.hospitalization_doses set status = 'cancelado', done_by = %s, note = %s,
                             updated_at = now() where id = %s::uuid and status = 'pendente'""",
                        (usuario or None, motivo, dose_id))
            cur.execute(
                """insert into public.hospitalization_events
                     (hospitalization_id, kind, veterinarian, description, created_by)
                   values (%s, 'cancelamento', %s, %s, %s)""",
                (r["hospitalization_id"], usuario or None,
                 f"Horário cancelado: {r['description']}" + (f" · {r['dose_txt']}" if r.get("dose_txt") else "")
                 + f", das {d['previsto']} ({d['previsto_dia']}). Motivo: {motivo}", usuario or None))
        conn.commit()
    return str(r["hospitalization_id"])


def suspender_prescricao(presc_id, motivo="", usuario=""):
    """Encerra a prescrição: os horários que faltavam ficam cancelados."""
    _init()
    motivo = (motivo or "").strip()[:300]
    if not motivo:
        raise ValueError("Informe o motivo para suspender.")
    if not db._uuid_or_none(presc_id):
        raise ValueError("Prescrição não encontrada.")
    p = db._pg_fetchone("select * from public.hospitalization_prescriptions where id = %s::uuid", (presc_id,))
    if not p:
        raise ValueError("Prescrição não encontrada.")
    if not p["active"]:
        raise ValueError("Esta prescrição já foi suspensa.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.hospitalization_prescriptions set active = false, stopped_at = now(),
                             stopped_by = %s, stop_reason = %s where id = %s::uuid""",
                        (usuario or None, motivo, presc_id))
            cur.execute("""update public.hospitalization_doses set status = 'cancelado', done_by = %s, note = %s,
                             updated_at = now() where prescription_id = %s::uuid and status = 'pendente'""",
                        (usuario or None, "prescrição suspensa: " + motivo, presc_id))
            n = cur.rowcount
            titulo = " · ".join(x for x in (p["description"], p.get("dose"), p.get("route")) if x)
            cur.execute(
                """insert into public.hospitalization_events
                     (hospitalization_id, kind, veterinarian, description, created_by)
                   values (%s, 'cancelamento', %s, %s, %s)""",
                (p["hospitalization_id"], usuario or None,
                 f"Prescrição suspensa: {titulo} ({_frequencia(p.get('interval_hours'))})."
                 + (f" {n} horário{'s' if n != 1 else ''} pendente{'s' if n != 1 else ''} cancelado{'s' if n != 1 else ''}."
                    if n else "") + f" Motivo: {motivo}", usuario or None))
        conn.commit()
    return str(p["hospitalization_id"])
