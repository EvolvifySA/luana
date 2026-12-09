"""
webapp/permissoes.py — Quem pode entrar em cada área do AtraVet.

Um só lugar para:
  * AREAS   — as áreas do sistema (o que aparece nas caixinhas da tela de usuários);
  * PERFIS  — perfis prontos (Administrador, Veterinário(a), Recepção…) com as áreas de cada um;
  * qual endpoint pertence a qual área (lista exata + prefixos, igual à trava do plano);
  * a trava (before_request) e o `pode('area')` usado no menu do base.html.

Usuário sem a área → tela "Você não tem acesso a esta área" (não é a tela de upgrade do plano).
As permissões são relidas do banco a cada request (uma consulta pela chave primária), então
mudar o perfil de alguém vale na hora, sem novo login. Usuário desativado cai fora da sessão.
"""

import logging
import time

from flask import flash, g, redirect, render_template, request, session, url_for

log = logging.getLogger(__name__)

# ─── Áreas ────────────────────────────────────────────────────────────────────
AREAS = [
    {"chave": "recepcao", "nome": "Recepção", "icone": "bi-calendar-week",
     "texto": "Agenda, clientes e pets, pré-cadastro por link e equipe"},
    {"chave": "atendimento", "nome": "Atendimento", "icone": "bi-clipboard2-pulse",
     "texto": "Consulta, receita, ticket e orçamento"},
    {"chave": "internamento", "nome": "Internamento", "icone": "bi-hospital",
     "texto": "Internações, prescrição e mapa de execução"},
    {"chave": "cirurgia", "nome": "Bloco cirúrgico e anestesia", "icone": "bi-scissors",
     "texto": "Cirurgias, ficha anestésica, termo e relatório"},
    {"chave": "hotel", "nome": "Hotel", "icone": "bi-house-heart",
     "texto": "Reservas, estadias e diário do hotel"},
    {"chave": "petshop", "nome": "Pet shop", "icone": "bi-shop",
     "texto": "Banho e tosa, loja, vendas e estoque do pet shop"},
    {"chave": "estoque", "nome": "Estoque da clínica", "icone": "bi-box-seam",
     "texto": "Medicamentos, vacinas e materiais"},
    {"chave": "financeiro", "nome": "Financeiro", "icone": "bi-wallet2",
     "texto": "Financeiro, contas a pagar, relatórios e assistente"},
    {"chave": "ajustes", "nome": "Ajustes", "icone": "bi-sliders",
     "texto": "Aparência, portal do tutor, automações e plano"},
    {"chave": "editar_lancados", "nome": "Editar lançamentos", "icone": "bi-pencil-square",
     "texto": "Editar orçamentos já feitos e vacinas já registradas (Administrador sempre pode)"},
]
CHAVES_AREAS = [a["chave"] for a in AREAS]
NOME_AREA = {a["chave"]: a["nome"] for a in AREAS}

# ─── Perfis prontos ───────────────────────────────────────────────────────────
# "admin" tem tudo e é o único que mexe em Usuários e permissões.
PERFIS = {
    "admin":       {"nome": "Administrador", "icone": "bi-shield-lock",
                    "areas": list(CHAVES_AREAS)},
    "veterinario": {"nome": "Veterinário(a)", "icone": "bi-heart-pulse",
                    "areas": ["recepcao", "atendimento", "internamento", "cirurgia", "hotel", "estoque"]},
    "recepcao":    {"nome": "Recepção", "icone": "bi-person-badge",
                    "areas": ["recepcao", "hotel", "petshop"]},
    "cirurgiao":   {"nome": "Cirurgião(ã)", "icone": "bi-scissors",
                    "areas": ["recepcao", "atendimento", "internamento", "cirurgia", "estoque"]},
    "anestesista": {"nome": "Anestesista", "icone": "bi-lungs",
                    "areas": ["recepcao", "atendimento", "internamento", "cirurgia", "estoque"]},
    "auxiliar":    {"nome": "Auxiliar", "icone": "bi-bandaid",
                    "areas": ["recepcao", "internamento", "cirurgia", "hotel", "estoque"]},
    "financeiro":  {"nome": "Financeiro", "icone": "bi-cash-coin",
                    "areas": ["recepcao", "financeiro", "estoque"]},
    "petshop":     {"nome": "Pet shop / Tosa", "icone": "bi-droplet-half",
                    "areas": ["recepcao", "petshop"]},
}
PERFIL_PADRAO = "admin"     # usuários antigos (sem perfil gravado) viram Administrador

# ─── Endpoint → área ──────────────────────────────────────────────────────────
ADMIN = "__admin__"         # só perfil Administrador

ENDPOINTS_AREA = {
    "recepcao": {
        "agendamentos", "agendamento_apagar", "agendamento_status", "novo_agendamento",
        "clientes", "cliente", "novo_cliente", "editar_cliente", "apagar_cliente",
        "novo_animal", "editar_animal", "apagar_animal",
        "cliente_anexar", "cliente_anexo_acao", "cliente_foto_pet",
        "cliente_portal", "cliente_portal_convite",
        "pre_cadastros", "confirmar_pre_cadastro", "apagar_pre_cadastro", "retorno_recusado",
        "retorno_feito", "animal_obito", "agendamento_editar",
    },
    "editar_lancados": {"vacina_editar", "vacina_apagar"},
    "atendimento": {
        "nova_consulta", "editar_consulta", "ver_consulta", "consulta_pdf", "novo_registro",
        "nova_receita", "editar_receita", "ver_receita", "receita_pdf",
        "receitas_personalizadas", "nova_receita_personalizada",
        "editar_receita_personalizada", "apagar_receita_personalizada",
        "novo_ticket", "ver_ticket", "editar_ticket", "ticket_pdf", "ticket_status", "apagar_ticket",
        "novo_orcamento", "nova_requisicao",
    },
    "financeiro": {"financeiro", "assistente_tela", "assistente_perguntar"},
    "ajustes": {"config_aparencia", "config_portal", "config_portal_teste_email", "meu_plano", "plano_ver",
                "plano_calculadora", "plano_calculadora_tabela"},
}
_EXATOS = {ep: area for area, eps in ENDPOINTS_AREA.items() for ep in eps}

# Prefixo do endpoint → área (vale para telas novas desses módulos sem mexer aqui).
PREFIXOS_AREA = [
    ("internamento", "internamento"),
    ("cirurgia", "cirurgia"),
    ("anestesia", "cirurgia"),
    ("doses", "cirurgia"),           # calculadora de doses (webapp/doses.py)
    ("clinicas_atendidas", "cirurgia"),
    ("laudo", "atendimento"),        # laudo de exame (webapp/laudos_routes.py)
    ("requisicao", "atendimento"),   # requisição e encaminhamento (webapp/requisicoes.py)
    ("estoque", "estoque"),
    ("hotel", "hotel"),
    ("petshop_", "petshop"),
    ("conta_", "financeiro"),        # contas a pagar (o "conta" sozinho é Minha conta)
    ("financeiro_", "financeiro"),
    ("fornecedor", "financeiro"),
    ("relatorio", "financeiro"),
    ("comiss", "financeiro"),        # comissões (relatório, regras, fechamento)
    ("automac", "ajustes"),
    ("equipe", "recepcao"),
    ("taxi", "recepcao"),            # táxi dog (webapp/taxi_dog.py)
    ("creche", "hotel"),             # creche (webapp/creche.py)
    ("fidelidade", "recepcao"),      # programa de fidelidade
    ("campanha", "recepcao"),        # mala direta
    ("usuario", ADMIN),
]

# Sempre liberados para quem está logado.
LIVRES = {
    "dashboard", "conta", "logout", "plano_upgrade", "petshop_upgrade", "ver_pdf",
    "atividades_tela", "atividade_abrir", "atividades_marcar_lidas",
    "sem_acesso", "equipe_lista_json", "static", "marca_arquivo",
    # Cada profissional vê só a própria comissão (a rota filtra pelo login).
    "minha_comissao", "minha_comissao_imprimir",
}

# /atendimento?acao=X é a porta de entrada de vários fluxos.
ACAO_AREA = {"agendamento": "recepcao", "banho": "petshop", "hotel": "hotel",
             "internamento": "internamento", "cirurgia": "cirurgia"}


def area_do_endpoint(ep, args=None):
    """Área exigida pelo endpoint (None = livre para quem está logado)."""
    ep = ep or ""
    if ep in LIVRES:
        return None
    if ep == "atendimento":
        acao = ((args or {}).get("acao") or "").strip()
        return ACAO_AREA.get(acao, "atendimento")
    if ep in _EXATOS:
        return _EXATOS[ep]
    for prefixo, area in PREFIXOS_AREA:
        if ep.startswith(prefixo):
            return area
    return None


# ─── Perfil / permissões de um usuário ────────────────────────────────────────
def lista_perfis(valor):
    """Uma pessoa pode ter várias funções: "veterinario,cirurgiao,admin" (ou lista) → lista válida.
    Vazio (usuários antigos) = Administrador."""
    if isinstance(valor, str):
        valor = valor.split(",")
    perfis = []
    for p in valor or []:
        p = (p or "").strip()
        if p in PERFIS and p not in perfis:
            perfis.append(p)
    return perfis or [PERFIL_PADRAO]


def perfil_valido(perfil):
    """Perfil principal (para ícone/cor): Administrador se tiver, senão o primeiro."""
    perfis = lista_perfis(perfil)
    return "admin" if "admin" in perfis else perfis[0]


def nome_perfis(perfis):
    perfis = lista_perfis(perfis)
    if "admin" in perfis:      # Administrador primeiro
        perfis = ["admin"] + [p for p in perfis if p != "admin"]
    return " + ".join(PERFIS[p]["nome"] for p in perfis)


def areas_padrao(perfis):
    """Soma das áreas de todas as funções da pessoa."""
    perfis = lista_perfis(perfis)
    if "admin" in perfis:
        return list(CHAVES_AREAS)
    juntas = set()
    for p in perfis:
        juntas.update(PERFIS[p]["areas"])
    return [a for a in CHAVES_AREAS if a in juntas]


def areas_do_usuario(perfil, permissoes=None):
    """Áreas liberadas: admin tem tudo; os outros usam o ajuste fino gravado, ou a soma das funções."""
    perfis = lista_perfis(perfil)
    if "admin" in perfis:
        return list(CHAVES_AREAS)
    if isinstance(permissoes, (list, tuple)):
        return [a for a in CHAVES_AREAS if a in permissoes]
    return areas_padrao(perfis)


def _usuario_sessao():
    return session.get("usuario") or {}


def eh_admin():
    return _usuario_sessao().get("perfil", PERFIL_PADRAO) == "admin"


def pode(area):
    """Para templates e rotas: o usuário logado pode entrar nesta área?"""
    if not area:
        return True
    u = _usuario_sessao()
    if not u:
        return False
    if u.get("perfil", PERFIL_PADRAO) == "admin":
        return True
    if area == ADMIN:
        return False
    areas = u.get("areas")
    if areas is None:                    # sessão antiga, antes desta regra
        return True
    return area in areas


def preencher_sessao(usuario, linha):
    """Coloca perfil e áreas no dict da sessão a partir da linha de public.users."""
    bruto = linha.get("profile") if linha else None
    usuario["perfis"] = lista_perfis(bruto)
    usuario["perfil"] = perfil_valido(bruto)           # "admin" se a pessoa também é administradora
    usuario["perfil_nome"] = nome_perfis(bruto)
    usuario["areas"] = areas_do_usuario(bruto, (linha or {}).get("permissions"))
    return usuario


# ─── Registro no app ──────────────────────────────────────────────────────────
def register_permissoes(app):
    from . import usuarios_db

    @app.context_processor
    def injetar_permissoes():
        return {"pode": pode, "eh_admin": eh_admin(), "PERFIS": PERFIS, "AREAS": AREAS}

    @app.before_request
    def travar_por_permissao():
        ep = request.endpoint or ""
        # Públicos e portal do tutor: quem cuida é o exigir_login (routes.py).
        from .routes import ENDPOINTS_PUBLICOS
        if ep in ENDPOINTS_PUBLICOS or ep.startswith("portal_") or not ep:
            return None
        u = session.get("usuario")
        if not u:
            return None

        # Relê perfil/áreas do banco (barato: 1 linha pela chave). Mudança vale sem novo login.
        try:
            linha = usuarios_db.linha_permissoes(u.get("id"))
        except Exception:
            log.exception("permissões: falha ao reler o usuário; mantendo o que está na sessão")
            linha = False
        if linha is None or (linha and not linha.get("active", True)):
            session.clear()
            flash("Seu acesso foi desativado. Fale com o administrador da clínica.", "warning")
            return redirect(url_for("login"))
        if linha:
            antes = (u.get("perfil"), u.get("areas"))
            preencher_sessao(u, linha)
            if (u.get("perfil"), u.get("areas")) != antes:
                session["usuario"] = u
                session.modified = True

        area = area_do_endpoint(ep, request.args)
        if pode(area):
            return None
        g.area_negada = area
        if request.method != "GET":
            return redirect(url_for("sem_acesso", area=area))
        return render_template("sem_acesso.html", area=area,
                               area_nome=("Usuários e permissões" if area == ADMIN
                                          else NOME_AREA.get(area, area))), 403

    @app.route("/sem-acesso")
    def sem_acesso():
        area = request.args.get("area") or ""
        return render_template("sem_acesso.html", area=area,
                               area_nome=("Usuários e permissões" if area == ADMIN
                                          else NOME_AREA.get(area, ""))), 403
