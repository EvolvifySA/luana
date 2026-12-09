"""
webapp/planos.py — Vitrine da tela de entrada: soluções e planos do AtraVet.

Para mudar preço, texto ou plano, edite só este arquivo.
  * preco: número (ex.: 390) mostra "R$ 390/mês"; None mostra "Fale com a gente".
"""

from urllib.parse import quote

WHATSAPP_ATRATOR = "5583920037703"


def link_whatsapp(texto):
    return f"https://wa.me/{WHATSAPP_ATRATOR}?text={quote(texto)}"


SOLUCOES = [
    {"icone": "bi-calendar-week", "aba": "Agenda", "titulo": "Agenda que confirma sozinha",
     "texto": "Agendamentos do dia, confirmação pelo WhatsApp do tutor com um clique e controle de quem faltou.",
     "cta": "Quero ver a agenda"},
    {"icone": "bi-clipboard2-pulse", "aba": "Prontuário", "titulo": "Prontuário completo do pet",
     "texto": "Consultas, vacinas com aviso de dose atrasada, exames, receitas em PDF e anexos num lugar só.",
     "cta": "Quero ver o prontuário"},
    {"icone": "bi-phone", "aba": "Portal do tutor", "titulo": "O tutor acompanha pelo celular",
     "texto": "Vacinas, exames e receitas do pet no celular do tutor. Ele ainda pede consulta e coloca a foto do pet.",
     "cta": "Quero conhecer o portal"},
    {"icone": "bi-hospital", "aba": "Internamento", "titulo": "Internamento sem papel",
     "texto": "Boxes, mapa de execução com horário de cada medicação, soro com cronômetro e relatório em PDF.",
     "cta": "Quero ver o internamento"},
    {"icone": "bi-house-heart", "aba": "Hotelzinho", "titulo": "Hotel com diário em fotos",
     "texto": "Mapa das baias, reservas sem conflito, comida e remédio com horário e um diário que o tutor vê na hora.",
     "cta": "Quero conhecer o hotel"},
    {"icone": "bi-wallet2", "aba": "Financeiro", "titulo": "Lucro de verdade, não só faturamento",
     "texto": "Tickets, orçamentos e contas a pagar. O lucro do mês já sai descontando as despesas.",
     "cta": "Quero ver o financeiro"},
    {"icone": "bi-shop", "aba": "Pet shop", "titulo": "Pet shop no mesmo sistema",
     "texto": "Banho e tosa com aviso de pronto no WhatsApp, lojinha com caixa e estoque com validade e lote.",
     "cta": "Quero conhecer o pet shop"},
    {"icone": "bi-box-seam", "aba": "Estoque", "titulo": "Estoque que avisa antes de faltar",
     "texto": "Medicamentos e vacinas com lote, validade e estoque mínimo. A medicação do internamento já dá baixa.",
     "cta": "Quero ver o estoque"},
]

PLANOS = [
    # ── Veterinário domiciliar: enxuto, 1 usuário, sem estrutura de clínica ──
    {"nome": "Domiciliar", "para": "Veterinário que atende em casa", "preco": 197.00, "segmento": "domiciliar",
     "itens": ["Agenda de visitas com endereço e WhatsApp", "Pré-cadastro do tutor por link antes da visita",
               "Prontuário, vacinas e receitas em PDF", "Estoque com baixa automática", "Portal do tutor",
               "Financeiro com lucro do mês", "1 usuário"]},
    # ── Clínica: base com equipe; internamento/cirurgia, hotel e pet shop somam ──
    {"nome": "Clínica Essencial", "para": "Clínica que ainda não interna nem opera", "preco": 297.00, "segmento": "clinica",
     "itens": ["Tudo do Domiciliar", "Equipe e usuários com permissões", "Estoque com baixa automática",
               "Contas a pagar e fornecedores", "Até 3 usuários", "Cores e logo da sua clínica"]},
    {"nome": "Clínica Completa", "para": "Clínicas com equipe", "preco": 359.99, "destaque": True, "segmento": "clinica",
     "itens": ["Tudo do Clínica Essencial", "Internamento com mapa de execução",
               "Bloco cirúrgico e ficha anestésica", "Até 5 usuários"]},
    {"nome": "Clínica + Hotel", "para": "Clínica com hotelzinho", "preco": 459.99, "segmento": "clinica",
     "itens": ["Tudo do Clínica Completa", "Mapa das acomodações", "Reserva pelo portal do tutor",
               "Comida e remédio com horário", "Diário com fotos para o tutor", "Até 5 usuários"]},
    {"nome": "Clínica + Pet shop", "para": "Clínica com banho e tosa", "preco": 559.99, "segmento": "clinica",
     "itens": ["Tudo do Clínica Completa", "Banho e tosa com vagas por horário", "Agendamento de banho pelo portal",
               "Lojinha com caixa e vendas", "Até 5 usuários"]},
    {"nome": "Completo", "para": "Clínica, hotel e pet shop", "preco": 659.99, "segmento": "clinica",
     "itens": ["Tudo do Clínica + Hotel", "Tudo do Clínica + Pet shop", "Até 7 usuários",
               "Atendimento prioritário"]},
]

# Planos sem clínica (hotelzinho / pet shop que não atende): não aparecem no site.
# Financeiro completo (contas a pagar e a receber, fornecedores) vem junto.
PLANOS_SEM_CLINICA = [
    {"nome": "Só Hotel", "para": "Hotelzinho sem clínica", "preco": 249.99, "segmento": "sem_clinica",
     "itens": ["Clientes e pets", "Reservas e mapa das baias", "Diário com fotos para o tutor",
               "Financeiro completo: contas a pagar e a receber, fornecedores", "Estoque", "Portal do tutor",
               "Até 3 usuários"]},
    {"nome": "Só Pet shop", "para": "Pet shop sem clínica", "preco": 299.99, "segmento": "sem_clinica",
     "itens": ["Clientes e pets", "Banho e tosa e pacotes", "Loja com caixa",
               "Financeiro completo: contas a pagar e a receber, fornecedores", "Estoque", "Portal do tutor",
               "Até 3 usuários"]},
    {"nome": "Hotel + Pet shop", "para": "Hotel e pet shop sem clínica", "preco": 399.99, "segmento": "sem_clinica",
     "itens": ["Tudo do Só Hotel", "Tudo do Só Pet shop", "Até 5 usuários"]},
    {"nome": "Anestesista volante", "para": "Anestesista que atende em várias clínicas", "preco": 149.99, "segmento": "volante",
     "itens": ["Ficha anestésica no celular", "Calculadora de doses com a sua biblioteca",
               "Clínicas atendidas e quanto cada uma deve", "Extrato para cobrar a clínica",
               "Estoque do seu kit", "1 usuário"]},
]

# ── Preços: uso interno ─────────────────────────────────────────────────────
# Decisão (dez/2026): o preço NÃO aparece na tela de entrada; o cliente fala com
# a gente e recebe a proposta. Para mostrar, mude MOSTRAR_PRECOS para True.
MOSTRAR_PRECOS = False

# Módulos avulsos (somam na base; uso interno). Estoque já vem em todos os planos.
MODULOS_AVULSOS = {"internamento": 79.90, "cirurgia": 69.90, "hotel": 99.90, "petshop": 199.90}
USUARIO_EXTRA = 19.90          # por usuário acima do limite do plano
PACOTE_5_USUARIOS = 79.90      # +5 usuários

# Plano anual: paga 10 meses e usa 12 (2 meses grátis).
MESES_PAGOS_NO_ANUAL = 10

# Condição de fundador (primeiras clínicas): preço travado por 12 meses e
# implantação grátis, em troca de depoimento/case autorizado.
FUNDADORES_VAGAS = 3
IMPLANTACAO = 600   # valor normal da implantação + migração (uso interno)

INCLUSO_EM_TODOS = ("Implantação e migração dos seus dados feitas pela gente · sem fidelidade · "
                    "plano anual com 2 meses grátis")


def tabela_interna():
    """Tabela completa para uso interno (mensal, anual e por mês no anual)."""
    return [{"nome": p["nome"], "mensal": p["preco"], "anual": round(p["preco"] * MESES_PAGOS_NO_ANUAL, 2),
             "mes_no_anual": round(p["preco"] * MESES_PAGOS_NO_ANUAL / 12, 2),
             "segmento": p.get("segmento", "")} for p in PLANOS if p.get("preco")]


def vitrine():
    """Dados prontos para o template (com os links de WhatsApp)."""
    sol = [dict(s, link=link_whatsapp(f"Olá! Vim pela tela de entrada do AtraVet. {s['cta']}.")) for s in SOLUCOES]
    pla = []
    for p in PLANOS:
        preco = p.get("preco")
        pla.append(dict(p,
                        preco_txt=(f"R$ {preco:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") if (preco and MOSTRAR_PRECOS) else None),
                        link=link_whatsapp(f"Olá! Vim pela tela de entrada do AtraVet e quero saber mais sobre o plano {p['nome']}.")))
    return {"solucoes": sol, "planos": pla, "incluso": INCLUSO_EM_TODOS,
            "destaque_link": link_whatsapp("Olá! Quero conhecer o Portal do tutor do AtraVet.")}


# ═══ Plano contratado: o que cada clínica tem liberado ═══════════════════════
#
# PLANO no .env da clínica: domiciliar | clinica_base | clinica | clinica_hotel | clinica_petshop | completo
#                           | so_hotel | so_petshop | hotel_petshop (sem clínica) | anestesista (volante).
# Sem PLANO (instalações antigas): Clínica + os módulos ligados por MODULO_HOTEL / MODULO_PETSHOP.
#
# O que não está no plano continua no menu, com cadeado: abre a tela de upgrade
# em vez do módulo. Assim a clínica vê o que existe e pede para liberar.
#
# PLANO_DEMO=1 (só na clínica de teste): o gestor escolhe em Ajustes → Meu plano
# "ver como plano X", sem mudar nada no .env. Vale só para a sessão dele.

import os

MODULOS = {
    "clinica": {
        "nome": "Atendimento clínico", "icone": "bi-clipboard2-pulse", "plano": "clinica_base",
        "titulo": "Consultas, receitas e laudos",
        "texto": "Prontuário completo do pet: consulta com anamnese e exame físico, receitas em PDF e exames com laudo.",
        "itens": [("bi-clipboard2-pulse", "Consulta", "Anamnese, exame físico, diagnóstico e retorno, com PDF."),
                  ("bi-capsule", "Receitas", "Receita simples ou controlada, com modelos prontos da clínica."),
                  ("bi-file-earmark-medical", "Exames com laudo", "Laudo com valores de referência e PDF para o tutor."),
                  ("bi-shield-plus", "Vacinas com retorno", "Aviso de dose atrasada no painel e no portal do tutor.")]},
    "internamento": {
        "nome": "Internamento", "icone": "bi-hospital", "plano": "clinica",
        "titulo": "Internamento sem papel",
        "texto": "Boxes, prescrição com horário, mapa de execução da equipe, soro com cronômetro e relatório em PDF para o tutor.",
        "itens": [("bi-grid-3x3-gap", "Mapa de execução", "Cada medicação no horário certo, com quem aplicou e atraso destacado."),
                  ("bi-droplet", "Fluidoterapia", "Taxa, volume e cronômetro do soro, sem conta de cabeça."),
                  ("bi-file-earmark-pdf", "Relatório em PDF", "Tudo o que aconteceu no internamento, pronto para imprimir ou mandar."),
                  ("bi-box-seam", "Baixa no estoque", "A medicação aplicada já sai do estoque da clínica.")]},
    "cirurgia": {
        "nome": "Bloco cirúrgico", "icone": "bi-scissors", "plano": "clinica",
        "titulo": "Bloco cirúrgico completo",
        "texto": "Da avaliação pré-anestésica à alta: equipe, anestesia, monitoração, tempos cirúrgicos, termo e relatório.",
        "itens": [("bi-people", "Equipe e procedimento", "Quem operou, quem anestesiou, CRMV e o que foi feito."),
                  ("bi-heart-pulse", "Monitoração", "FC, FR, SpO2, pressão e temperatura com gráfico e alerta fora da faixa."),
                  ("bi-pen", "Termo de autorização", "Gerado em PDF, assinado e anexado na ficha."),
                  ("bi-receipt", "Ticket automático", "Cirurgia e materiais usados viram cobrança sem digitar de novo.")]},
    "estoque": {
        "nome": "Estoque da clínica", "icone": "bi-box-seam", "plano": "domiciliar",
        "titulo": "Estoque que avisa antes de faltar",
        "texto": "Medicamentos e vacinas com lote, validade e estoque mínimo. O que sai no ticket, na consulta e na vacina já dá baixa.",
        "itens": [("bi-eyedropper", "Baixa por ml ou dose", "Usou 2,5 ml de dipirona? O frasco já desconta."),
                  ("bi-exclamation-triangle", "Aviso de reposição", "Veja o que está acabando antes de faltar."),
                  ("bi-calendar-x", "Validade e lote", "Alerta do que vence nos próximos 30 dias."),
                  ("bi-clock-history", "Histórico", "De onde saiu cada baixa, com link para o atendimento.")]},
    "hotel": {
        "nome": "Hotelzinho", "icone": "bi-house-heart", "plano": "clinica_hotel",
        "titulo": "Hotel com diário para o tutor",
        "texto": "Mapa das baias, reservas sem conflito, comida e remédio com horário e um diário que o tutor acompanha pelo celular.",
        "itens": [("bi-grid", "Mapa das acomodações", "Quem está em cada baia e quem chega hoje."),
                  ("bi-alarm", "Rotina com horário", "Comida e medicação no mesmo estilo do internamento."),
                  ("bi-phone", "Reserva pelo portal", "O tutor pede a hospedagem e você aprova."),
                  ("bi-receipt", "Check-out com ticket", "As diárias viram cobrança na saída.")]},
    "petshop": {
        "nome": "Acesso Pet (pet shop)", "icone": "bi-shop", "plano": "clinica_petshop",
        "titulo": "Pet shop no mesmo sistema",
        "texto": "Banho e tosa com vagas por horário, lojinha com caixa e estoque próprio, com os mesmos clientes e pets da clínica.",
        "itens": [("bi-droplet-half", "Banho e tosa", "Agenda do dia, status até a entrega e aviso de pronto no WhatsApp."),
                  ("bi-calendar2-week", "Vagas pelo portal", "O tutor vê o horário livre e agenda sozinho."),
                  ("bi-cart3", "Loja com caixa", "Carrinho, desconto, troco e comprovante. O estoque baixa sozinho."),
                  ("bi-graph-up-arrow", "Vendas do mês", "Faturamento, ticket médio e produtos mais vendidos.")]},
}

# Estoque (com baixa automática) vem em todos os planos.
_CLINICA = {"clinica", "internamento", "cirurgia", "estoque"}
PLANOS_MODULOS = {
    "domiciliar":      {"nome": "Domiciliar", "modulos": {"clinica", "estoque"}},
    "clinica_base":    {"nome": "Clínica Essencial", "modulos": {"clinica", "estoque"}},
    "clinica":         {"nome": "Clínica Completa", "modulos": set(_CLINICA)},
    "clinica_hotel":   {"nome": "Clínica + Hotel", "modulos": _CLINICA | {"hotel"}},
    "clinica_petshop": {"nome": "Clínica + Pet shop", "modulos": _CLINICA | {"petshop"}},
    "completo":        {"nome": "Completo", "modulos": set(MODULOS)},
    # Sem clínica: o atendimento clínico (consulta, receita, laudo) fica com cadeado.
    "so_hotel":        {"nome": "Só Hotel", "modulos": {"estoque", "hotel"}},
    "so_petshop":      {"nome": "Só Pet shop", "modulos": {"estoque", "petshop"}},
    "hotel_petshop":   {"nome": "Hotel + Pet shop", "modulos": {"estoque", "hotel", "petshop"}},
    # Anestesista volante: trabalha sozinho e atende em várias clínicas (ficha anestésica,
    # calculadora de doses, clínicas atendidas e o estoque do kit dele).
    "anestesista":     {"nome": "Anestesista volante", "modulos": {"cirurgia", "estoque"}},
}

# Endpoint (prefixo) → módulo. Tela de um módulo fora do plano vira a tela de upgrade.
ENDPOINTS_MODULO = [
    # Atendimento clínico. Vacinas, pesagens e anotações (novo_registro) ficam livres:
    # o hotel também precisa registrar a carteira de vacina do pet.
    ("nova_consulta", "clinica"), ("editar_consulta", "clinica"), ("ver_consulta", "clinica"),
    ("consulta_pdf", "clinica"), ("nova_receita", "clinica"), ("editar_receita", "clinica"),
    ("ver_receita", "clinica"), ("receita_pdf", "clinica"), ("receitas_personalizadas", "clinica"),
    ("apagar_receita_personalizada", "clinica"), ("laudo", "clinica"),
    ("nova_requisicao", "clinica"), ("requisicao", "clinica"),
    ("internamento", "internamento"),
    ("cirurgia", "cirurgia"),
    ("anestesia", "cirurgia"),
    ("doses", "cirurgia"),                  # calculadora de doses
    ("clinicas_atendidas", "cirurgia"),     # anestesista volante
    ("estoque", "estoque"),
    ("hotel", "hotel"),
    ("portal_hotel", "hotel"),
    ("creche", "hotel"),
    ("portal_creche", "hotel"),
    ("portal_loja", "petshop"),
    ("petshop_", "petshop"),
    ("portal_banho", "petshop"),
    ("portal_petshop", "petshop"),
]


def _ligado(chave):
    return (os.environ.get(chave) or "").strip().lower() in ("1", "true", "sim", "on")


def plano_contratado():
    p = (os.environ.get("PLANO") or "").strip().lower()
    if p in PLANOS_MODULOS:
        return p
    hotel, pet = _ligado("MODULO_HOTEL"), _ligado("MODULO_PETSHOP")
    return "completo" if hotel and pet else "clinica_hotel" if hotel else "clinica_petshop" if pet else "clinica"


def modo_demo():
    return _ligado("PLANO_DEMO")


def plano_atual():
    """Plano em vigor nesta tela (na clínica de teste pode ser o 'ver como')."""
    if modo_demo():
        try:
            from flask import has_request_context, session
            if has_request_context():
                p = session.get("plano_ver")
                if p in PLANOS_MODULOS:
                    return p
        except Exception:
            pass
    return plano_contratado()


def modulos_extras():
    """Módulos avulsos contratados além do plano: MODULOS_EXTRAS=hotel,cirurgia no .env."""
    return {m.strip().lower() for m in (os.environ.get("MODULOS_EXTRAS") or "").split(",") if m.strip()} & set(MODULOS)


def liberado(modulo):
    atual = plano_atual()
    if modulo in PLANOS_MODULOS[atual]["modulos"]:
        return True
    # Avulsos valem no plano contratado (no "ver como" outro plano, mostra o plano puro).
    return atual == plano_contratado() and modulo in modulos_extras()


# Telas que valem com qualquer um destes módulos (táxi dog: hotel ou pet shop).
_QUALQUER_MODULO = [("taxi", ("petshop", "hotel")), ("portal_taxi", ("petshop", "hotel"))]


def modulo_do_endpoint(ep):
    ep = ep or ""
    if ep in ("petshop_upgrade",):
        return None
    for prefixo, mods in _QUALQUER_MODULO:
        if ep.startswith(prefixo):
            return next((m for m in mods if liberado(m)), mods[0])
    for prefixo, mod in ENDPOINTS_MODULO:
        if ep.startswith(prefixo):
            return mod
    return None


def plano_minimo(modulo):
    chave = MODULOS[modulo]["plano"]
    return {"chave": chave, "nome": PLANOS_MODULOS[chave]["nome"]}


def resumo_planos():
    """Para a tela Meu plano: cada plano com o que libera (sem preço)."""
    out = []
    for chave, p in PLANOS_MODULOS.items():
        cartao = next((x for x in PLANOS + PLANOS_SEM_CLINICA if x["nome"] == p["nome"]), {})
        out.append({"chave": chave, "nome": p["nome"], "para": cartao.get("para", ""),
                    "itens": cartao.get("itens", []), "modulos": p["modulos"]})
    return out


# ═══ Usuários por plano ══════════════════════════════════════════════════════
#
# Quantos usuários ATIVOS (login da equipe) cada plano permite. None = ilimitado.
# USUARIOS_MAX no .env da clínica sobrepõe (ex.: clínica que contratou 5).
# USUARIOS_MAX=0 ou "ilimitado" libera sem limite.

LIMITE_USUARIOS = {
    "domiciliar": 1,
    "clinica_base": 3,
    "clinica": 5,
    "clinica_hotel": 5,
    "clinica_petshop": 5,
    "completo": 7,
    "so_hotel": 3,
    "so_petshop": 3,
    "hotel_petshop": 5,
    "anestesista": 1,
}


def limite_usuarios():
    bruto = (os.environ.get("USUARIOS_MAX") or "").strip().lower()
    if bruto:
        if bruto in ("0", "ilimitado", "sem limite", "livre"):
            return None
        try:
            n = int(bruto)
            if n > 0:
                return n
        except ValueError:
            pass
    base = LIMITE_USUARIOS.get(plano_atual())
    # Usuários extras contratados (R$ 19,90 cada ou pacote de +5): USUARIOS_EXTRAS=5
    try:
        extras = max(0, int((os.environ.get("USUARIOS_EXTRAS") or "0").strip()))
    except ValueError:
        extras = 0
    return base + extras if base else base


def link_mais_usuarios(clinica=""):
    limite = limite_usuarios()
    plano = PLANOS_MODULOS[plano_atual()]["nome"]
    return link_whatsapp(f"Olá! Sou da {clinica or 'minha clínica'} e quero liberar mais usuários no AtraVet "
                         f"(hoje: plano {plano}, até {limite} usuário(s)).")
