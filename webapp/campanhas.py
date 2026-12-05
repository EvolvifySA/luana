"""
webapp/campanhas.py — Mala direta (CRM): mensagem para um grupo de clientes.

Públicos prontos (todos, inativos há X dias, aniversário do pet no mês, espécie, vacina atrasada,
clientes do banho e tosa, do hotel, da creche). Canais:
  * e-mail: enviado pelo SMTP da clínica, em segundo plano, com link de descadastro (LGPD);
  * WhatsApp: lista com um link por cliente (o envio automático está pausado — sem custo).
Quem pede para sair (link do e-mail) fica com clients.marketing_opt_out e não recebe mais campanhas.

Endpoints campanha_* (área Financeiro? não — Recepção) e campanha_descadastrar (público).
Tabelas: campaigns, campaign_recipients.
"""

import html
import logging
import threading
import time
from urllib.parse import quote

from flask import abort, current_app, flash, redirect, render_template, request, url_for
from itsdangerous import BadSignature, URLSafeSerializer

from . import db
from .extras_comum import usuario_atual

log = logging.getLogger(__name__)

PUBLICOS = {
    "todos": "Todos os clientes",
    "inativos": "Sem vir há X dias",
    "aniversario": "Aniversário do pet no mês",
    "especie": "Por espécie (cão, gato…)",
    "vacina": "Com vacina atrasada",
    "banho": "Clientes do banho e tosa",
    "hotel": "Clientes do hotel",
    "creche": "Clientes da creche",
}
CANAIS = {"email": "E-mail", "whatsapp": "WhatsApp (links)", "ambos": "E-mail + WhatsApp"}
_pronto = {"ok": False}


def _init():
    if _pronto["ok"]:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("alter table public.clients add column if not exists marketing_opt_out boolean not null default false")
            cur.execute("""create table if not exists public.campaigns (
                id uuid primary key default gen_random_uuid(), name text not null, channel text not null,
                audience jsonb not null default '{}'::jsonb, subject text, body text not null,
                status text not null default 'enviando', total int not null default 0, sent int not null default 0,
                failed int not null default 0, created_by text, created_at timestamptz not null default now())""")
            cur.execute("""create table if not exists public.campaign_recipients (
                id uuid primary key default gen_random_uuid(),
                campaign_id uuid not null references public.campaigns(id) on delete cascade,
                client_id uuid references public.clients(id) on delete set null,
                name text, pet text, email text, phone text,
                email_status text, error text, sent_at timestamptz)""")
            cur.execute("create index if not exists campaign_recipients_c on public.campaign_recipients (campaign_id)")
            for t in ("campaigns", "campaign_recipients"):
                cur.execute(f"alter table public.{t} enable row level security")
        conn.commit()
    _pronto["ok"] = True


def _filtro(publico, param):
    """SQL (where sobre clients c) + parâmetros para cada público."""
    if publico == "inativos":
        dias = max(7, int(param or 90))
        return ("""not exists (select 1 from public.tickets t where t.client_id = c.id and t.ticket_date >= current_date - %s)
                   and not exists (select 1 from public.petshop_services s where s.client_id = c.id and s.service_date >= current_date - %s)
                   and not exists (select 1 from public.appointments ap where ap.client_id = c.id and ap.appointment_date >= current_date - %s)""",
                [dias, dias, dias])
    if publico == "aniversario":
        mes = int(param or time.localtime().tm_mon)
        return ("exists (select 1 from public.animals a where a.client_id = c.id and a.deceased_at is null "
                "and extract(month from a.birth_date) = %s)", [mes])
    if publico == "especie":
        return ("exists (select 1 from public.animals a where a.client_id = c.id and a.deceased_at is null "
                "and lower(a.species) like %s)", [f"%{(param or '').strip().lower()}%"])
    if publico == "vacina":
        return ("""exists (select 1 from public.vaccinations v join public.animals a on a.id = v.animal_id
                    where v.client_id = c.id and a.deceased_at is null and coalesce(v.return_attended, false) = false
                      and v.return_declined_at is null
                      and coalesce(v.return_at, v.applied_at + interval '1 year') < current_date)""", [])
    if publico == "banho":
        return ("exists (select 1 from public.petshop_services s where s.client_id = c.id)", [])
    if publico == "hotel":
        return ("exists (select 1 from public.hotel_stays h where h.client_id = c.id)", [])
    if publico == "creche":
        return ("exists (select 1 from public.creche_days d where d.client_id = c.id)", [])
    return ("true", [])


def publico(publico_k, param, canal):
    """Clientes do público, já sem quem saiu da lista e sem contato no canal escolhido."""
    _init()
    onde, args = _filtro(publico_k, param)
    try:
        rows = db._pg_fetchall(
            f"""select c.id, c.name, c.email, coalesce(nullif(c.mobile, ''), c.phone) as fone,
                       (select a.name from public.animals a where a.client_id = c.id and a.deceased_at is null
                         order by a.created_at limit 1) as pet
                  from public.clients c
                 where not coalesce(c.marketing_opt_out, false) and ({onde})
                 order by lower(c.name)""", tuple(args))
    except Exception:
        log.exception("campanha: público %s indisponível", publico_k)
        return []
    out = []
    for r in rows:
        email = (r.get("email") or "").strip().lower()
        fone = "".join(ch for ch in (r.get("fone") or "") if ch.isdigit())
        tem_email = "@" in email
        tem_fone = len(fone) >= 10
        if (canal == "email" and not tem_email) or (canal == "whatsapp" and not tem_fone) or not (tem_email or tem_fone):
            continue
        out.append({"id": str(r["id"]), "nome": r["name"] or "", "email": email if tem_email else "",
                    "fone": fone if tem_fone else "", "pet": r.get("pet") or ""})
    return out


def preencher(texto, c, clinica):
    return (texto.replace("{tutor}", (c["nome"] or "").split(" ")[0].title())
                 .replace("{pet}", (c["pet"] or "seu pet").title())
                 .replace("{clinica}", clinica))


def _serializer():
    return URLSafeSerializer(current_app.secret_key, salt="descadastro")


def _enviar_emails(app, camp_id, lista, assunto, corpo, clinica):
    from .email_utils import enviar_email
    with app.app_context():
        ok = falhou = 0
        for c in lista:
            if not c["email"]:
                continue
            texto = preencher(corpo, c, clinica)
            corpo_html = ("<div style='font-family:Arial,sans-serif;font-size:15px;line-height:1.5;color:#222;max-width:560px'>"
                          + html.escape(texto).replace("\n", "<br>")
                          + f"<hr style='border:0;border-top:1px solid #ddd;margin:24px 0 10px'>"
                          f"<p style='font-size:12px;color:#888'>{html.escape(clinica)} · Não quer mais receber? "
                          f"<a href='{c['sair']}'>Clique aqui para sair da lista</a>.</p></div>")
            try:
                enviar_email(c["email"], preencher(assunto, c, clinica), corpo_html,
                             texto + f"\n\n---\nNão quer mais receber? {c['sair']}")
                status, erro = "enviado", None
                ok += 1
            except Exception as e:
                status, erro = "falhou", str(e)[:200]
                falhou += 1
            try:
                with db._pg_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute("""update public.campaign_recipients set email_status=%s, error=%s, sent_at=now()
                                        where campaign_id=%s::uuid and client_id=%s::uuid""", (status, erro, camp_id, c["id"]))
                        cur.execute("update public.campaigns set sent=%s, failed=%s where id=%s::uuid", (ok, falhou, camp_id))
                    conn.commit()
            except Exception:
                log.exception("campanha: falha ao anotar envio")
            time.sleep(1.2)          # devagar, para o provedor de e-mail não bloquear
        with db._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("update public.campaigns set status='concluida', sent=%s, failed=%s where id=%s::uuid",
                            (ok, falhou, camp_id))
            conn.commit()


def criar(dados):
    _init()
    from .aparencia import nome_clinica
    from .email_utils import email_configurado
    nome = (dados.get("nome") or "").strip()[:120]
    corpo = (dados.get("mensagem") or "").strip()[:4000]
    assunto = (dados.get("assunto") or "").strip()[:150]
    canal = dados.get("canal") if dados.get("canal") in CANAIS else "email"
    pub = dados.get("publico") if dados.get("publico") in PUBLICOS else "todos"
    param = (dados.get("param") or "").strip()[:40]
    if not nome or not corpo:
        raise ValueError("Dê um nome e escreva a mensagem.")
    if canal in ("email", "ambos"):
        if not assunto:
            raise ValueError("Escreva o assunto do e-mail.")
        if not email_configurado():
            raise ValueError("O envio de e-mail não está configurado (Ajustes → Portal do tutor → testar e-mail).")
    lista = publico(pub, param, canal)
    if not lista:
        raise ValueError("Ninguém neste público tem contato para esse canal.")
    s = _serializer()
    for c in lista:
        c["sair"] = url_for("campanha_descadastrar", token=s.dumps(c["id"]), _external=True)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""insert into public.campaigns (name, channel, audience, subject, body, status, total, created_by)
                           values (%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                        (nome, canal, db.Json({"publico": pub, "param": param}), assunto or None, corpo,
                         "enviando" if canal in ("email", "ambos") else "concluida", len(lista), usuario_atual() or None))
            camp_id = str(cur.fetchone()[0])
            for c in lista:
                cur.execute("""insert into public.campaign_recipients (campaign_id, client_id, name, pet, email, phone, email_status)
                               values (%s,%s,%s,%s,%s,%s,%s)""",
                            (camp_id, c["id"], c["nome"], c["pet"], c["email"] or None, c["fone"] or None,
                             "na_fila" if (canal != "whatsapp" and c["email"]) else None))
        conn.commit()
    if canal in ("email", "ambos"):
        app = current_app._get_current_object()
        threading.Thread(target=_enviar_emails, args=(app, camp_id, lista, assunto, corpo, nome_clinica()),
                         daemon=True).start()
    return camp_id


def listar():
    _init()
    return db._pg_fetchall("select * from public.campaigns order by created_at desc limit 50")


def detalhe(camp_id):
    _init()
    from .aparencia import nome_clinica
    c = db._pg_fetchone("select * from public.campaigns where id = %s::uuid", (db._uuid_or_none(camp_id),)) \
        if db._uuid_or_none(camp_id) else None
    if not c:
        return None, []
    rows = db._pg_fetchall("select * from public.campaign_recipients where campaign_id = %s order by lower(name)", (c["id"],))
    clinica = nome_clinica()
    dest = []
    for r in rows:
        fone = r.get("phone") or ""
        if fone and len(fone) in (10, 11):
            fone = "55" + fone
        txt = preencher(c["body"], {"nome": r.get("name") or "", "pet": r.get("pet") or ""}, clinica)
        dest.append({**r, "zap": f"https://wa.me/{fone}?text={quote(txt)}" if fone else ""})
    return c, dest


def register_campanhas_routes(app):

    @app.route("/campanhas", methods=["GET", "POST"])
    def campanhas():
        if request.method == "POST":
            try:
                camp_id = criar(request.form)
                flash("Campanha criada." + (" Os e-mails estão saindo aos poucos." if request.form.get("canal") != "whatsapp" else ""),
                      "success")
                return redirect(url_for("campanha_ver", camp_id=camp_id))
            except ValueError as e:
                flash(str(e), "warning")
        pub = request.args.get("publico") or request.form.get("publico") or "todos"
        param = request.args.get("param") or request.form.get("param") or ""
        canal = request.args.get("canal") or request.form.get("canal") or "email"
        from .email_utils import email_configurado
        return render_template("campanhas.html", publicos=PUBLICOS, canais=CANAIS, pub=pub, param=param, canal=canal,
                               previa=publico(pub, param, canal), lista=listar(), form=request.form,
                               email_ok=email_configurado())

    @app.route("/campanhas/<camp_id>")
    def campanha_ver(camp_id):
        c, dest = detalhe(camp_id)
        if not c:
            abort(404)
        return render_template("campanha_ver.html", c=c, dest=dest, publicos=PUBLICOS, canais=CANAIS)

    @app.route("/descadastrar/<token>", methods=["GET", "POST"])
    def campanha_descadastrar(token):
        _init()
        try:
            client_id = _serializer().loads(token)
        except BadSignature:
            abort(404)
        from .aparencia import nome_clinica
        feito = False
        if request.method == "POST" and db._uuid_or_none(client_id):
            with db._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("update public.clients set marketing_opt_out = true where id = %s::uuid", (client_id,))
                conn.commit()
            feito = True
        return render_template("campanha_descadastrar.html", feito=feito, clinica=nome_clinica())
