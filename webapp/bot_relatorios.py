"""
webapp/bot_relatorios.py — Bot de relatórios pré-programado (SEM IA, custo zero).

Entende a pergunta por palavras-chave, descobre o período e chama as consultas de
leitura de webapp/assistente.py (as "ferramentas"). A resposta sai em markdown
com textos prontos e tabelas. Nada é enviado para serviços externos.

    responder("quanto faturei em novembro?")
    -> {"ok": True, "resposta": "...markdown...", "ferramentas": [...]}
"""

import calendar
import json
import re
import unicodedata
from datetime import date, timedelta

from . import assistente

MESES = ["janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho",
         "agosto", "setembro", "outubro", "novembro", "dezembro"]

# Botões prontos da tela (sempre funcionam)
SUGESTOES = [
    "Quanto faturei este mês?",
    "Qual meu lucro este mês?",
    "Quanto faturei no mês passado?",
    "Atendimentos desta semana",
    "Vacinas atrasadas",
    "Melhores clientes do ano",
    "Serviços mais vendidos nos últimos 3 meses",
    "Estoque acabando ou vencendo",
    "Compare outubro e novembro",
]


def sugestoes():
    lista = list(SUGESTOES)
    if assistente.hotel_ligado():
        lista.insert(6, "Ocupação do hotel")
    if assistente.petshop_ligado():
        lista.append("Vendas do pet shop este mês")
    return lista


# ─── Entender a pergunta ─────────────────────────────────────────────────────

def _norm(txt):
    t = unicodedata.normalize("NFKD", (txt or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def _fim_mes(d):
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


def _mes(ano, mes):
    ini = date(ano, mes, 1)
    return ini, min(_fim_mes(ini), date.today()) if (ano, mes) == (date.today().year, date.today().month) else _fim_mes(ini)


def periodos(texto):
    """Lista de (inicio, fim, rotulo) encontrados no texto. Vazia = nenhum citado."""
    t, hoje = _norm(texto), date.today()
    achados = []
    ano_txt = re.search(r"\b(20\d\d)\b", t)
    ano = int(ano_txt.group(1)) if ano_txt else None

    for i, nome in enumerate(MESES, start=1):
        if re.search(r"\b" + nome + r"\b", t):
            a = ano or (hoje.year if i <= hoje.month else hoje.year - 1)
            ini, fim = _mes(a, i)
            achados.append((ini, fim, f"{nome.capitalize().replace('Marco', 'Março')}/{a}"))
    if achados:
        return achados

    m = re.search(r"ultim[oa]s?\s+(\d{1,3})\s+(dia|dias|semana|semanas|mes|meses)", t)
    if m:
        n, u = int(m.group(1)), m.group(2)
        if u.startswith("dia"):
            ini = hoje - timedelta(days=n - 1)
        elif u.startswith("semana"):
            ini = hoje - timedelta(days=7 * n - 1)
        else:
            mes = hoje.month - n + 1
            a = hoje.year + (mes - 1) // 12
            ini = date(a, (mes - 1) % 12 + 1, 1)
        return [(ini, hoje, f"últimos {n} {u}")]

    regras = [
        (r"\bhoje\b", lambda: (hoje, hoje, "hoje")),
        (r"\bontem\b", lambda: (hoje - timedelta(days=1), hoje - timedelta(days=1), "ontem")),
        (r"semana passada|ultima semana", lambda: (hoje - timedelta(days=hoje.weekday() + 7),
                                                  hoje - timedelta(days=hoje.weekday() + 1), "semana passada")),
        (r"(esta|essa|nesta|nessa|da)\s+semana|\bsemana\b", lambda: (hoje - timedelta(days=hoje.weekday()), hoje, "esta semana")),
        (r"mes passado|ultimo mes", lambda: (_mes_passado(hoje) + ("mês passado",))),
        (r"ano passado|ultimo ano", lambda: (date(hoje.year - 1, 1, 1), date(hoje.year - 1, 12, 31), f"ano de {hoje.year - 1}")),
        (r"(este|esse|neste|nesse|do)\s+ano|\bano\b|\banual\b", lambda: (date(hoje.year, 1, 1), hoje, f"ano de {hoje.year}")),
        (r"(este|esse|neste|nesse|do)\s+mes|\bmes\b|mensal", lambda: (hoje.replace(day=1), hoje, "este mês")),
    ]
    for padrao, fn in regras:
        if re.search(padrao, t):
            return [fn()]
    return []


def _mes_passado(hoje):
    fim = hoje.replace(day=1) - timedelta(days=1)
    return fim.replace(day=1), fim


INTENCOES = [
    # (ferramenta, palavras-chave) — a primeira que bater vence
    ("despesas_e_lucro", ["lucro", "despesa", "despesas", "gastei", "gasto", "gastos", "contas a pagar", "prejuizo", "sobrou"]),
    ("vacinas_atrasadas", ["vacina", "vacinas", "revacina"]),
    ("ocupacao_hotel", ["hotel", "hotelzinho", "ocupacao", "hospedad", "baia"]),
    ("vendas_petshop", ["pet shop", "petshop", "loja", "lojinha", "caixa", "vendas da loja"]),
    ("estoque_baixo_e_validade", ["estoque", "acabando", "vencendo", "validade", "repor", "reposicao"]),
    ("melhores_clientes", ["melhores clientes", "melhor cliente", "clientes que mais", "maiores clientes", "top clientes", "quem mais gastou"]),
    ("servicos_mais_vendidos", ["servicos mais", "servico mais", "mais vendid", "procedimentos mais", "itens mais"]),
    ("agendamentos_periodo", ["atendimento", "atendimentos", "agendamento", "agendamentos", "agenda", "faltaram", "faltas", "faltou", "comparec", "visitas"]),
    ("faturamento_periodo", ["fatur", "receita", "recebi", "recebido", "ganhei", "vendi", "entrou", "a receber", "ticket medio", "compare", "comparar"]),
    ("buscar_cliente_pet", ["ficha", "cliente ", "tutor ", "pet "]),
]


def interpretar(pergunta):
    """(ferramenta, lista de args) ou (None, motivo)."""
    t = " " + _norm(pergunta) + " "
    pers = periodos(pergunta)
    for ferramenta, chaves in INTENCOES:
        bateu = any(c in t for c in chaves)
        if ferramenta == "melhores_clientes" and re.search(r"(top|melhores|maiores)\s+(\d{1,2}\s+)?clientes", t):
            bateu = True
        if bateu:
            if ferramenta == "ocupacao_hotel" and not assistente.hotel_ligado():
                return None, "O módulo de hotel não está ligado nesta clínica."
            if ferramenta == "vendas_petshop" and not assistente.petshop_ligado():
                return None, "O pet shop não está ligado nesta clínica."
            if ferramenta == "buscar_cliente_pet":
                m = re.search(r"(?:ficha|cliente|tutor|pet)\s+(?:do|da|de)?\s*([a-zà-ú][\wà-ú ]{1,40})", pergunta, re.I)
                if not m:
                    return None, "Diga o nome. Ex.: \"ficha do Thor\" ou \"cliente Maria\"."
                return ferramenta, [{"nome": m.group(1).strip(" ?.!")}]
            if ferramenta in ("vacinas_atrasadas", "estoque_baixo_e_validade", "ocupacao_hotel"):
                return ferramenta, [{}]
            args = [{"inicio": i.isoformat(), "fim": f.isoformat()} for i, f, _ in pers] or [{}]
            if ferramenta == "melhores_clientes" and not pers:
                args = [{"inicio": date(date.today().year, 1, 1).isoformat(), "fim": date.today().isoformat()}]
            if ferramenta == "melhores_clientes":
                n = re.search(r"\b(\d{1,2})\b", t)
                if n and 1 <= int(n.group(1)) <= 50:
                    for a in args:
                        a["limite"] = int(n.group(1))
            if ferramenta == "servicos_mais_vendidos" and not pers:
                hoje = date.today()
                args = [{"inicio": (hoje - timedelta(days=89)).isoformat(), "fim": hoje.isoformat()}]
            return ferramenta, args
    return None, None


# ─── Montar a resposta ───────────────────────────────────────────────────────

def _brl(v):
    try:
        return "R$ " + f"{float(v or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (TypeError, ValueError):
        return str(v)


def _tabela(linhas, colunas):
    """colunas: [(chave, titulo, 'brl'|'pct'|None)]"""
    if not linhas:
        return "_Nada encontrado._\n"
    cab = "| " + " | ".join(t for _, t, _ in colunas) + " |\n|" + "---|" * len(colunas) + "\n"
    corpo = ""
    for l in linhas:
        cel = []
        for k, _, f in colunas:
            v = l.get(k, "")
            v = _brl(v) if f == "brl" else (f"{v}%" if f == "pct" and v not in (None, "") else ("—" if v in (None, "") else v))
            cel.append(str(v).replace("|", "/"))
        corpo += "| " + " | ".join(cel) + " |\n"
    return cab + corpo


def _fmt_faturamento(r):
    t = r.get("totais", {})
    md = (f"**Faturamento · {r.get('periodo')}**\n\n"
          f"- Faturado: **{_brl(t.get('faturado'))}** em {t.get('qtd_tickets', 0)} ticket(s)\n"
          f"- Recebido: **{_brl(t.get('recebido'))}** ({t.get('qtd_pagos', 0)} pago(s))\n"
          f"- A receber: **{_brl(t.get('a_receber'))}** ({t.get('qtd_pendentes', 0)} pendente(s))\n"
          f"- Ticket médio: {_brl(t.get('ticket_medio'))}\n")
    if t.get("descontos"):
        md += f"- Descontos dados: {_brl(t.get('descontos'))}\n"
    if r.get("recebido_por_forma"):
        md += "\n**Recebido por forma de pagamento**\n\n" + _tabela(r["recebido_por_forma"], [("forma", "Forma", None), ("qtd", "Qtd", None), ("total", "Total", "brl")])
    if r.get("por_mes"):
        md += "\n**Mês a mês**\n\n" + _tabela(r["por_mes"], [("mes", "Mês", None), ("qtd", "Tickets", None), ("faturado", "Faturado", "brl"), ("recebido", "Recebido", "brl")])
    return md


def _fmt_lucro(r):
    lucro = r.get("lucro") or 0
    md = (f"**Lucro · {r.get('periodo')}**\n\n"
          f"- Receita recebida: **{_brl(r.get('receita_recebida_tickets'))}**"
          + (f" + pet shop {_brl(r.get('receita_petshop'))}" if r.get("receita_petshop") else "") + "\n"
          f"- Despesas do período: **{_brl(r.get('despesas_do_periodo'))}** ({_brl(r.get('despesas_ja_pagas'))} já pagas)\n"
          f"- {'Lucro' if lucro >= 0 else 'Prejuízo'}: **{_brl(abs(lucro))}**\n")
    ab = r.get("contas_em_aberto") or {}
    if ab.get("qtd"):
        md += f"- Contas em aberto: {_brl(ab.get('valor'))} ({ab.get('qtd')})"
        md += f", sendo **{ab.get('vencidas_qtd')} vencida(s)** ({_brl(ab.get('vencidas_valor'))})\n" if ab.get("vencidas_qtd") else "\n"
    if r.get("despesas_por_categoria"):
        md += "\n**Despesas por categoria**\n\n" + _tabela(r["despesas_por_categoria"], [("categoria", "Categoria", None), ("total", "Total", "brl")])
    return md


def _fmt_agendamentos(r):
    md = (f"**Atendimentos · {r.get('periodo')}**\n\n"
          f"- Agendados: **{r.get('agendados_sem_cancelados', 0)}**\n"
          f"- Atendidos: **{r.get('atendidos', 0)}** · Faltaram: **{r.get('faltaram', 0)}** · Cancelados: {r.get('cancelados', 0)}\n")
    if r.get("taxa_comparecimento_pct") is not None:
        md += f"- Comparecimento: **{r.get('taxa_comparecimento_pct')}%**\n"
    if r.get("consultas_registradas_no_prontuario") is not None:
        md += f"- Consultas registradas no prontuário: {r.get('consultas_registradas_no_prontuario')}\n"
    if r.get("agendamentos_passados_sem_baixa"):
        md += f"- ⚠ {r.get('agendamentos_passados_sem_baixa')} agendamento(s) passados sem baixa na Agenda\n"
    if r.get("por_tipo"):
        md += "\n**Por tipo**\n\n" + _tabela(r["por_tipo"], [("tipo", "Tipo", None), ("qtd", "Qtd", None)])
    if r.get("quem_faltou"):
        md += "\n**Quem faltou**\n\n" + _tabela(r["quem_faltou"], [(k, k.replace("_", " ").capitalize(), None) for k in list(r["quem_faltou"][0].keys())[:4]])
    return md


def _fmt_vacinas(r):
    md = (f"**Vacinas · hoje {r.get('hoje')}**\n\n"
          f"- Atrasadas: **{r.get('total_atrasadas', 0)}**\n- Vencendo em breve: **{r.get('total_vencendo', 0)}**\n")
    if r.get("atrasadas"):
        md += "\n**Atrasadas (mais antigas primeiro)**\n\n" + _tabela(r["atrasadas"], [("pet", "Pet", None), ("tutor", "Tutor", None), ("vacina", "Vacina", None), ("vence_em", "Venceu em", None), ("dias_de_atraso", "Dias", None)])
    if r.get("vencendo"):
        md += "\n**Vencendo em breve**\n\n" + _tabela(r["vencendo"], [(k, k.replace("_", " ").capitalize(), None) for k in ("pet", "tutor", "vacina", "vence_em") if k in r["vencendo"][0]])
    return md


def _fmt_clientes(r):
    return (f"**Melhores clientes · {r.get('periodo')}**\n\nRecebido no período: **{_brl(r.get('recebido_total_periodo'))}** "
            f"de {r.get('clientes_pagantes_no_periodo', 0)} cliente(s).\n\n"
            + _tabela(r.get("clientes", []), [("tutor", "Tutor", None), ("pets", "Pets", None), ("qtd_tickets", "Tickets", None), ("total_pago", "Total pago", "brl"), ("pct_do_recebido", "% do total", "pct")]))


def _fmt_servicos(r):
    return (f"**Serviços mais vendidos · {r.get('periodo')}**\n\n"
            + _tabela(r.get("itens", []), [("item", "Serviço / produto", None), ("quantidade", "Qtd", None), ("total", "Total", "brl")]))


def _generico(titulo, r):
    """Para consultas sem formato próprio: listas viram tabelas, números viram tópicos."""
    md = f"**{titulo}**\n\n"
    for k, v in r.items():
        if k.startswith("obs") or k == "observacao":
            continue
        nome = k.replace("_", " ").capitalize()
        if isinstance(v, list) and v and isinstance(v[0], dict):
            cols = [(c, c.replace("_", " ").capitalize(), "brl" if any(x in c for x in ("valor", "total", "preco", "receita")) else None)
                    for c in list(v[0].keys())[:5]]
            md += f"\n**{nome}**\n\n" + _tabela(v, cols)
        elif isinstance(v, dict):
            md += f"- {nome}: " + ", ".join(f"{a.replace('_', ' ')} {b}" for a, b in list(v.items())[:6]) + "\n"
        elif not isinstance(v, list):
            md += f"- {nome}: **{_brl(v) if any(x in k for x in ('valor', 'total', 'receita', 'faturado')) and isinstance(v, (int, float)) else v}**\n"
    return md


def _cols(lista, preferidas):
    """Colunas que existem de fato nos itens, na ordem preferida."""
    if not lista:
        return []
    chaves = lista[0].keys()
    return [(k, t, f) for k, t, f in preferidas if k in chaves]


def _fmt_estoque(r):
    md = f"**Estoque · {r.get('hoje')}**\n"
    for setor, d in (r.get("setores") or {}).items():
        res = d.get("resumo") or {}
        md += (f"\n**{setor}**\n\n- Itens ativos: {res.get('itens_ativos', 0)} · valor em estoque (custo): {_brl(res.get('valor_em_estoque_custo'))}\n"
               f"- Zerados: **{res.get('zerados', 0)}** · abaixo do mínimo: **{res.get('abaixo_do_minimo', 0)}**\n"
               f"- Vencidos com saldo: **{res.get('vencidos_com_saldo', 0)}** · vencendo em 30 dias: **{res.get('vencendo_em_30_dias', 0)}**\n")
        for chave, titulo in (("para_repor", "Para repor"), ("vencendo", "Vencendo"), ("vencidos_com_saldo", "Vencidos com saldo")):
            lista = d.get(chave) or []
            if lista:
                cols = _cols(lista, [("produto", "Produto", None), ("nome", "Produto", None), ("saldo", "Saldo", None),
                                     ("minimo", "Mínimo", None), ("lote", "Lote", None), ("validade", "Validade", None)])
                md += f"\n_{titulo}_\n\n" + _tabela(lista, cols or [(k, k.capitalize(), None) for k in list(lista[0])[:4]])
        if not res.get("itens_ativos"):
            md += "_Nenhum item cadastrado neste estoque ainda._\n"
    return md


def _fmt_hotel(r):
    fm = r.get("finalizadas_no_mes") or {}
    md = (f"**Hotel · {r.get('hoje')}**\n\n"
          f"- Ocupação: **{r.get('ocupacao_pct', 0)}%** ({r.get('acomodacoes_ocupadas', 0)} de {r.get('acomodacoes_ativas', 0)} acomodações)\n"
          f"- Pedidos do portal aguardando: **{r.get('pedidos_do_portal_aguardando', 0)}**\n"
          f"- Finalizadas no mês: {fm.get('qtd', 0)} · faturado {_brl(fm.get('receita'))}\n")
    for chave, titulo in (("hospedados", "Hospedados agora"), ("chegadas_previstas_ate_hoje", "Chegadas previstas"),
                          ("saidas_hoje_ou_atrasadas", "Saídas de hoje ou atrasadas"), ("proximas_reservas_21_dias", "Próximas reservas")):
        lista = r.get(chave) or []
        if lista:
            md += f"\n**{titulo}**\n\n" + _tabela(lista, _cols(lista, [("pet", "Pet", None), ("tutor", "Tutor", None), ("acomodacao", "Acomodação", None),
                                                                         ("entrada", "Entrada", None), ("saida_prevista", "Saída", None), ("diaria", "Diária", "brl")]))
    return md


def _fmt_petshop(r):
    l, b = r.get("loja") or {}, r.get("banho_e_tosa") or {}
    md = (f"**Pet shop · {r.get('periodo')}**\n\n"
          f"- Loja: **{_brl(l.get('total'))}** em {l.get('vendas', 0)} venda(s) · ticket médio {_brl(l.get('ticket_medio'))}"
          + (f" · {l.get('canceladas')} cancelada(s)" if l.get("canceladas") else "") + "\n"
          f"- Banho e tosa: **{b.get('qtd', 0)}** atendimento(s) · {_brl(b.get('total'))} ({_brl(b.get('recebido'))} recebido)\n")
    if r.get("mais_vendidos"):
        lista = r["mais_vendidos"]
        md += "\n**Mais vendidos**\n\n" + _tabela(lista, _cols(lista, [("produto", "Produto", None), ("quantidade", "Qtd", None), ("qtd", "Qtd", None), ("total", "Total", "brl")]))
    if r.get("por_forma_de_pagamento"):
        lista = r["por_forma_de_pagamento"]
        md += "\n**Por forma de pagamento**\n\n" + _tabela(lista, _cols(lista, [("forma", "Forma", None), ("qtd", "Qtd", None), ("total", "Total", "brl")]))
    return md


def _fmt_ficha(r):
    achados = r.get("encontrados") or []
    if not achados:
        return f"Não achei cliente nem pet com \"{r.get('busca')}\"."
    md = f"**Busca: {r.get('busca')}**\n"
    for c in achados[:5]:
        f = c.get("financeiro") or {}
        md += (f"\n**{c.get('tutor')}**\n\n"
               f"- Pago: {_brl(f.get('total_pago'))} em {f.get('tickets_pagos', 0)} ticket(s)"
               + (f" · pendente: **{_brl(f.get('total_pendente'))}**" if f.get("total_pendente") else "")
               + (f" · último: {f.get('ultimo_ticket')}" if f.get("ultimo_ticket") else "") + "\n")
        pets = c.get("pets") or []
        if pets:
            linhas = [{"pet": p.get("pet"), "raca": " · ".join(x for x in (p.get("especie"), p.get("raca")) if x),
                       "idade": p.get("idade"), "ultima": p.get("ultima_visita") or "—",
                       "vacinas": ", ".join(v.get("vacina", "") + " " + v.get("data", "") if isinstance(v, dict) else str(v)
                                            for v in (p.get("proximas_vacinas") or [])[:2]) or "—"}
                      for p in pets[:12] if not p.get("falecido")]
            md += "\n" + _tabela(linhas, [("pet", "Pet", None), ("raca", "Espécie / raça", None), ("idade", "Idade", None),
                                           ("ultima", "Última visita", None), ("vacinas", "Próximas vacinas", None)])
        ag = c.get("proximos_agendamentos") or []
        if ag:
            md += "\n_Próximos agendamentos_\n\n" + _tabela(ag, [(k, k.replace("_", " ").capitalize(), None) for k in list(ag[0])[:4]])
    if r.get("mais_resultados") or len(achados) > 5:
        md += "\n_Há mais resultados: escreva o nome completo para afinar a busca._\n"
    return md


FORMATOS = {
    "faturamento_periodo": _fmt_faturamento,
    "despesas_e_lucro": _fmt_lucro,
    "agendamentos_periodo": _fmt_agendamentos,
    "vacinas_atrasadas": _fmt_vacinas,
    "melhores_clientes": _fmt_clientes,
    "servicos_mais_vendidos": _fmt_servicos,
    "estoque_baixo_e_validade": _fmt_estoque,
    "ocupacao_hotel": _fmt_hotel,
    "vendas_petshop": _fmt_petshop,
    "buscar_cliente_pet": _fmt_ficha,
}

AJUDA = ("Ainda não entendi essa pergunta. Eu respondo sobre:\n\n"
         "- **Faturamento** (\"quanto faturei em novembro?\", \"compare outubro e novembro\")\n"
         "- **Lucro e despesas** (\"meu lucro este mês\")\n"
         "- **Atendimentos e faltas** (\"atendimentos desta semana\")\n"
         "- **Vacinas atrasadas**\n- **Melhores clientes** e **serviços mais vendidos**\n"
         "- **Estoque** acabando ou vencendo\n- **Hotel** e **pet shop** (se a clínica tiver)\n"
         "- **Ficha** de um cliente ou pet (\"ficha do Thor\")\n\n"
         "Períodos: hoje, ontem, esta semana, semana passada, este mês, mês passado, nome do mês, este ano, últimos N dias ou meses.")


def responder(pergunta):
    pergunta = (pergunta or "").strip()[:assistente.PERGUNTA_MAX]
    if not pergunta:
        return {"ok": False, "erro": "Escreva uma pergunta.", "ferramentas": []}
    ferramenta, args_ou_motivo = interpretar(pergunta)
    if not ferramenta:
        return {"ok": True, "resposta": args_ou_motivo or AJUDA, "ferramentas": []}
    meta = assistente.FERRAMENTAS[ferramenta]
    partes, usadas = [], []
    for args in args_ou_motivo:
        texto, ok = assistente.executar_ferramenta(ferramenta, args)
        dados = json.loads(texto)
        usadas.append({"nome": ferramenta, "rotulo": meta["rotulo"], "icone": meta.get("icone", "bi-database"),
                       "detalhe": dados.get("periodo", "") if isinstance(dados, dict) else "", "ok": ok})
        if not ok:
            partes.append(f"⚠ {dados.get('erro', 'Não foi possível ler esses dados agora.')}")
            continue
        fmt = FORMATOS.get(ferramenta)
        partes.append(fmt(dados) if fmt else _generico(meta["rotulo"], dados))
    resposta = "\n\n---\n\n".join(partes)
    if ferramenta == "faturamento_periodo" and len(args_ou_motivo) == 2:
        try:
            a, b = (json.loads(assistente.executar_ferramenta(ferramenta, x)[0])["totais"]["faturado"] for x in args_ou_motivo)
            dif = b - a
            pct = f" ({dif / a * 100:+.0f}%)" if a else ""
            resposta += f"\n\n**Comparação:** {'aumento' if dif >= 0 else 'queda'} de **{_brl(abs(dif))}**{pct} no faturamento."
        except Exception:
            pass
    return {"ok": True, "resposta": resposta, "ferramentas": usadas}
