"""
webapp/anestesia_link.py — Link para o anestesista preencher a ficha pelo celular, sem login.

Muitas vezes o anestesista é volante e não tem usuário no sistema. A clínica gera um link
(com QR code) da ficha; quem abre informa o nome e preenche só aquela ficha:
  * vale para UMA ficha (case_id), expira (padrão 24 h) e pode ser desligado na hora;
  * a sessão do convidado só entra nos endpoints da ficha anestésica daquele caso
    (ver/salvar/fármacos/sinais/fotos/etapas/PDF) — nada de clientes, financeiro, menu etc.

Tabela: public.anesthesia_links (token, case_id, expires_at, revoked_at...).
"""

import logging
import secrets
import time
from flask import flash, redirect, render_template, request, session, url_for

from . import db

log = logging.getLogger(__name__)

HORAS_PADRAO = 24
CHAVE_SESSAO = "anest_convidado"

# Endpoints que o convidado pode usar; o caso é conferido pelo caso_id da URL…
_COM_CASO = {"anestesia_ver", "anestesia_salvar", "anestesia_farmaco", "anestesia_sinais",
             "anestesia_anexar", "anestesia_etapa", "anestesia_pdf"}
# …ou pelo item (tabela, coluna do id na URL).
_POR_ITEM = {
    "anestesia_farmaco_apagar": ("surgical_items", "item_id"),
    "anestesia_sinais_apagar": ("surgical_vitals", "sinal_id"),
    "anestesia_anexo_apagar": ("surgical_attachments", "anexo_id"),
    "cirurgia_anexo": ("surgical_attachments", "anexo_id"),
}
_LIVRES = {"static", "anestesia_link_entrar", "anestesia_link_sair"}

_pronto = {"ok": False}


def _init():
    if _pronto["ok"]:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.anesthesia_links (
                    token       text primary key,
                    case_id     uuid not null,
                    created_at  timestamptz not null default now(),
                    created_by  text,
                    expires_at  timestamptz not null,
                    revoked_at  timestamptz,
                    last_name   text,
                    last_used_at timestamptz
                )""")
            cur.execute("create index if not exists anesthesia_links_case on public.anesthesia_links (case_id)")
            cur.execute("alter table public.anesthesia_links enable row level security")
        conn.commit()
    _pronto["ok"] = True


# ─── Banco ────────────────────────────────────────────────────────────────────
def link_ativo(caso_id):
    _init()
    return db._pg_fetchone(
        """select * from public.anesthesia_links
            where case_id = %s::uuid and revoked_at is null and expires_at > now()
            order by created_at desc limit 1""", (caso_id,))


def gerar(caso_id, usuario="", horas=HORAS_PADRAO):
    """Cria um link novo (desliga os anteriores da mesma ficha)."""
    _init()
    if not db._uuid_or_none(caso_id):
        raise ValueError("Ficha não encontrada.")
    token = secrets.token_urlsafe(18)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.anesthesia_links set revoked_at = now() "
                        "where case_id = %s::uuid and revoked_at is null", (caso_id,))
            cur.execute("""insert into public.anesthesia_links (token, case_id, created_by, expires_at)
                           values (%s, %s::uuid, %s, now() + %s * interval '1 hour')""",
                        (token, caso_id, usuario or None, max(1, min(int(horas), 72))))
        conn.commit()
    return token


def desligar(caso_id):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.anesthesia_links set revoked_at = now() "
                        "where case_id = %s::uuid and revoked_at is null", (caso_id,))
        conn.commit()


def validar(token):
    if not token or len(token) > 64:
        return None
    _init()
    return db._pg_fetchone(
        """select token, case_id::text as case_id, expires_at from public.anesthesia_links
            where token = %s and revoked_at is null and expires_at > now()""", (token,))


# ─── Sessão do convidado ──────────────────────────────────────────────────────
def convidado():
    """Dados do convidado se a sessão for de link de anestesia (e não de alguém logado)."""
    if session.get("usuario"):
        return None
    c = session.get(CHAVE_SESSAO)
    if not c or c.get("exp", 0) < time.time():
        return None
    return c


def _caso_do_item(tabela, item_id):
    if not db._uuid_or_none(item_id):
        return None
    r = db._pg_fetchone(f"select case_id::text as c from public.{tabela} where id = %s::uuid", (item_id,))
    return r["c"] if r else None


def convidado_pode(endpoint, view_args):
    """O convidado pode usar este endpoint? Confere se é da ficha dele e se o link ainda vale."""
    c = convidado()
    if not c:
        return False
    if endpoint in _LIVRES:
        return True
    view_args = view_args or {}
    if endpoint in _COM_CASO:
        caso = view_args.get("caso_id")
    elif endpoint in _POR_ITEM:
        tabela, chave = _POR_ITEM[endpoint]
        caso = _caso_do_item(tabela, view_args.get(chave))
    else:
        return False
    if caso != c["caso"]:
        return False
    # O link pode ter sido desligado pela clínica depois que o convidado entrou.
    if not validar(c["token"]):
        session.pop(CHAVE_SESSAO, None)
        return False
    return True


def qr_svg(texto):
    """QR code em SVG (inline). Sem a biblioteca segno instalada, devolve "" e a tela mostra só o link."""
    try:
        import io
        import segno
    except ImportError:
        return ""
    buf = io.BytesIO()
    segno.make(texto, error="m").save(buf, kind="svg", scale=5, border=2, xmldecl=False, svgns=True,
                                      dark="#0b0c0e", light="#ffffff")
    return buf.getvalue().decode("utf-8")


def nome_convidado():
    c = convidado()
    return (c or {}).get("nome") or ""


# ─── Rotas ────────────────────────────────────────────────────────────────────
def register_anestesia_link_routes(app):

    @app.context_processor
    def _ctx_convidado():
        c = convidado()
        return {"CONVIDADO": c} if c else {}

    @app.route("/ficha/<token>", methods=["GET", "POST"])
    def anestesia_link_entrar(token):
        link = validar(token)
        if not link:
            return render_template("anestesia_link_entrar.html", invalido=True), 404
        if session.get("usuario"):
            # Alguém da equipe abriu o link: vai direto para a ficha normal.
            return redirect(url_for("anestesia_ver", caso_id=link["case_id"]))
        from . import anestesia_db as adb
        try:
            f = adb.ficha(link["case_id"]) or {}
        except Exception:
            log.exception("link anestesia: falha ao ler a ficha")
            f = {}
        c = f.get("c") or {}
        if request.method == "POST":
            nome = (request.form.get("nome") or "").strip()[:120]
            if len(nome) < 3:
                flash("Digite seu nome.", "warning")
            else:
                exp = link["expires_at"]
                session[CHAVE_SESSAO] = {"token": token, "caso": link["case_id"], "nome": nome,
                                         "exp": exp.timestamp() if hasattr(exp, "timestamp") else time.time() + 3600}
                session.permanent = True
                try:
                    with db._pg_conn() as conn:
                        with conn.cursor() as cur:
                            cur.execute("update public.anesthesia_links set last_name = %s, last_used_at = now() "
                                        "where token = %s", (nome, token))
                        conn.commit()
                except Exception:
                    log.exception("link anestesia: falha ao anotar o uso")
                return redirect(url_for("anestesia_ver", caso_id=link["case_id"]))
        return render_template("anestesia_link_entrar.html", invalido=False, c=c, token=token,
                               nome=(session.get(CHAVE_SESSAO) or {}).get("nome", ""))

    @app.route("/ficha-sair")
    def anestesia_link_sair():
        session.pop(CHAVE_SESSAO, None)
        return render_template("anestesia_link_entrar.html", invalido=True, saiu=True)

    @app.route("/anestesia/<caso_id>/link", methods=["POST"])
    def anestesia_link(caso_id):
        u = session.get("usuario") or {}
        try:
            if request.form.get("desligar") == "1":
                desligar(caso_id)
                flash("Link do anestesista desligado.", "success")
            else:
                gerar(caso_id, u.get("nome") or u.get("username") or "", request.form.get("horas") or HORAS_PADRAO)
                flash("Link novo criado. Mostre o QR code, envie pelo WhatsApp ou copie o link.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("link anestesia: falha")
            flash("Não foi possível criar o link agora.", "danger")
        return redirect(url_for("anestesia_ver", caso_id=caso_id) + "#celular")
