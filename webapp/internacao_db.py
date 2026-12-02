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
    for i in lista:
        i["soros"] = [s for s in soros.get(i["id"], []) if s["status"] != "finalizado"]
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
        "manual": r["kind"] in APAGAVEIS,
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
        "emitido": agora().strftime("%d/%m/%Y às %H:%M"),
    }


def eventos(internacao_id):
    _init()
    rows = db._pg_fetchall(
        """select e.*, p.unit as product_unit from public.hospitalization_events e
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
