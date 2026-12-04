"""
webapp/equipe_db.py — Equipe da clínica (profissionais), com ou sem login no sistema.

Tabela public.team_members: nome, funções (pode ter mais de uma), CRMV + UF, especialidade,
celular, e-mail, ativo e observação. Usada pelo componente _profissional.html para escolher
cirurgião, anestesista, veterinário etc. nos formulários e já preencher o CRMV.
"""

import re

from . import db

FUNCOES = [
    ("veterinario", "Veterinário(a)", "bi-heart-pulse"),
    ("cirurgiao", "Cirurgião(ã)", "bi-scissors"),
    ("anestesista", "Anestesista", "bi-lungs"),
    ("auxiliar", "Auxiliar / Volante", "bi-bandaid"),
    ("recepcao", "Recepção", "bi-person-badge"),
    ("tosador", "Tosador(a)", "bi-droplet-half"),
    ("outro", "Outro", "bi-person"),
]
NOME_FUNCAO = {c: n for c, n, _ in FUNCOES}
ICONE_FUNCAO = {c: i for c, _, i in FUNCOES}
# Funções que têm CRMV
FUNCOES_CRMV = {"veterinario", "cirurgiao", "anestesista"}

UFS = ["AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO", "MA", "MG", "MS", "MT", "PA", "PB", "PE",
       "PI", "PR", "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO"]

_PRONTO = False


def _init():
    global _PRONTO
    if _PRONTO:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.team_members (
                    id uuid primary key default gen_random_uuid(),
                    name text not null,
                    roles text[] not null default '{}',
                    crmv text,
                    crmv_uf text,
                    specialty text,
                    phone text,
                    email text,
                    notes text,
                    active boolean not null default true,
                    created_at timestamptz not null default now(),
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("create index if not exists team_members_name_idx on public.team_members (lower(name))")
            cur.execute("alter table public.team_members enable row level security")
        conn.commit()
    _PRONTO = True


def crmv_txt(crmv, uf):
    crmv = (crmv or "").strip()
    if not crmv:
        return ""
    return f"CRMV-{uf} {crmv}" if uf else f"CRMV {crmv}"


def _formatar(r):
    r["id"] = str(r["id"])
    r["funcoes"] = [f for f in (r.get("roles") or []) if f in NOME_FUNCAO]
    r["funcoes_nomes"] = [NOME_FUNCAO[f] for f in r["funcoes"]]
    r["crmv_txt"] = crmv_txt(r.get("crmv"), r.get("crmv_uf"))
    return r


def listar(q="", funcao="", inativos=False):
    _init()
    sql = """select t.*, (select u.username from public.users u where u.team_member_id = t.id limit 1) as login
               from public.team_members t where true"""
    params = []
    if not inativos:
        sql += " and t.active"
    if funcao:
        sql += " and %s = any(t.roles)"
        params.append(funcao)
    if q:
        sql += " and (t.name ilike %s or coalesce(t.crmv, '') ilike %s or coalesce(t.specialty, '') ilike %s)"
        params += [f"%{q}%"] * 3
    sql += " order by t.active desc, lower(t.name)"
    from . import usuarios_db
    usuarios_db._init()          # garante a coluna users.team_member_id
    return [_formatar(r) for r in db._pg_fetchall(sql, tuple(params))]


def get(pid):
    _init()
    r = db._pg_fetchone("select * from public.team_members where id::text = %s", (str(pid),))
    return _formatar(r) if r else None


def para_escolha(funcoes=None):
    """Lista enxuta para o componente de escolha (só ativos). funcoes: str ou lista; vazio = todos.

    Quem tem uma das funções pedidas vem primeiro; os demais com CRMV vêm depois (um
    veterinário pode cobrir a anestesia, por exemplo)."""
    _init()
    if isinstance(funcoes, str):
        funcoes = [funcoes] if funcoes else []
    funcoes = [f for f in (funcoes or []) if f in NOME_FUNCAO]
    linhas = db._pg_fetchall("select id, name, roles, crmv, crmv_uf, specialty from public.team_members "
                             "where active order by lower(name)")
    principais, outros = [], []
    for r in linhas:
        r = _formatar(r)
        item = {"id": r["id"], "nome": r["name"], "crmv": r["crmv_txt"], "funcoes": r["funcoes"],
                "rotulo": ", ".join(r["funcoes_nomes"]) + (f" · {r['specialty']}" if r.get("specialty") else "")}
        if not funcoes or set(funcoes) & set(r["funcoes"]):
            principais.append(item)
        elif r["crmv_txt"]:
            outros.append(item)
    return principais + outros


def _dados(form):
    nome = (form.get("nome") or "").strip()[:120]
    if not nome:
        raise ValueError("Informe o nome.")
    funcoes = [f for f in (form.getlist("funcoes") if hasattr(form, "getlist") else form.get("funcoes") or [])
               if f in NOME_FUNCAO]
    if not funcoes:
        raise ValueError("Marque pelo menos uma função.")
    crmv = re.sub(r"[^0-9A-Za-z./-]", "", (form.get("crmv") or ""))[:20]
    uf = (form.get("crmv_uf") or "").strip().upper()
    if uf and uf not in UFS:
        raise ValueError("UF do CRMV inválida.")
    if crmv and not uf:
        raise ValueError("Escolha a UF do CRMV.")
    email = (form.get("email") or "").strip().lower()[:160]
    if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        raise ValueError("E-mail inválido.")
    fone = re.sub(r"\D", "", form.get("celular") or "")[:13]
    if fone and len(fone) not in (10, 11, 12, 13):
        raise ValueError("Celular incompleto: use DDD + número.")
    return {"nome": nome, "funcoes": funcoes, "crmv": crmv or None, "uf": uf or None,
            "esp": (form.get("especialidade") or "").strip()[:120] or None,
            "fone": fone or None, "email": email or None,
            "obs": (form.get("observacao") or "").strip()[:1000] or None,
            "ativo": form.get("ativo", "1") == "1"}


def salvar(form, pid=None):
    _init()
    d = _dados(form)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if pid:
                cur.execute("""
                    update public.team_members
                       set name=%s, roles=%s, crmv=%s, crmv_uf=%s, specialty=%s, phone=%s, email=%s,
                           notes=%s, active=%s, updated_at=now()
                     where id::text=%s returning id
                """, (d["nome"], d["funcoes"], d["crmv"], d["uf"], d["esp"], d["fone"], d["email"],
                      d["obs"], d["ativo"], str(pid)))
                r = cur.fetchone()
                if not r:
                    raise ValueError("Profissional não encontrado.")
            else:
                cur.execute("""
                    insert into public.team_members (name, roles, crmv, crmv_uf, specialty, phone, email, notes, active)
                    values (%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id
                """, (d["nome"], d["funcoes"], d["crmv"], d["uf"], d["esp"], d["fone"], d["email"],
                      d["obs"], d["ativo"]))
                r = cur.fetchone()
        conn.commit()
    return str(r[0])


def definir_ativo(pid, ativo):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.team_members set active=%s, updated_at=now() where id::text=%s",
                        (bool(ativo), str(pid)))
        conn.commit()


def contagem_por_funcao():
    _init()
    linhas = db._pg_fetchall("select unnest(roles) as f, count(*) as n from public.team_members "
                             "where active group by 1")
    return {r["f"]: r["n"] for r in linhas}
