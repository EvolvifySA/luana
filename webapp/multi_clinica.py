"""
webapp/multi_clinica.py — Um link só para todas as clínicas: o login decide onde a pessoa entra.

Cada clínica continua com o próprio sistema e o próprio banco (dados nunca se misturam).
O que muda é a porta de entrada:
  1. A pessoa abre o link comum (ex.: vet.atrator.tech) e digita usuário e senha.
  2. Se o usuário não é desta clínica, o login procura nos bancos das outras clínicas
     (CLINICAS no .env), confere a senha no Supabase Auth (que é um só para todas) e grava o
     cookie `atravet_clinica=<chave>`.
  3. O Caddy lê esse cookie e manda as próximas requisições para o sistema daquela clínica;
     lá, /entrar-sso confere um passe assinado (vale 60 s) e abre a sessão. O link não muda.
  4. Sair apaga o cookie: volta para a tela de login comum.

.env (comum a todas):  CLINICAS=luana=postgres,atrator=atravet_teste
.env de cada clínica:  CLINICA_CHAVE=luana   (no .env.atrator: CLINICA_CHAVE=atrator)
Sem CLINICAS no .env, nada disso liga (cada clínica no próprio endereço, como antes).

Caddy (exemplo):
    vet.atrator.tech {
        @atrator header_regexp Cookie (^|;\\s*)atravet_clinica=atrator(;|$)
        handle @atrator { reverse_proxy 127.0.0.1:8001 }
        handle { reverse_proxy 127.0.0.1:8000 }
    }
"""

import hashlib
import logging
import os

import psycopg2
import psycopg2.extras
from flask import flash, redirect, request, session, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from . import db

log = logging.getLogger(__name__)

COOKIE = "atravet_clinica"


def clinicas():
    """{chave: banco} a partir de CLINICAS=luana=postgres,atrator=atravet_teste."""
    out = {}
    for parte in (os.environ.get("CLINICAS") or "").split(","):
        if "=" in parte:
            k, v = parte.split("=", 1)
            if k.strip() and v.strip():
                out[k.strip().lower()] = v.strip()
    return out


def chave_local():
    return (os.environ.get("CLINICA_CHAVE") or "").strip().lower()


def ligado():
    return bool(clinicas()) and chave_local() in clinicas()


def _segredo():
    # Igual em todas as clínicas: SSO_SECRET, ou derivado da chave do Supabase (que vem do .env comum).
    base = os.environ.get("SSO_SECRET") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or ""
    return hashlib.sha256(("atravet-sso:" + base).encode()).hexdigest()


def _passe():
    return URLSafeTimedSerializer(_segredo(), salt="entrar-clinica")


def _usuarios_em(banco, login):
    """Usuários ativos com este e-mail (ou usuário antigo) no banco de outra clínica."""
    _, kw = db._pg_connect_args()
    kw = dict(kw)
    kw["dbname"] = banco
    kw["connect_timeout"] = 8
    try:
        with psycopg2.connect(**kw) as conn:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                campo = "email" if "@" in login else "username"
                cur.execute(f"""select username, email from public.users
                                 where lower({campo}) = lower(%s) and coalesce(active, true) and email is not null""",
                            (login.strip(),))
                return cur.fetchall()
    except Exception:
        log.exception("multi-clínica: não consegui consultar o banco %s", banco)
        return []


def _senha_ok(email, senha):
    try:
        r = db._supabase_auth_request("POST", "/auth/v1/token", params={"grant_type": "password"},
                                      json_data={"email": email, "password": senha})
        return r.status_code == 200
    except Exception:
        log.exception("multi-clínica: falha ao conferir a senha")
        return False


def procurar(login, senha):
    """(chave da clínica, e-mail) onde este login/senha entra (fora a local), ou None."""
    if not ligado() or not login or not senha:
        return None
    local = chave_local()
    for chave, banco in clinicas().items():
        if chave == local:
            continue
        for u in _usuarios_em(banco, login):
            if _senha_ok(u["email"], senha):
                return chave, u["email"]
    return None


def clinica_do_tutor(email):
    """Chave da outra clínica onde este e-mail é cliente (portal do tutor), ou None."""
    if not ligado() or not email:
        return None
    local = chave_local()
    for chave, banco in clinicas().items():
        if chave == local:
            continue
        _, kw = db._pg_connect_args()
        kw = dict(kw)
        kw["dbname"] = banco
        kw["connect_timeout"] = 8
        try:
            with psycopg2.connect(**kw) as conn:
                with conn.cursor() as cur:
                    cur.execute("select 1 from public.clients where lower(email) = lower(%s) limit 1", (email.strip(),))
                    if cur.fetchone():
                        return chave
        except Exception:
            log.exception("multi-clínica: não consegui consultar o banco %s (portal)", banco)
    return None


def portal_redirecionar_para(chave, email):
    """Tutor de outra clínica: cookie da clínica + passe para o portal de lá pedir o código."""
    passe = URLSafeTimedSerializer(_segredo(), salt="portal-clinica").dumps({"e": email.strip().lower(), "c": chave})
    resp = redirect(url_for("portal_entrar_sso", t=passe))
    _gravar_cookie(resp, chave)
    return resp


def redirecionar_para(chave, email):
    """Grava o cookie da clínica e manda para /entrar-sso com o passe (o Caddy já roteia pelo cookie)."""
    passe = _passe().dumps({"e": email.strip().lower(), "c": chave})
    resp = redirect(url_for("entrar_sso", t=passe))
    _gravar_cookie(resp, chave)
    return resp


def _gravar_cookie(resp, chave):
    resp.set_cookie(COOKIE, chave, max_age=60 * 60 * 24 * 30, secure=request.is_secure, httponly=True, samesite="Lax")


def marcar_local(resp):
    """Depois de um login normal: fixa o cookie desta clínica (para o Caddy manter a pessoa aqui)."""
    if ligado():
        _gravar_cookie(resp, chave_local())
    return resp


def register_multi_clinica_routes(app):

    @app.route("/portal/entrar-sso")
    def portal_entrar_sso():
        """Chegou aqui pelo link único: pede o código deste portal para o e-mail do tutor."""
        try:
            dados = URLSafeTimedSerializer(_segredo(), salt="portal-clinica").loads(request.args.get("t") or "", max_age=60)
        except (BadSignature, SignatureExpired):
            return redirect(url_for("portal_entrar"))
        if dados.get("c") != chave_local():
            log.error("multi-clínica: passe do portal para %s chegou em %s (confira o Caddy)", dados.get("c"), chave_local())
            resp = redirect(url_for("portal_entrar"))
            resp.delete_cookie(COOKIE)
            return resp
        from . import portal_db
        from .email_utils import enviar_codigo_portal
        email = portal_db.normalizar_email(dados.get("e"))
        try:
            if portal_db.clientes_do_email(email):
                codigo = portal_db.criar_codigo(email, request.headers.get("X-Forwarded-For", request.remote_addr or ""))
                enviar_codigo_portal(email, codigo)
        except portal_db.LimiteCodigos:
            flash("Você pediu vários códigos seguidos. Aguarde alguns minutos e tente de novo.", "erro")
        except Exception:
            log.exception("multi-clínica: falha ao enviar o código do portal")
            flash("Não conseguimos enviar o código agora. Tente novamente em instantes.", "erro")
        session["portal_email_pendente"] = email
        return redirect(url_for("portal_codigo"))

    @app.route("/entrar-sso")
    def entrar_sso():
        try:
            dados = _passe().loads(request.args.get("t") or "", max_age=60)
        except SignatureExpired:
            flash("O acesso expirou. Entre de novo.", "warning")
            return redirect(url_for("login"))
        except BadSignature:
            flash("Acesso inválido.", "danger")
            return redirect(url_for("login"))
        if dados.get("c") != chave_local():
            # O Caddy ainda não está roteando pelo cookie para esta clínica.
            log.error("multi-clínica: passe para %s chegou em %s (confira o Caddy)", dados.get("c"), chave_local())
            resp = redirect(url_for("login"))
            resp.delete_cookie(COOKIE)
            flash("Não foi possível abrir a sua clínica por este endereço. Fale com o suporte.", "danger")
            return resp
        row = db._pg_usuario_por_email(dados.get("e") or "")
        if not row or not row.get("active", True):
            flash("Usuário não encontrado nesta clínica.", "danger")
            return redirect(url_for("login"))
        import time
        user = {"id": row["id"], "username": row["username"], "nome": row.get("full_name") or row["username"],
                "email": row.get("email") or "", "auth_user_id": str(row.get("auth_user_id") or "")}
        try:
            from . import permissoes, usuarios_db
            permissoes.preencher_sessao(user, usuarios_db.linha_permissoes(user["id"]))
            usuarios_db.registrar_acesso(user["id"])
        except Exception:
            log.exception("multi-clínica: falha ao carregar as permissões")
        session.clear()
        session["usuario"] = user
        session["login_em"] = time.time()
        flash(f"Bem-vindo(a), {user['nome']}!", "success")
        return marcar_local(redirect(url_for("dashboard")))
