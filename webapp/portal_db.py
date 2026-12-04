"""
webapp/portal_db.py — Dados do Portal do Tutor.

O tutor entra com o e-mail do cadastro + um código de 6 dígitos enviado para
esse e-mail. Ele só vê os animais dos clientes com aquele e-mail, e só as
seções que a Luana liberou:

  * Vacinas: sempre visíveis.
  * Receitas, consultas, exames, cirurgias, pesagens: seguem a configuração
    geral, com exceção opcional por cliente.
  * Anotações: nunca (são notas internas).
"""

import hashlib
import hmac
import os
import re
import secrets
from datetime import date, timedelta

import config
from . import db

SECOES_OPCIONAIS = [
    ("receitas",  "Receitas",  "bi-capsule"),
    ("consultas", "Consultas", "bi-clipboard2-pulse"),
    ("exames",    "Exames",    "bi-file-earmark-medical"),
    ("cirurgias", "Cirurgias", "bi-bandaid"),
    ("pesagens",  "Pesagens",  "bi-speedometer2"),
    ("anexos",    "Anexos",    "bi-paperclip"),
]
CHAVES_SECOES = [k for k, _, _ in SECOES_OPCIONAIS]

CODIGO_VALIDADE_MIN = 10
CODIGO_MAX_TENTATIVAS = 5
CODIGOS_POR_EMAIL_15MIN = 3
CODIGOS_POR_IP_HORA = 15
CONVITE_VALIDADE_DIAS = 7
CONVITE_MAX_TENTATIVAS_CPF = 5

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_PRONTO = False


class LimiteCodigos(Exception):
    """Pediu código demais em pouco tempo."""


def normalizar_email(email):
    return (email or "").strip().lower()


def email_valido(email):
    return bool(_EMAIL_RE.match(normalizar_email(email)))


def _init():
    global _PRONTO
    if _PRONTO:
        return
    if not db._pg_enabled():
        raise RuntimeError("O Portal do Tutor só funciona com o banco Supabase configurado.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.portal_settings (
                    key text primary key,
                    value jsonb not null default '{}'::jsonb,
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.portal_client_settings (
                    client_id uuid primary key references public.clients(id) on delete cascade,
                    blocked boolean not null default false,
                    sections jsonb not null default '{}'::jsonb,
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.portal_login_codes (
                    id uuid primary key default gen_random_uuid(),
                    email text not null,
                    code_hash text not null,
                    expires_at timestamptz not null,
                    attempts integer not null default 0,
                    used_at timestamptz,
                    ip text,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.portal_invites (
                    id uuid primary key default gen_random_uuid(),
                    client_id uuid not null references public.clients(id) on delete cascade,
                    token_hash text not null unique,
                    expires_at timestamptz not null,
                    cpf_attempts integer not null default 0,
                    used_at timestamptz,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.animal_photos (
                    animal_id uuid primary key references public.animals(id) on delete cascade,
                    mime_type text not null,
                    data bytea not null,
                    uploaded_by text,
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("alter table public.animal_photos enable row level security")
            cur.execute("create index if not exists idx_portal_invites_client "
                        "on public.portal_invites (client_id)")
            cur.execute("create index if not exists idx_portal_login_codes_email "
                        "on public.portal_login_codes (email, created_at desc)")
            cur.execute("create index if not exists idx_clients_email_lower "
                        "on public.clients (lower(trim(email)))")
            for t in ("portal_settings", "portal_client_settings", "portal_login_codes", "portal_invites"):
                cur.execute(f"alter table public.{t} enable row level security")
        conn.commit()
    _PRONTO = True


# ─── Configuração (geral + exceção por cliente) ──────────────────────────────

def _padrao_global():
    return {"ativo": True, "secoes": {k: False for k in CHAVES_SECOES}}


def get_config_global():
    _init()
    cfg = _padrao_global()
    row = db._pg_fetchone("select value from public.portal_settings where key = 'global'")
    if row and isinstance(row.get("value"), dict):
        val = row["value"]
        cfg["ativo"] = bool(val.get("ativo", True))
        for k in CHAVES_SECOES:
            cfg["secoes"][k] = bool((val.get("secoes") or {}).get(k, False))
    return cfg


def salvar_config_global(ativo, secoes_ligadas):
    _init()
    valor = {"ativo": bool(ativo), "secoes": {k: k in secoes_ligadas for k in CHAVES_SECOES}}
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.portal_settings (key, value, updated_at)
                   values ('global', %s, now())
                   on conflict (key) do update set value = excluded.value, updated_at = now()""",
                (db.Json(valor),),
            )
        conn.commit()


def _config_cliente_row(client_uuid):
    return db._pg_fetchone(
        "select blocked, sections from public.portal_client_settings where client_id = %s",
        (client_uuid,),
    )


def get_config_cliente(id_cliente):
    """Para a ficha do cliente: exceções salvas + o que vale no fim."""
    _init()
    client = db._resolve_client_pg(id_cliente)
    if not client:
        return None
    glob = get_config_global()
    row = _config_cliente_row(client["id"]) or {}
    excecoes = {k: v for k, v in (row.get("sections") or {}).items() if k in CHAVES_SECOES}
    return {
        "email": normalizar_email(client.get("email")),
        "bloqueado": bool(row.get("blocked")),
        "excecoes": excecoes,                       # {secao: True/False}; ausente = padrão
        "global": glob,
        "visiveis": _secoes_visiveis(glob, row),
    }


def salvar_config_cliente(id_cliente, bloqueado, escolhas):
    """`escolhas`: {secao: 'padrao'|'mostrar'|'ocultar'}."""
    _init()
    client = db._resolve_client_pg(id_cliente)
    if not client:
        raise ValueError("Cliente não encontrado.")
    secoes = {}
    for k in CHAVES_SECOES:
        v = escolhas.get(k)
        if v == "mostrar":
            secoes[k] = True
        elif v == "ocultar":
            secoes[k] = False
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if not bloqueado and not secoes:
                # Sem exceção nenhuma: volta a seguir só o padrão geral.
                cur.execute("delete from public.portal_client_settings where client_id = %s",
                            (client["id"],))
            else:
                cur.execute(
                    """insert into public.portal_client_settings (client_id, blocked, sections, updated_at)
                       values (%s, %s, %s, now())
                       on conflict (client_id) do update
                          set blocked = excluded.blocked, sections = excluded.sections, updated_at = now()""",
                    (client["id"], bool(bloqueado), db.Json(secoes)),
                )
        conn.commit()


def _secoes_visiveis(glob, row):
    row = row or {}
    exc = row.get("sections") or {}
    return {k for k in CHAVES_SECOES if exc.get(k, glob["secoes"][k])}


def listar_excecoes():
    _init()
    return db._pg_fetchall(
        """
        select c.id, c.name, c.email, s.blocked, s.sections
          from public.portal_client_settings s
          join public.clients c on c.id = s.client_id
         order by lower(c.name)
        """
    )


def resumo_emails():
    _init()
    return db._pg_fetchone(
        "select count(*) as total, count(nullif(trim(email), '')) as com_email from public.clients"
    )


# ─── Acesso do tutor ─────────────────────────────────────────────────────────

def clientes_do_email(email):
    """Clientes com esse e-mail que podem entrar no portal (não bloqueados).
    Vazio se o portal estiver desligado."""
    _init()
    email = normalizar_email(email)
    if not email or not get_config_global()["ativo"]:
        return []
    return db._pg_fetchall(
        """
        select c.id, c.name
          from public.clients c
     left join public.portal_client_settings s on s.client_id = c.id
         where lower(trim(c.email)) = %s
           and coalesce(s.blocked, false) = false
         order by c.created_at
        """,
        (email,),
    )


def _hash_codigo(email, codigo):
    chave = (config.SECRET_KEY or "").encode()
    return hmac.new(chave, f"{email}:{codigo}".encode(), hashlib.sha256).hexdigest()


def criar_codigo(email, ip=""):
    """Gera e grava um código novo para o e-mail. Retorna o código (texto)."""
    _init()
    email = normalizar_email(email)
    recentes = db._pg_fetchone(
        """select
             count(*) filter (where email = %s and created_at > now() - interval '15 minutes') as por_email,
             count(*) filter (where ip = %s and created_at > now() - interval '1 hour') as por_ip
           from public.portal_login_codes
          where created_at > now() - interval '1 hour'""",
        (email, ip or ""),
    )
    if recentes["por_email"] >= CODIGOS_POR_EMAIL_15MIN or recentes["por_ip"] >= CODIGOS_POR_IP_HORA:
        raise LimiteCodigos()

    codigo = f"{secrets.randbelow(10**6):06d}"
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            # Só o código mais novo vale.
            cur.execute("update public.portal_login_codes set used_at = now() "
                        "where email = %s and used_at is null", (email,))
            cur.execute(
                """insert into public.portal_login_codes (email, code_hash, expires_at, ip)
                   values (%s, %s, now() + %s * interval '1 minute', %s)""",
                (email, _hash_codigo(email, codigo), CODIGO_VALIDADE_MIN, ip or ""),
            )
            # Faxina: códigos com mais de 1 dia não servem pra nada.
            cur.execute("delete from public.portal_login_codes where created_at < now() - interval '1 day'")
        conn.commit()
    return codigo


def verificar_codigo(email, codigo):
    """True se o código bate. Cada erro gasta uma tentativa; o código
    morre ao acertar, ao expirar ou após CODIGO_MAX_TENTATIVAS erros."""
    _init()
    email = normalizar_email(email)
    codigo = re.sub(r"\D", "", codigo or "")
    with db._pg_conn() as conn:
        with conn.cursor(cursor_factory=db.RealDictCursor) as cur:
            cur.execute(
                """select id, code_hash, attempts from public.portal_login_codes
                    where email = %s and used_at is null and expires_at > now()
                    order by created_at desc limit 1 for update""",
                (email,),
            )
            row = cur.fetchone()
            if not row:
                conn.commit()
                return False
            ok = len(codigo) == 6 and hmac.compare_digest(row["code_hash"], _hash_codigo(email, codigo))
            if ok:
                cur.execute("update public.portal_login_codes set used_at = now() where id = %s", (row["id"],))
            else:
                tentativas = row["attempts"] + 1
                cur.execute(
                    """update public.portal_login_codes
                          set attempts = %s,
                              used_at = case when %s >= %s then now() else used_at end
                        where id = %s""",
                    (tentativas, tentativas, CODIGO_MAX_TENTATIVAS, row["id"]),
                )
        conn.commit()
    return ok


# ─── Convite (primeiro acesso pelo link do WhatsApp) ─────────────────────────
#
# A Luana gera um link pessoal na ficha do cliente e manda pelo WhatsApp. O
# link vale uma vez só: o tutor confirma os 4 primeiros dígitos do CPF (se o
# cadastro tiver CPF), atualiza o cadastro informando um e-mail e já entra.
# Dali em diante, entra pelo e-mail com código.

def _hash_token(token):
    return hashlib.sha256((token or "").encode()).hexdigest()


def so_digitos(texto):
    return re.sub(r"\D", "", str(texto or ""))


def criar_convite(id_cliente):
    """Gera um link novo (invalida os anteriores não usados). Retorna (token, cliente)."""
    _init()
    client = db._resolve_client_pg(id_cliente)
    if not client:
        raise ValueError("Cliente não encontrado.")
    token = secrets.token_urlsafe(24)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.portal_invites set used_at = now() "
                        "where client_id = %s and used_at is null", (client["id"],))
            cur.execute(
                """insert into public.portal_invites (client_id, token_hash, expires_at)
                   values (%s, %s, now() + %s * interval '1 day')""",
                (client["id"], _hash_token(token), CONVITE_VALIDADE_DIAS),
            )
        conn.commit()
    return token, client


def convite_valido(token):
    """O convite + dados do cliente, se ainda puder ser usado; senão None."""
    _init()
    if not token or not get_config_global()["ativo"]:
        return None
    return db._pg_fetchone(
        """
        select i.id as invite_id, c.id as client_id, c.name, c.cpf, c.mobile, c.phone, c.email,
               c.address, c.number, c.neighborhood, c.city, c.state, c.zip_code
          from public.portal_invites i
          join public.clients c on c.id = i.client_id
     left join public.portal_client_settings s on s.client_id = c.id
         where i.token_hash = %s and i.used_at is null and i.expires_at > now()
           and coalesce(s.blocked, false) = false
        """,
        (_hash_token(token),),
    )


def precisa_cpf(convite):
    return len(so_digitos(convite.get("cpf"))) == 11


def conferir_cpf(convite, digitos):
    """Confere os 4 primeiros dígitos do CPF. Cada erro gasta uma tentativa;
    esgotadas, o link morre e a Luana precisa gerar outro."""
    ok = so_digitos(digitos)[:4] == so_digitos(convite["cpf"])[:4] and len(so_digitos(digitos)) >= 4
    if not ok:
        with db._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """update public.portal_invites
                          set cpf_attempts = cpf_attempts + 1,
                              used_at = case when cpf_attempts + 1 >= %s then now() else used_at end
                        where id = %s""",
                    (CONVITE_MAX_TENTATIVAS_CPF, convite["invite_id"]),
                )
            conn.commit()
    return ok


def ativar_convite(convite, dados):
    """Grava o cadastro atualizado pelo tutor e queima o link. Retorna o e-mail."""
    email = normalizar_email(dados["email"])
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "update public.portal_invites set used_at = now() where id = %s and used_at is null",
                (convite["invite_id"],),
            )
            if cur.rowcount != 1:
                raise ValueError("Esse link já foi usado.")
            cur.execute(
                """update public.clients
                      set name = %s, mobile = %s, email = %s, address = %s, number = %s,
                          neighborhood = %s, city = %s, zip_code = %s
                    where id = %s""",
                (dados["nome"], dados["celular"], email, dados["rua"] or None,
                 dados["numero"] or None, dados["bairro"] or None, dados["cidade"] or None,
                 dados["cep"] or None, convite["client_id"]),
            )
        conn.commit()
    return email


# ─── O que o tutor vê ────────────────────────────────────────────────────────

def animais_do_tutor(clientes):
    if not clientes:
        return []
    rows = db._pg_fetchall(
        "select * from public.animals where client_id = any(%s::uuid[]) order by lower(name)",
        ([str(c["id"]) for c in clientes],),
    )
    return [db._map_animal_row(r) for r in rows]


def animal_do_tutor(id_animal, clientes):
    """O animal, se ele pertencer a um dos clientes do tutor; senão None."""
    if not db._uuid_or_none(id_animal):
        return None
    row = db._pg_fetchone("select * from public.animals where id = %s::uuid", (id_animal,))
    if not row or str(row["client_id"]) not in {str(c["id"]) for c in clientes}:
        return None
    return row


def secoes_visiveis_cliente(client_uuid):
    return _secoes_visiveis(get_config_global(), _config_cliente_row(client_uuid))


def vacinas_animal(animal_row):
    """(aplicadas, proximas). `proximas`: a dose seguinte de cada vacina,
    a partir da última aplicação (return_at, ou aplicação + 1 ano)."""
    rows = db._pg_fetchall(
        """select vaccine_name, dose, applied_at, veterinarian,
                  coalesce(return_at, (applied_at + interval '1 year')::date) as due_date,
                  coalesce(return_attended, false) as return_attended
             from public.vaccinations
            where animal_id = %s
            order by applied_at desc""",
        (animal_row["id"],),
    )
    hoje = date.today()
    aplicadas = [{
        "vacina": r["vaccine_name"] or "Vacina",
        "dose": r.get("dose") or "",
        "data": r["applied_at"].strftime("%d/%m/%Y") if r.get("applied_at") else "",
        "veterinario": r.get("veterinarian") or "",
    } for r in rows]

    proximas, vistas = [], set()
    for r in rows:  # já vem da mais recente para a mais antiga
        chave = (r["vaccine_name"] or "").strip().lower()
        if chave in vistas:
            continue
        vistas.add(chave)
        due = r.get("due_date")
        # Atrasos muito antigos geralmente são vacinas que deixaram de ser
        # feitas — não faz sentido assustar o tutor com isso.
        if not due or r["return_attended"] or due < hoje - timedelta(days=180):
            continue
        dias = (due - hoje).days
        proximas.append({
            "vacina": r["vaccine_name"] or "Vacina",
            "data": due.strftime("%d/%m/%Y"),
            "status": "atrasada" if dias < 0 else ("logo" if dias <= 30 else "ok"),
            "_ord": due,
        })
    proximas.sort(key=lambda p: p["_ord"])
    return aplicadas, proximas


_PASTA_PDFS = os.path.realpath(os.path.join(config.OUTPUT_DIR, "exames_pdf"))


def _pdf_local_exame(file_path):
    """Caminho do arquivo local se ele existir dentro da pasta de exames (nada fora dela)."""
    if not file_path or file_path == "requer_navegador" or file_path.startswith("http"):
        return None
    caminho = os.path.realpath(file_path.replace("\\", os.sep))
    if not caminho.startswith(_PASTA_PDFS + os.sep) or not os.path.isfile(caminho):
        return None
    return caminho


def _url_publica_exame(source_url):
    url = source_url or ""
    return url if url.startswith("https://cdn.nuvemvet.com/") else None


def exames_animal(animal_row):
    rows = db._pg_fetchall(
        """select id, exam_date, exam_type, notes, file_path, source_url
             from public.exams where animal_id = %s
            order by exam_date desc nulls last""",
        (animal_row["id"],),
    )
    return [{
        "id": str(r["id"]),
        "data": r["exam_date"].strftime("%d/%m/%Y") if r.get("exam_date") else "",
        "descricao": r.get("exam_type") or "Exame",
        "observacao": r.get("notes") or "",
        "tem_pdf": bool(_pdf_local_exame(r.get("file_path")) or _pdf_local_exame(r.get("source_url"))
                        or _url_publica_exame(r.get("source_url"))),
    } for r in rows]


def arquivo_exame(id_exame, clientes):
    """('local', caminho) | ('url', link) | None — só se o exame for do tutor."""
    if not db._uuid_or_none(id_exame):
        return None, None
    row = db._pg_fetchone(
        "select client_id, file_path, source_url from public.exams where id = %s::uuid", (id_exame,))
    if not row or str(row["client_id"]) not in {str(c["id"]) for c in clientes}:
        return None, None
    if "exames" not in secoes_visiveis_cliente(row["client_id"]):
        return None, None
    local = _pdf_local_exame(row.get("file_path")) or _pdf_local_exame(row.get("source_url"))
    if local:
        return "local", local
    url = _url_publica_exame(row.get("source_url"))
    if url:
        return "url", url
    return None, None


def receita_do_tutor(receita_id, clientes):
    """True se a receita é de um cliente do tutor e receitas estão liberadas."""
    if not db._uuid_or_none(receita_id):
        return False
    row = db._pg_fetchone("select client_id from public.prescriptions where id = %s::uuid", (receita_id,))
    if not row or str(row["client_id"]) not in {str(c["id"]) for c in clientes}:
        return False
    return "receitas" in secoes_visiveis_cliente(row["client_id"])


# ─── Foto do pet ─────────────────────────────────────────────────────────────

FOTO_PET_MAX = 6 * 1024 * 1024


def versoes_fotos(animal_ids):
    """{animal_id: versão} dos pets que têm foto (para montar URLs com cache)."""
    ids = [str(i) for i in animal_ids if db._uuid_or_none(i)]
    if not ids:
        return {}
    _init()
    rows = db._pg_fetchall(
        """select animal_id, extract(epoch from updated_at)::bigint as v
             from public.animal_photos where animal_id = any(%s::uuid[])""",
        (ids,),
    )
    return {str(r["animal_id"]): int(r["v"]) for r in rows}


def salvar_foto_pet(animal_id, arquivo, enviado_por):
    from .aparencia import _tipo_imagem
    dados = arquivo.read(FOTO_PET_MAX + 1)
    if not dados:
        raise ValueError("Escolha uma foto.")
    if len(dados) > FOTO_PET_MAX:
        raise ValueError("A foto é muito grande (máximo 6 MB).")
    mime = _tipo_imagem(dados)
    if not mime:
        raise ValueError("Envie uma foto JPG, PNG ou WEBP.")
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.animal_photos (animal_id, mime_type, data, uploaded_by, updated_at)
                   values (%s, %s, %s, %s, now())
                   on conflict (animal_id) do update
                      set mime_type = excluded.mime_type, data = excluded.data,
                          uploaded_by = excluded.uploaded_by, updated_at = now()""",
                (animal_id, mime, db.psycopg2.Binary(dados), enviado_por),
            )
        conn.commit()


def get_foto_pet(animal_id):
    if not db._uuid_or_none(animal_id):
        return None
    _init()
    row = db._pg_fetchone("select mime_type, data from public.animal_photos where animal_id = %s::uuid", (animal_id,))
    return (row["mime_type"], bytes(row["data"])) if row else None


# ─── Resumo do pet (cartão "Meus animais") ──────────────────────────────────

def ultima_visita(animal_row):
    """Data mais recente em que o pet foi atendido (consulta, vacina, exame,
    pesagem ou visita realizada)."""
    row = db._pg_fetchone(
        """
        select max(d) as d from (
            select max(consultation_date)::date as d from public.consultations where animal_id = %(a)s
            union all select max(applied_at) from public.vaccinations where animal_id = %(a)s
            union all select max(exam_date) from public.exams where animal_id = %(a)s
            union all select max(weighed_at)::date from public.weights where animal_id = %(a)s
            union all select max(appointment_date) from public.appointments
                       where animal_id = %(a)s and status in ('attended', 'done')
        ) x where d <= current_date
        """,
        {"a": animal_row["id"]},
    )
    return (row or {}).get("d")      # date ou None


def resumo_pet(animal_row):
    _, proximas = vacinas_animal(animal_row)
    d = ultima_visita(animal_row)
    return {"proxima_vacina": proximas[0] if proximas else None,
            "ultima_visita": d.strftime("%d/%m/%Y") if d else ""}


def agenda_pet(animal_row):
    """Próximas visitas/agendamentos do pet."""
    rows = db._pg_fetchall(
        """select appointment_date, start_time, agenda_type
             from public.appointments
            where animal_id = %s and appointment_date >= current_date
              and coalesce(status, '') not in ('cancelled', 'attended', 'done')
            order by appointment_date, start_time nulls last
            limit 5""",
        (animal_row["id"],),
    )
    return [{"data": r["appointment_date"].strftime("%d/%m/%Y"),
             "hora": r["start_time"].strftime("%H:%M") if r.get("start_time") else "",
             "tipo": r.get("agenda_type") or "Atendimento"} for r in rows]


def atividade_recente(vacinas, dados, limite=20):
    """Linha do tempo com o que aconteceu com o pet (só do que o tutor pode ver)."""
    itens = [{"data": v["data"], "titulo": v["vacina"], "sub": "Vacina", "icone": "bi-shield-check"}
             for v in vacinas]
    for c in dados.get("consultas", []):
        itens.append({"data": c.get("data"), "titulo": c.get("queixa") or "Consulta",
                      "sub": "Consulta", "icone": "bi-clipboard2-pulse"})
    for a in dados.get("anexos", []):
        itens.append({"data": a["data"], "titulo": a["legenda"] or a["nome"], "sub": "Anexo",
                      "icone": "bi-paperclip", "pdf": ("anexo", a["id"])})
    for e in dados.get("exames", []):
        itens.append({"data": e["data"], "titulo": e["descricao"], "sub": "Exame",
                      "icone": "bi-file-earmark-medical",
                      "pdf": ("exame", e["id"]) if e.get("tem_pdf") else None})
    for c in dados.get("cirurgias", []):
        itens.append({"data": c.get("data"), "titulo": c.get("descricao") or "Cirurgia",
                      "sub": "Cirurgia", "icone": "bi-bandaid"})
    for p in dados.get("pesagens", []):
        peso = str(p.get("descricao") or "")
        itens.append({"data": p.get("data"), "titulo": peso + ("" if "kg" in peso.lower() else " kg"),
                      "sub": "Pesagem", "icone": "bi-speedometer2"})
    for r in dados.get("receitas", []):
        meds = (r.get("oral_itens") or []) + (r.get("topico_itens") or [])
        itens.append({"data": r.get("data"), "titulo": "Receita", "sub": " · ".join(m.split(" — ")[0] for m in meds[:3]) or "Receita",
                      "icone": "bi-capsule", "pdf": ("receita", r["id"])})
    for i in itens:
        i["_ord"] = db._data_para_ordenar(i["data"])
        i["data"] = i["_ord"].strftime("%d/%m/%Y") if i["_ord"] != date.min else (i["data"] or "")
    itens.sort(key=lambda i: i["_ord"], reverse=True)
    return itens[:limite]


# ─── Anexos do pet (fotos/PDFs que a clínica anexa; o tutor vê no portal) ───

ANEXO_MAX = 10 * 1024 * 1024
_ANEXOS_PRONTO = False


def _init_anexos():
    global _ANEXOS_PRONTO
    if _ANEXOS_PRONTO:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.animal_attachments (
                    id uuid primary key default gen_random_uuid(),
                    client_id uuid not null references public.clients(id) on delete cascade,
                    animal_id uuid not null references public.animals(id) on delete cascade,
                    file_name text not null,
                    mime_type text not null,
                    data bytea not null,
                    caption text,
                    visible_to_tutor boolean not null default true,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("create index if not exists idx_animal_attachments_animal on public.animal_attachments (animal_id)")
            cur.execute("alter table public.animal_attachments enable row level security")
        conn.commit()
    _ANEXOS_PRONTO = True


def _tipo_anexo(dados, nome):
    if dados.startswith(b"%PDF"):
        return "application/pdf"
    from .aparencia import _tipo_imagem
    return _tipo_imagem(dados)


def salvar_anexo(id_cliente, id_animal, arquivo, legenda):
    _init_anexos()
    client = db._resolve_client_pg(id_cliente)
    animal = db._resolve_animal_pg(id_animal)
    if not client or not animal:
        raise ValueError("Pet não encontrado.")
    if not arquivo or not arquivo.filename:
        raise ValueError("Escolha um arquivo.")
    dados = arquivo.read(ANEXO_MAX + 1)
    if len(dados) > ANEXO_MAX:
        raise ValueError("Arquivo muito grande (máximo 10 MB).")
    mime = _tipo_anexo(dados, arquivo.filename)
    if not mime:
        raise ValueError("Envie um PDF ou uma foto (JPG, PNG, WEBP).")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.animal_attachments (client_id, animal_id, file_name, mime_type, data, caption)
                   values (%s, %s, %s, %s, %s, %s)""",
                (client["id"], animal["id"], arquivo.filename[:200], mime, db.psycopg2.Binary(dados),
                 (legenda or "").strip()[:200] or None),
            )
        conn.commit()


def listar_anexos(animal_id, so_visiveis=False):
    _init_anexos()
    rows = db._pg_fetchall(
        """select id, file_name, mime_type, caption, visible_to_tutor, created_at, length(data) as tamanho
             from public.animal_attachments
            where animal_id = %s """ + ("and visible_to_tutor " if so_visiveis else "") +
        "order by created_at desc",
        (animal_id,),
    )
    return [{
        "id": str(r["id"]), "nome": r["file_name"], "legenda": r.get("caption") or "",
        "pdf": r["mime_type"] == "application/pdf", "visivel": r["visible_to_tutor"],
        "data": r["created_at"].strftime("%d/%m/%Y"),
        "tamanho": f"{r['tamanho'] / 1024 / 1024:.1f} MB" if r["tamanho"] > 1024 * 1024 else f"{max(1, r['tamanho'] // 1024)} KB",
    } for r in rows]


def get_anexo(anexo_id):
    if not db._uuid_or_none(anexo_id):
        return None
    _init_anexos()
    return db._pg_fetchone(
        "select client_id, animal_id, file_name, mime_type, data, visible_to_tutor from public.animal_attachments where id = %s::uuid",
        (anexo_id,),
    )


def alternar_anexo(anexo_id):
    _init_anexos()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.animal_attachments set visible_to_tutor = not visible_to_tutor where id = %s::uuid", (anexo_id,))
        conn.commit()


def apagar_anexo(anexo_id):
    _init_anexos()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.animal_attachments where id = %s::uuid", (anexo_id,))
        conn.commit()


# ─── Entrar com CPF (primeiro acesso de quem não tem e-mail no cadastro) ─────
#
# O tutor digita o CPF + os 4 últimos números do WhatsApp/celular que a clínica
# tem no cadastro. Batendo, ele informa um e-mail, recebe um código e só depois
# de confirmar o código o e-mail é gravado no(s) cadastro(s) daquele CPF.
# Cada erro fica em public.portal_cpf_attempts (só hash do CPF, nunca o CPF).

CPF_ERROS_SESSAO = 5        # por sessão do navegador, na última hora
CPF_ERROS_IP_HORA = 10      # por IP, na última hora
CPF_ERROS_CPF_HORA = 10     # por CPF, na última hora (contra quem troca de IP)

_CPF_PRONTO = False


def _init_cpf():
    global _CPF_PRONTO
    if _CPF_PRONTO:
        return
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.portal_cpf_attempts (
                    id uuid primary key default gen_random_uuid(),
                    ip text,
                    session_key text,
                    cpf_hash text,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("create index if not exists idx_portal_cpf_attempts_created "
                        "on public.portal_cpf_attempts (created_at desc)")
            cur.execute("alter table public.portal_cpf_attempts enable row level security")
        conn.commit()
    _CPF_PRONTO = True


def cpf_valido(cpf):
    """CPF com 11 dígitos e dígitos verificadores corretos."""
    d = so_digitos(cpf)
    if len(d) != 11 or d == d[0] * 11:
        return False
    for n in (9, 10):
        soma = sum(int(d[i]) * (n + 1 - i) for i in range(n))
        dv = (soma * 10) % 11 % 10
        if dv != int(d[n]):
            return False
    return True


def _hash_cpf(cpf):
    chave = (config.SECRET_KEY or "").encode()
    return hmac.new(chave, f"cpf:{so_digitos(cpf)}".encode(), hashlib.sha256).hexdigest()


def cpf_bloqueado(ip, sessao, cpf=None):
    """True se essa sessão, esse IP ou esse CPF já erraram demais na última hora."""
    _init_cpf()
    r = db._pg_fetchone(
        """select
             count(*) filter (where session_key = %s) as por_sessao,
             count(*) filter (where ip = %s) as por_ip,
             count(*) filter (where cpf_hash = %s) as por_cpf
           from public.portal_cpf_attempts
          where created_at > now() - interval '1 hour'""",
        (sessao or "-", ip or "-", _hash_cpf(cpf) if cpf else "-"),
    )
    return (r["por_sessao"] >= CPF_ERROS_SESSAO or r["por_ip"] >= CPF_ERROS_IP_HORA
            or r["por_cpf"] >= CPF_ERROS_CPF_HORA)


def registrar_erro_cpf(ip, sessao, cpf):
    _init_cpf()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "insert into public.portal_cpf_attempts (ip, session_key, cpf_hash) values (%s, %s, %s)",
                (ip or "", sessao or "", _hash_cpf(cpf)),
            )
            # Faxina: tentativas com mais de 1 dia não contam mais.
            cur.execute("delete from public.portal_cpf_attempts where created_at < now() - interval '1 day'")
        conn.commit()


_SQL_CLIENTES_CPF = """
    select c.id, c.name, c.email, c.mobile, c.phone
      from public.clients c
 left join public.portal_client_settings s on s.client_id = c.id
     where coalesce(s.blocked, false) = false
"""


def clientes_do_cpf(cpf, final_celular):
    """Todos os cadastros (não bloqueados) com esse CPF, se os 4 últimos dígitos
    do WhatsApp/celular baterem com algum deles. Senão, lista vazia."""
    _init_cpf()
    cpf, final = so_digitos(cpf), so_digitos(final_celular)
    if not cpf_valido(cpf) or len(final) != 4 or not get_config_global()["ativo"]:
        return []
    rows = db._pg_fetchall(
        _SQL_CLIENTES_CPF + r" and regexp_replace(coalesce(c.cpf, ''), '\D', '', 'g') = %s order by c.created_at",
        (cpf,),
    )
    for r in rows:
        for fone in (r.get("mobile"), r.get("phone")):
            d = so_digitos(fone)
            if len(d) >= 8 and hmac.compare_digest(d[-4:], final):
                return rows
    return []


def clientes_por_ids(ids):
    """Recarrega os cadastros do fluxo do CPF (corta se foram bloqueados no meio)."""
    _init()
    ids = [i for i in (ids or []) if db._uuid_or_none(i)]
    if not ids or not get_config_global()["ativo"]:
        return []
    return db._pg_fetchall(_SQL_CLIENTES_CPF + " and c.id = any(%s::uuid[]) order by c.created_at", (ids,))


def emails_dos_clientes(clientes):
    """E-mails válidos já cadastrados, sem repetir, na ordem dos cadastros."""
    vistos = []
    for c in clientes:
        e = normalizar_email(c.get("email"))
        if email_valido(e) and e not in vistos:
            vistos.append(e)
    return vistos


def mascarar_email(email):
    """leonardo4@gmail.com -> l*******4@gmail.com"""
    email = normalizar_email(email)
    if "@" not in email:
        return ""
    local, dominio = email.split("@", 1)
    if len(local) <= 2:
        local = local[:1] + "*"
    else:
        local = local[0] + "*" * (len(local) - 2) + local[-1]
    return f"{local}@{dominio}"


def gravar_email_cpf(ids, email):
    """Grava o e-mail (já confirmado pelo código) nos cadastros do CPF que estão
    sem e-mail. Nunca troca um e-mail que já existe. Retorna os cadastros alterados."""
    email = normalizar_email(email)
    ids = [i for i in (ids or []) if db._uuid_or_none(i)]
    if not ids or not email_valido(email):
        return []
    with db._pg_conn() as conn:
        with conn.cursor(cursor_factory=db.RealDictCursor) as cur:
            cur.execute(
                """update public.clients set email = %s, updated_at = now()
                    where id = any(%s::uuid[]) and coalesce(trim(email), '') = ''
                returning id, name""",
                (email, ids),
            )
            alterados = cur.fetchall()
        conn.commit()
    return alterados
