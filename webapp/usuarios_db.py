"""
webapp/usuarios_db.py — Usuários do sistema (login da equipe) com perfil e permissões.

Usa a tabela que já existe, public.users, e acrescenta colunas:
  profile         perfil pronto (admin, veterinario, recepcao, auxiliar, financeiro, petshop)
  permissions     ajuste fino: lista de áreas (jsonb); vazio = padrão do perfil
  team_member_id  profissional da Equipe ligado a este login (opcional)
  last_login_at   último acesso

O login continua no Supabase Auth (e-mail + senha). Criar usuário cria também a conta no Auth.
Regras: nunca fica sem nenhum Administrador ativo; limite de usuários ativos pelo plano
(planos.limite_usuarios, com USUARIOS_MAX no .env sobrepondo).
"""

import json
import re

from . import db
from .permissoes import CHAVES_AREAS, PERFIL_PADRAO, PERFIS, areas_padrao, lista_perfis, nome_perfis, perfil_valido

_PRONTO = False
SENHA_MIN = 6        # mínimo do Supabase Auth


def _init():
    global _PRONTO
    if _PRONTO:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("alter table public.users add column if not exists profile text")
            cur.execute("alter table public.users add column if not exists permissions jsonb")
            cur.execute("alter table public.users add column if not exists team_member_id uuid")
            cur.execute("alter table public.users add column if not exists last_login_at timestamptz")
            # Quem já existia antes desta tela vira Administrador.
            cur.execute("update public.users set profile = 'admin' where profile is null")
        conn.commit()
    _PRONTO = True


def _role_legado(perfis):
    # A coluna antiga "role" tem um check (admin/staff/vet/owner); mantemos coerente.
    perfis = lista_perfis(perfis)
    if "admin" in perfis:
        return "admin"
    if set(perfis) & {"veterinario", "cirurgiao", "anestesista"}:
        return "vet"
    return "staff"


# ─── Leitura ──────────────────────────────────────────────────────────────────
def linha_permissoes(user_id):
    """Linha mínima para a trava (perfil, ajuste fino, ativo). None se o usuário sumiu."""
    if not user_id:
        return None
    _init()
    return db._pg_fetchone(
        "select id, profile, permissions, active from public.users where id::text = %s",
        (str(user_id),))


def _formatar(r):
    perfil = perfil_valido(r.get("profile"))
    from .permissoes import areas_do_usuario
    perms = r.get("permissions")
    r["perfis"] = lista_perfis(r.get("profile"))
    r["perfil"] = perfil
    r["perfil_nome"] = nome_perfis(r.get("profile"))
    r["perfil_icone"] = PERFIS[perfil]["icone"]
    r["personalizado"] = perfil != "admin" and isinstance(perms, list) \
        and sorted(perms) != sorted(areas_padrao(r["perfis"]))
    r["areas"] = areas_do_usuario(perfil, perms)
    r["ultimo_acesso_txt"] = r["last_login_at"].strftime("%d/%m/%Y %H:%M") if r.get("last_login_at") else ""
    r["id"] = str(r["id"])
    r["team_member_id"] = str(r["team_member_id"]) if r.get("team_member_id") else ""
    return r


def listar():
    _init()
    from . import equipe_db
    equipe_db._init()
    linhas = db._pg_fetchall("""
        select u.id, u.username, u.full_name, u.email, u.profile, u.permissions, u.active,
               u.team_member_id, u.last_login_at, u.created_at, u.auth_user_id,
               t.name as profissional_nome
          from public.users u
          left join public.team_members t on t.id = u.team_member_id
         order by u.active desc, lower(coalesce(u.full_name, u.username))
    """)
    return [_formatar(r) for r in linhas]


def get(user_id):
    _init()
    r = db._pg_fetchone("""
        select id, username, full_name, email, profile, permissions, active, team_member_id,
               last_login_at, created_at, auth_user_id
          from public.users where id::text = %s
    """, (str(user_id),))
    return _formatar(r) if r else None


def contar_ativos():
    _init()
    return db._pg_fetchone("select count(*) as n from public.users where active")["n"]


def _admins_ativos(excluir_id=None):
    _init()
    return db._pg_fetchone(
        "select count(*) as n from public.users where active"
        " and (',' || coalesce(nullif(profile, ''), 'admin') || ',') like '%%,admin,%%'"
        " and id::text <> %s", (str(excluir_id or ""),))["n"]


def registrar_acesso(user_id):
    try:
        _init()
        with db._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("update public.users set last_login_at = now() where id::text = %s", (str(user_id),))
            conn.commit()
    except Exception:
        pass


# ─── Limite do plano ──────────────────────────────────────────────────────────
def situacao_limite():
    from . import planos
    limite = planos.limite_usuarios()
    ativos = contar_ativos()
    return {"limite": limite, "ativos": ativos,
            "atingido": limite is not None and ativos >= limite,
            "plano": planos.PLANOS_MODULOS[planos.plano_atual()]["nome"]}


# ─── Supabase Auth ────────────────────────────────────────────────────────────
def _erro_auth(resp):
    msg = db._extract_supabase_error(resp) or ""
    low = msg.lower()
    if "already" in low or "registered" in low or "exists" in low:
        return "Esse e-mail já tem uma conta no AtraVet. Use outro e-mail."
    if "password" in low:
        return f"Senha recusada pelo servidor de login: {msg}"
    if "email" in low and "invalid" in low:
        return "E-mail inválido."
    return msg or "Falha no servidor de login."


def _auth_criar(email, senha, nome, username):
    resp = db._supabase_auth_request("POST", "/auth/v1/admin/users", json_data={
        "email": email, "password": senha, "email_confirm": True,
        "user_metadata": {"full_name": nome, "username": username},
    })
    if resp.status_code not in (200, 201):
        raise ValueError(_erro_auth(resp))
    payload = resp.json() if resp.content else {}
    user = payload.get("user") or payload
    if not user.get("id"):
        raise ValueError("O servidor de login não devolveu o usuário criado.")
    return user["id"]


def _auth_atualizar(auth_id, **campos):
    resp = db._supabase_auth_request("PUT", f"/auth/v1/admin/users/{auth_id}", json_data=campos)
    if resp.status_code not in (200, 201):
        raise ValueError(_erro_auth(resp))


def _auth_apagar(auth_id):
    try:
        db._supabase_auth_request("DELETE", f"/auth/v1/admin/users/{auth_id}")
    except Exception:
        pass


# ─── Validação ────────────────────────────────────────────────────────────────
_RE_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_RE_USER = re.compile(r"^[a-z0-9._-]{3,40}$")


def _areas_do_form(form, perfis):
    """Caixinhas marcadas → lista de áreas; igual à soma das funções → None (segue as funções)."""
    if "admin" in perfis:
        return None
    if form.get("ajuste_fino") != "1":
        return None
    marcadas = [a for a in CHAVES_AREAS if form.get(f"area_{a}") == "1"]
    if sorted(marcadas) == sorted(areas_padrao(perfis)):
        return None
    return marcadas


def _perfis_do_form(form):
    if hasattr(form, "getlist"):
        valores = form.getlist("perfis") or form.getlist("perfil")
    else:
        valores = form.get("perfis") or form.get("perfil") or []
    if isinstance(valores, str):
        valores = valores.split(",")
    return [p for p in PERFIS if p in valores]      # ordem fixa


def _dados(form, novo):
    nome = (form.get("nome") or "").strip()[:120]
    email = (form.get("email") or "").strip().lower()[:160]
    username = (form.get("username") or "").strip().lower()[:40]
    perfis = _perfis_do_form(form)
    if not nome:
        raise ValueError("Informe o nome.")
    if not _RE_EMAIL.match(email):
        raise ValueError("Informe um e-mail válido (é com ele que o login funciona).")
    if not _RE_USER.match(username):
        raise ValueError("Usuário: de 3 a 40 letras minúsculas, números, ponto, hífen ou sublinhado, sem espaço.")
    if not perfis:
        raise ValueError("Marque pelo menos uma função (pode marcar várias).")
    team = (form.get("team_member_id") or "").strip() or None
    crmv = re.sub(r"[^0-9A-Za-z./-]", "", form.get("crmv") or "")[:20]
    uf = (form.get("crmv_uf") or "").strip().upper()[:2]
    if crmv and not uf:
        raise ValueError("Escolha a UF do CRMV.")
    d = {"nome": nome, "email": email, "username": username, "perfis": perfis,
         "perfil": ",".join(perfis), "permissoes": _areas_do_form(form, perfis), "team_member_id": team,
         "crmv": crmv or None, "uf": uf or None}
    if novo:
        senha = form.get("senha") or ""
        if len(senha) < SENHA_MIN:
            raise ValueError(f"A senha inicial precisa ter pelo menos {SENHA_MIN} caracteres.")
        d["senha"] = senha
    return d


def _conferir_unicos(d, excluir_id=None):
    r = db._pg_fetchone("select id from public.users where lower(username) = %s and id::text <> %s",
                        (d["username"], str(excluir_id or "")))
    if r:
        raise ValueError(f"O usuário \"{d['username']}\" já existe. Escolha outro.")
    r = db._pg_fetchone("select id, active from public.users where lower(email) = %s and id::text <> %s",
                        (d["email"], str(excluir_id or "")))
    if r:
        raise ValueError("Já existe um usuário com esse e-mail" +
                         ("" if r["active"] else " (desativado — reative-o na lista)") + ".")


# Função do usuário → função na Equipe (para aparecer na escolha de cirurgião, anestesista...).
_PERFIL_EQUIPE = {"veterinario": "veterinario", "cirurgiao": "cirurgiao", "anestesista": "anestesista",
                  "recepcao": "recepcao", "auxiliar": "auxiliar", "petshop": "tosador"}


def _ligar_equipe(d):
    """Garante a pessoa na Equipe com as funções marcadas (e o CRMV). Devolve o id do profissional."""
    funcoes = [_PERFIL_EQUIPE[p] for p in d["perfis"] if p in _PERFIL_EQUIPE]
    if not funcoes and not d.get("team_member_id"):
        return None            # só administrador/financeiro: não precisa estar na Equipe
    from . import equipe_db
    atual = equipe_db.get(d["team_member_id"]) if d.get("team_member_id") else None
    if not atual and d.get("email"):
        achado = db._pg_fetchone("select id::text as id from public.team_members where lower(email) = %s limit 1",
                                 (d["email"],))
        atual = equipe_db.get(achado["id"]) if achado else None
    if not atual:   # mesmo nome já cadastrado na Equipe (sem login ligado) → usa esse, não duplica
        achado = db._pg_fetchone(
            """select t.id::text as id from public.team_members t
                where lower(trim(t.name)) = lower(trim(%s))
                  and not exists (select 1 from public.users u where u.team_member_id = t.id)
                order by t.created_at limit 1""", (d["nome"],))
        atual = equipe_db.get(achado["id"]) if achado else None
    juntas = list(dict.fromkeys((atual or {}).get("funcoes", []) + funcoes)) or ["outro"]
    form = {"nome": d["nome"], "crmv": d.get("crmv") or (atual or {}).get("crmv") or "",
            "crmv_uf": d.get("uf") or (atual or {}).get("crmv_uf") or "",
            "especialidade": (atual or {}).get("specialty") or "",
            "celular": (atual or {}).get("phone") or "", "email": d.get("email") or (atual or {}).get("email") or "",
            "observacao": (atual or {}).get("notes") or "", "ativo": "1"}

    class _F(dict):
        def getlist(self, k):
            return juntas if k == "funcoes" else []
    if not form["crmv"]:
        form["crmv_uf"] = ""
    return equipe_db.salvar(_F(form), atual["id"] if atual else None)


# ─── Escrita ──────────────────────────────────────────────────────────────────
def criar(form):
    _init()
    d = _dados(form, novo=True)
    lim = situacao_limite()
    if lim["atingido"]:
        raise ValueError(f"Seu plano permite até {lim['limite']} usuário(s) ativo(s).")
    _conferir_unicos(d)
    d["team_member_id"] = _ligar_equipe(d)
    from werkzeug.security import generate_password_hash
    auth_id = _auth_criar(d["email"], d["senha"], d["nome"], d["username"])
    try:
        with db._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    insert into public.users (username, password_hash, full_name, role, active, email,
                                              auth_user_id, profile, permissions, team_member_id)
                    values (%s, %s, %s, %s, true, %s, %s::uuid, %s, %s::jsonb, %s::uuid)
                    returning id
                """, (d["username"], generate_password_hash(d["senha"]), d["nome"], _role_legado(d["perfis"]),
                      d["email"], auth_id, d["perfil"],
                      json.dumps(d["permissoes"]) if d["permissoes"] is not None else None,
                      d["team_member_id"]))
                novo = str(cur.fetchone()[0])
            conn.commit()
    except Exception:
        _auth_apagar(auth_id)      # não deixa conta órfã no Auth
        raise
    return novo


def atualizar(user_id, form, quem_id=None):
    _init()
    atual = get(user_id)
    if not atual:
        raise ValueError("Usuário não encontrado.")
    d = _dados(form, novo=False)
    _conferir_unicos(d, excluir_id=user_id)
    d["team_member_id"] = _ligar_equipe(d)
    if atual["perfil"] == "admin" and "admin" not in d["perfis"] and atual["active"] and _admins_ativos(user_id) == 0:
        raise ValueError("Este é o único Administrador ativo. Torne outra pessoa Administrador antes de mudar o perfil dele.")
    if d["email"] != (atual.get("email") or "").lower():
        if not atual.get("auth_user_id"):
            raise ValueError("Este usuário não tem conta no servidor de login; não dá para trocar o e-mail aqui.")
        _auth_atualizar(atual["auth_user_id"], email=d["email"], email_confirm=True)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                update public.users
                   set username = %s, full_name = %s, email = %s, profile = %s, role = %s,
                       permissions = %s::jsonb, team_member_id = %s::uuid, updated_at = now()
                 where id::text = %s
            """, (d["username"], d["nome"], d["email"], d["perfil"], _role_legado(d["perfis"]),
                  json.dumps(d["permissoes"]) if d["permissoes"] is not None else None,
                  d["team_member_id"], str(user_id)))
        conn.commit()


def definir_ativo(user_id, ativo, quem_id=None):
    _init()
    atual = get(user_id)
    if not atual:
        raise ValueError("Usuário não encontrado.")
    if not ativo:
        if str(user_id) == str(quem_id or ""):
            raise ValueError("Você não pode desativar o seu próprio acesso.")
        if atual["perfil"] == "admin" and _admins_ativos(user_id) == 0:
            raise ValueError("Este é o único Administrador ativo. A clínica não pode ficar sem administrador.")
    elif not atual["active"]:
        lim = situacao_limite()
        if lim["atingido"]:
            raise ValueError(f"Seu plano permite até {lim['limite']} usuário(s) ativo(s). "
                             "Desative outro usuário ou faça o upgrade.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.users set active = %s, updated_at = now() where id::text = %s",
                        (bool(ativo), str(user_id)))
        conn.commit()


def redefinir_senha(user_id, senha):
    _init()
    if len(senha or "") < SENHA_MIN:
        raise ValueError(f"A senha precisa ter pelo menos {SENHA_MIN} caracteres.")
    atual = get(user_id)
    if not atual:
        raise ValueError("Usuário não encontrado.")
    if not atual.get("auth_user_id"):
        raise ValueError("Este usuário não tem conta no servidor de login.")
    _auth_atualizar(atual["auth_user_id"], password=senha)
    from werkzeug.security import generate_password_hash
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.users set password_hash = %s, updated_at = now() where id::text = %s",
                        (generate_password_hash(senha), str(user_id)))
        conn.commit()
