"""
webapp/site_vitrine.py: Site público do AtraVet (vitrine da Atrator).

  * /                 Página inicial do produto (só com SITE_VITRINE=1 e visitante não logado;
                      o desvio fica no exigir_login de routes.py). Logado continua no painel.
  * /site             A mesma página, para a equipe logada ver o site.
  * /demonstracao     POST do formulário "Agendar demonstração" (GET volta para /#demo);
                      deu certo → /demonstracao/obrigado (botão "Falar agora no WhatsApp").
  * /privacidade      Política de Privacidade e LGPD (pública em TODAS as clínicas).
  * /demo/pedidos     Pedidos de demonstração recebidos (só Administrador, só na vitrine).

Tabela: public.demo_requests (criada na primeira vez que for usada).
Nada de analytics, pixel ou serviço de terceiros: só o SMTP que o sistema já usa.

Para trocar dados da empresa (CNPJ, endereço, encarregado), edite só as constantes abaixo.
"""

import html
import logging
import os
import re
import threading
from datetime import date

from flask import abort, flash, redirect, render_template, request, session, url_for

from . import db, planos

log = logging.getLogger(__name__)

# ─── Dados da empresa (preencher / revisar) ───────────────────────────────────
EMPRESA = "Atrator"
EMPRESA_RAZAO = "Atrator"                # razão social completa (preencher)
EMPRESA_CNPJ = ""                        # ex.: "00.000.000/0001-00" (vazio = não aparece)
EMPRESA_ENDERECO = ""                    # endereço completo (vazio = não aparece)
EMPRESA_CIDADE = "João Pessoa/PB"
PRODUTO = "AtraVet"
EMAIL_CONTATO = "suporte@evolvify.cloud"
WHATSAPP_TXT = "(83) 92003-7703"
ENCARREGADO_NOME = "Atrator"             # nome do encarregado (DPO); troque pelo nome da pessoa
EMAIL_DPO = "suporte@evolvify.cloud"
EMAIL_AVISO_DEMO = "suporte@evolvify.cloud"   # quem recebe o aviso de novo pedido de demonstração
PRAZO_RESPOSTA_DIAS = 15
POLITICA_ATUALIZADA = "04/12/2026"
PROVA_SOCIAL = "Em uso por clínica veterinária em João Pessoa/PB"   # "" para esconder

TEXTO_CONSENTIMENTO = ("Concordo com a Política de Privacidade do AtraVet e autorizo a Atrator a usar "
                       "estes dados para entrar em contato sobre a demonstração.")
TEXTO_NOVIDADES = "Aceito receber novidades do AtraVet por e-mail ou WhatsApp."

LIMITE_POR_HORA = 5     # pedidos por IP por hora

TIPOS = [
    ("domiciliar", "Veterinário(a) domiciliar"),
    ("clinica", "Clínica veterinária"),
    ("clinica_hotel", "Clínica com hotel"),
    ("clinica_petshop", "Clínica com pet shop"),
    ("completo", "Clínica com hotel e pet shop"),
]
NOME_TIPO = dict(TIPOS)
PERIODOS = ["Manhã", "Tarde", "Noite"]
UFS = ["AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS", "MG", "PA", "PB", "PR",
       "PE", "PI", "RJ", "RN", "RS", "RO", "RR", "SC", "SP", "SE", "TO"]
STATUS = {"novo": "Novo", "contatado": "Contatado", "agendado": "Demo agendada", "descartado": "Descartado"}

# Módulos extras (além de planos.SOLUCOES) mostrados no site.
SOLUCOES_EXTRAS = [
    {"icone": "bi-scissors", "titulo": "Bloco cirúrgico e ficha anestésica",
     "texto": "Equipe, avaliação pré-anestésica, monitoração com gráfico, tempos cirúrgicos, termo em PDF e relatório."},
    {"icone": "bi-people", "titulo": "Equipe e permissões por usuário",
     "texto": "Cada pessoa com o seu login. Recepção, veterinário, financeiro: cada um vê só a área que precisa."},
    {"icone": "bi-lightning-charge", "titulo": "Automações e lembretes sem custo extra",
     "texto": "Lembrete de vacina e retorno, aviso de consulta e relatórios prontos, sem pagar a mais por isso."},
]


def site_ativo():
    return (os.environ.get("SITE_VITRINE") or "").strip().lower() in ("1", "true", "sim", "on")


# ─── Banco ────────────────────────────────────────────────────────────────────
_PRONTO = False


def _init():
    global _PRONTO
    if _PRONTO:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.demo_requests (
                    id uuid primary key default gen_random_uuid(),
                    name text not null,
                    company text,
                    kind text,
                    city text,
                    state text,
                    whatsapp text,
                    email text,
                    best_time text,
                    message text,
                    consent_privacy boolean not null default false,
                    consent_text text not null,
                    consent_at timestamptz not null default now(),
                    marketing_opt_in boolean not null default false,
                    marketing_text text,
                    ip text,
                    user_agent text,
                    status text not null default 'novo',
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("create index if not exists idx_demo_requests_created on public.demo_requests (created_at desc)")
            cur.execute("create index if not exists idx_demo_requests_ip on public.demo_requests (ip, created_at)")
            cur.execute("alter table public.demo_requests enable row level security")
        conn.commit()
    _PRONTO = True


def _pedidos_recentes_do_ip(ip):
    _init()
    r = db._pg_fetchone("""select count(*) as n from public.demo_requests
                            where ip = %s and created_at > now() - interval '1 hour'""", (ip,))
    return int((r or {}).get("n") or 0)


def _gravar_pedido(d, ip, agente):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.demo_requests
                     (name, company, kind, city, state, whatsapp, email, best_time, message,
                      consent_privacy, consent_text, marketing_opt_in, marketing_text, ip, user_agent)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s, true, %s, %s, %s, %s, %s)
                   returning id, created_at""",
                (d["nome"], d["empresa"] or None, d["tipo"], d["cidade"] or None, d["uf"] or None,
                 d["celular"], d["email"] or None, d["periodo"] or None, d["mensagem"] or None,
                 TEXTO_CONSENTIMENTO, d["novidades"], TEXTO_NOVIDADES if d["novidades"] else None,
                 ip or None, (agente or "")[:300] or None),
            )
            linha = cur.fetchone()
        conn.commit()
    return linha


def listar_pedidos(limite=300):
    _init()
    return db._pg_fetchall("select * from public.demo_requests order by created_at desc limit %s", (limite,))


def mudar_status(pedido_id, status):
    if status not in STATUS or not db._uuid_or_none(pedido_id):
        raise ValueError("Status inválido.")
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.demo_requests set status = %s where id = %s::uuid", (status, pedido_id))
        conn.commit()


# ─── Aviso por e-mail (em segundo plano) ──────────────────────────────────────
def _avisar_atrator(d):
    from . import email_utils
    if not email_utils.email_configurado():
        log.warning("[SITE] SMTP não configurado: novo pedido de demonstração de %s (%s)", d["nome"], d["celular"])
        return
    linhas = [
        ("Nome", d["nome"]), ("Clínica/empresa", d["empresa"]), ("Tipo", NOME_TIPO.get(d["tipo"], d["tipo"])),
        ("Cidade/UF", " / ".join(x for x in (d["cidade"], d["uf"]) if x)), ("WhatsApp", d["celular"]),
        ("E-mail", d["email"]), ("Melhor horário", d["periodo"]), ("Mensagem", d["mensagem"]),
        ("Aceita novidades", "Sim" if d["novidades"] else "Não"),
    ]
    texto = "Novo pedido de demonstração do AtraVet\n\n" + "\n".join(f"{k}: {v or '-'}" for k, v in linhas)
    corpo = ("<div style=\"font-family:Segoe UI,Arial,sans-serif;max-width:520px;margin:0 auto;padding:24px;color:#0b0c0e\">"
             "<h1 style=\"font-size:20px;margin:0 0 16px\">Novo pedido de demonstração</h1>"
             "<table style=\"border-collapse:collapse;width:100%;font-size:14px\">"
             + "".join(f"<tr><td style=\"padding:6px 10px;color:#64748b;white-space:nowrap;vertical-align:top\">{html.escape(k)}</td>"
                       f"<td style=\"padding:6px 10px\">{html.escape(v or '-')}</td></tr>" for k, v in linhas)
             + "</table></div>")
    try:
        email_utils.enviar_email(EMAIL_AVISO_DEMO, f"Pedido de demonstração: {d['nome']}"
                                 + (f" ({d['empresa']})" if d["empresa"] else ""), corpo, texto)
    except Exception:
        log.exception("[SITE] falha ao enviar o aviso do pedido de demonstração")


def _avisar_em_segundo_plano(d):
    threading.Thread(target=_avisar_atrator, args=(dict(d),), daemon=True).start()


# ─── Formulário ───────────────────────────────────────────────────────────────
def _digitos(v):
    return re.sub(r"\D", "", v or "")


def _ler_form(f):
    d = {
        "nome": (f.get("nome") or "").strip()[:120],
        "empresa": (f.get("empresa") or "").strip()[:160],
        "tipo": (f.get("tipo") or "").strip(),
        "cidade": (f.get("cidade") or "").strip()[:100],
        "uf": (f.get("uf") or "").strip().upper()[:2],
        "celular": (f.get("celular") or "").strip()[:30],
        "email": (f.get("email") or "").strip()[:160],
        "periodo": (f.get("melhor_periodo") or "").strip()[:40],
        "mensagem": (f.get("mensagem") or "").strip()[:1500],
        "aceite": bool(f.get("aceite_privacidade")),
        "novidades": bool(f.get("aceite_novidades")),
    }
    erros = {}
    if len(d["nome"]) < 2:
        erros["nome"] = "Diga seu nome."
    if d["tipo"] not in NOME_TIPO:
        erros["tipo"] = "Escolha o tipo de atendimento."
    if d["uf"] and d["uf"] not in UFS:
        d["uf"] = ""
    if len(_digitos(d["celular"])) not in (10, 11, 12, 13):
        erros["celular"] = "Informe um WhatsApp com DDD."
    if d["email"] and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", d["email"]):
        erros["email"] = "Esse e-mail parece incompleto."
    if d["periodo"] not in PERIODOS:
        d["periodo"] = ""
        erros["periodo"] = "Escolha o melhor período para a gente falar com você."
    if not d["aceite"]:
        erros["aceite"] = "Para seguir, marque que concorda com a Política de Privacidade."
    return d, erros


def _ip():
    return (request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()


def _link_whats(d):
    partes = [f"Olá! Sou {d['nome']}"]
    if d.get("empresa"):
        partes.append(f"da {d['empresa']}")
    texto = " ".join(partes)
    if d.get("cidade"):
        texto += f", de {d['cidade']}" + (f"/{d['uf']}" if d.get("uf") else "")
    texto += f". Acabei de pedir uma demonstração do AtraVet ({NOME_TIPO.get(d.get('tipo'), 'clínica').lower()})."
    if d.get("periodo"):
        texto += f" Melhor horário: {d['periodo'].lower()}."
    return planos.link_whatsapp(texto)


def _contexto_site(**extra):
    vit = planos.vitrine()
    ctx = {
        "vit": vit,
        "solucoes_site": list(vit["solucoes"]) + SOLUCOES_EXTRAS,
        "TIPOS": TIPOS, "PERIODOS": PERIODOS, "UFS": UFS,
        "TEXTO_CONSENTIMENTO": TEXTO_CONSENTIMENTO, "TEXTO_NOVIDADES": TEXTO_NOVIDADES,
        "whats_geral": planos.link_whatsapp("Olá! Vim pelo site e quero conhecer o AtraVet."),
        "form": {}, "erros": {},
    }
    ctx.update(extra)
    return ctx


def pagina_inicial(**extra):
    """Renderiza a página inicial do site (chamada também pelo desvio de / em routes.py)."""
    return render_template("site_inicio.html", **_contexto_site(**extra))


def register_site_routes(app):

    @app.context_processor
    def injetar_site():
        return {
            "SITE": {
                "ativo": site_ativo(), "empresa": EMPRESA, "razao": EMPRESA_RAZAO, "cnpj": EMPRESA_CNPJ,
                "endereco": EMPRESA_ENDERECO, "cidade": EMPRESA_CIDADE, "produto": PRODUTO,
                "email": EMAIL_CONTATO, "whats_txt": WHATSAPP_TXT, "encarregado": ENCARREGADO_NOME,
                "email_dpo": EMAIL_DPO, "prazo": PRAZO_RESPOSTA_DIAS, "atualizada": POLITICA_ATUALIZADA,
                "prova_social": PROVA_SOCIAL, "ano": date.today().year,
            },
        }

    @app.route("/site")
    def site_inicio():
        if not site_ativo():
            abort(404)
        return pagina_inicial()

    @app.route("/demonstracao", methods=["GET", "POST"])
    def site_demo():
        if not site_ativo():
            abort(404)
        if request.method == "GET":
            return redirect(url_for("dashboard") + "#demo")

        # Anti-spam 1: campo escondido que só robô preenche. Finge que deu certo.
        if (request.form.get("website") or "").strip():
            log.info("[SITE] pedido de demonstração descartado (honeypot) ip=%s", _ip())
            session["demo_obrigado"] = {"nome": "", "link": planos.link_whatsapp("Olá! Quero conhecer o AtraVet.")}
            return redirect(url_for("site_demo_obrigado"))

        d, erros = _ler_form(request.form)
        if erros:
            return pagina_inicial(form=d, erros=erros, rolar_demo=True), 400

        ip = _ip()
        # Anti-spam 2: limite por IP.
        try:
            if _pedidos_recentes_do_ip(ip) >= LIMITE_POR_HORA:
                return pagina_inicial(form=d, rolar_demo=True,
                                      erros={"geral": "Recebemos vários pedidos deste endereço na última hora. "
                                                      "Fale com a gente direto pelo WhatsApp."}), 429
            _gravar_pedido(d, ip, request.headers.get("User-Agent"))
        except Exception:
            log.exception("[SITE] falha ao gravar o pedido de demonstração")
            return pagina_inicial(form=d, rolar_demo=True,
                                  erros={"geral": "Não conseguimos registrar agora. Tente de novo em instantes "
                                                  "ou fale com a gente pelo WhatsApp."}), 500

        _avisar_em_segundo_plano(d)
        # Post/Redirect/Get: recarregar a tela de obrigado não reenvia o pedido.
        session["demo_obrigado"] = {"nome": d["nome"], "link": _link_whats(d)}
        return redirect(url_for("site_demo_obrigado"))

    @app.route("/demonstracao/obrigado")
    def site_demo_obrigado():
        if not site_ativo():
            abort(404)
        ok = session.get("demo_obrigado")
        if not ok:
            return redirect(url_for("dashboard") + "#demo")
        return render_template("site_obrigado.html", **_contexto_site(d={"nome": ok.get("nome") or ""},
                                                                      link_whats=ok.get("link")))

    @app.route("/privacidade")
    def site_privacidade():
        return render_template("site_privacidade.html", **_contexto_site())

    # ─── Tela interna: pedidos de demonstração (só Administrador) ─────────────
    def _so_admin():
        from . import permissoes
        if not site_ativo():
            abort(404)
        if not (session.get("usuario") and permissoes.eh_admin() and permissoes.pode("ajustes")):
            return render_template("sem_acesso.html", area="ajustes", area_nome="Pedidos de demonstração"), 403
        return None

    @app.route("/demo/pedidos")
    def site_demo_pedidos():
        bloqueio = _so_admin()
        if bloqueio:
            return bloqueio
        try:
            pedidos = listar_pedidos()
        except Exception:
            log.exception("[SITE] falha ao listar pedidos de demonstração")
            pedidos = []
            flash("Não foi possível carregar os pedidos agora.", "danger")
        filtro = request.args.get("status") or ""
        contagem = {k: sum(1 for p in pedidos if p.get("status") == k) for k in STATUS}
        if filtro in STATUS:
            pedidos = [p for p in pedidos if p.get("status") == filtro]
        for p in pedidos:
            p["tipo_nome"] = NOME_TIPO.get(p.get("kind"), p.get("kind") or "")
            p["whats_link"] = ("https://wa.me/55" + _digitos(p.get("whatsapp"))[-11:]) if p.get("whatsapp") else ""
        return render_template("site_demo_pedidos.html", pedidos=pedidos, STATUS=STATUS,
                               filtro=filtro, contagem=contagem)

    @app.route("/demo/pedidos/<pedido_id>/status", methods=["POST"])
    def site_demo_status(pedido_id):
        bloqueio = _so_admin()
        if bloqueio:
            return bloqueio
        try:
            mudar_status(pedido_id, request.form.get("status") or "")
            flash("Pedido atualizado.", "success")
        except ValueError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("site_demo_pedidos", status=request.args.get("status") or None))
