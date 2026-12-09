"""
webapp — Aplicação Flask do Evolvify (Sistema Vet).

Cria a aplicação via factory create_app(). Lê dados locais (CSV + SQLite)
e não faz nenhuma requisição externa.
"""

import re

from flask import Flask, session
import config


def _data_br(valor):
    """Converte 'AAAA-MM-DD' (ISO, o que vem do banco/input date) pra 'DD/MM/AAAA'.

    Datas que já estiverem em outro formato (ou vazias) passam direto —
    isso só existe pra exibição, nunca pra alimentar um <input type="date">.
    """
    if not valor:
        return valor
    texto = str(valor)
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", texto)
    if m:
        ano, mes, dia = m.groups()
        return f"{dia}/{mes}/{ano}"
    return texto


def _digitos(v):
    return re.sub(r"\D", "", str(v or ""))


def _cpf_fmt(valor):
    """70967566479 → 709.675.664-79 (CNPJ com 14 dígitos); o resto passa como veio."""
    d = _digitos(valor)
    if len(d) == 11:
        return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"
    if len(d) == 14:
        return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"
    return valor


def _fone_fmt(valor):
    """83996666285 → (83) 99666-6285; 8332221100 → (83) 3222-1100."""
    d = _digitos(valor)
    if len(d) in (12, 13) and d.startswith("55"):
        d = d[2:]
    if len(d) == 11:
        return f"({d[:2]}) {d[2:7]}-{d[7:]}"
    if len(d) == 10:
        return f"({d[:2]}) {d[2:6]}-{d[6:]}"
    return valor


def create_app():
    app = Flask(__name__)  # usa webapp/templates e webapp/static
    app.secret_key = config.SECRET_KEY
    app.config["SESSION_COOKIE_NAME"] = config.SESSAO_COOKIE
    app.jinja_env.filters["data_br"] = _data_br
    app.jinja_env.filters["cpf"] = _cpf_fmt
    app.jinja_env.filters["fone"] = _fone_fmt

    # Atrás do proxy da hospedagem, para os links públicos saírem com https e o domínio certo.
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)

    # Branding disponível em todos os templates
    @app.context_processor
    def injetar_branding():
        return {
            "APP_NOME":  config.APP_NOME,
            "APP_MARCA": config.APP_MARCA,
            "usuario_logado": session.get("usuario"),
        }

    from . import db
    db.init_app(app)

    from .routes import register_routes
    register_routes(app)

    # Site público do AtraVet (vitrine) e Política de Privacidade.
    from .site_vitrine import register_site_routes
    register_site_routes(app)

    from .portal_routes import register_portal_routes
    register_portal_routes(app)

    from .aparencia_routes import register_aparencia_routes
    register_aparencia_routes(app)

    # Módulos sempre registrados; o que não está no plano abre a tela de upgrade (webapp/planos.py).
    from .hotel_routes import register_hotel_routes
    register_hotel_routes(app)
    from .portal_hotel_routes import register_portal_hotel_routes
    register_portal_hotel_routes(app)

    from .gestao_routes import register_gestao_routes
    from .routes import _periodo_request
    register_gestao_routes(app, _periodo_request)

    from .petshop_routes import register_petshop_routes
    register_petshop_routes(app, _periodo_request)
    from .portal_petshop_routes import register_portal_petshop_routes
    register_portal_petshop_routes(app)
    # Pacotes de banho e tosa (webapp/pacotes_db.py).
    from .pacotes_routes import register_pacotes_routes
    register_pacotes_routes(app)

    # Ajustes no que já foi lançado: retorno feito, vacina, óbito, remarcar agendamento.
    from .lancamentos import register_lancamentos_routes
    register_lancamentos_routes(app)

    # Link do anestesista: preencher a ficha anestésica pelo celular, sem login.
    from .anestesia_link import register_anestesia_link_routes
    register_anestesia_link_routes(app)

    # Calculadora de proposta (só na base da Atrator, PLANO_DEMO=1).
    from .calculadora_precos import register_calculadora_routes
    register_calculadora_routes(app)

    # Pet shop / CRM: táxi dog, creche, fidelidade, mala direta, loja no portal, central de relatórios.
    from .taxi_dog import register_taxi_routes
    from .creche import register_creche_routes
    from .fidelidade import register_fidelidade_routes
    from .campanhas import register_campanhas_routes
    from .loja_portal import register_loja_routes
    from .relatorios_central import register_relatorios_routes
    register_taxi_routes(app)
    register_creche_routes(app)
    register_fidelidade_routes(app)
    register_campanhas_routes(app)
    register_loja_routes(app)
    register_relatorios_routes(app)

    # Anestesia: calculadora de doses (biblioteca) e clínicas atendidas (anestesista volante).
    from .requisicoes import register_requisicoes_routes
    register_requisicoes_routes(app)
    from .tecnicas_cirurgicas import register_tecnicas_routes
    register_tecnicas_routes(app)
    from .doses import register_doses_routes
    from .clinicas_atendidas import register_clinicas_atendidas_routes
    register_doses_routes(app)
    register_clinicas_atendidas_routes(app)

    # App instalável (PWA) e verificação da Play Store.
    from .pwa import register_pwa_routes
    register_pwa_routes(app)

    # Link único para todas as clínicas: o login (e-mail) decide em qual clínica a pessoa entra.
    from .multi_clinica import register_multi_clinica_routes
    register_multi_clinica_routes(app)

    @app.context_processor
    def _recursos_portal_ctx():
        from flask import request as _rq
        if not (_rq.endpoint or "").startswith("portal_"):
            return {}
        from .extras_comum import recurso_no_portal
        return {"recurso_portal": recurso_no_portal}
    from .internacao_routes import register_internacao_routes
    register_internacao_routes(app)
    from .cirurgia_routes import register_cirurgia_routes
    register_cirurgia_routes(app)
    from .anestesia_routes import register_anestesia_routes
    register_anestesia_routes(app)

    # Laudo de exame escrito no sistema (webapp/laudos.py) e perdas/baixas do estoque.
    from .laudos_routes import register_laudos_routes
    register_laudos_routes(app)
    from .estoque_perdas_routes import register_estoque_perdas_routes
    register_estoque_perdas_routes(app)

    from .assistente_routes import register_assistente_routes
    register_assistente_routes(app)

    from .automacoes_routes import register_automacoes_routes
    register_automacoes_routes(app)

    # Equipe (profissionais) e Usuários e permissões.
    from .equipe_routes import register_equipe_routes
    register_equipe_routes(app)
    from .usuarios_routes import register_usuarios_routes
    register_usuarios_routes(app)
    # Comissões dos profissionais (Administração → Comissões) e "Minha comissão".
    from .comissoes_routes import register_comissoes_routes
    register_comissoes_routes(app)
    # Trava por perfil (webapp/permissoes.py): roda depois do exigir_login de routes.py.
    from .permissoes import register_permissoes
    register_permissoes(app)

    # Por último: o plano da clínica decide o que fica liberado (webapp/planos.py).
    from .planos_routes import register_planos_routes
    register_planos_routes(app)

    return app