"""
webapp/routes.py — Todas as rotas do Evolvify.

Registradas via register_routes(app) pela factory em __init__.py.
"""

from flask import (render_template, request, redirect,
                   url_for, flash, send_file, session)
from datetime import date, datetime
from io import BytesIO
import calendar
import logging
import os
import time

log = logging.getLogger(__name__)

_NOMES_MES = ["", "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
              "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]


def _periodo_request():
    """Lê os filtros 'mes' (AAAA-MM) e 'dia' (AAAA-MM-DD) da URL.

    Retorna (inicio_iso, fim_iso, filtro) — filtro tem mes/dia/label para o template.
    Padrão: mês atual.
    """
    hoje = date.today()
    dia = (request.args.get("dia") or "").strip()
    mes = (request.args.get("mes") or "").strip()

    if dia:
        try:
            d = datetime.strptime(dia, "%Y-%m-%d").date()
            return (d.isoformat(), d.isoformat(),
                    {"mes": d.strftime("%Y-%m"), "dia": dia, "label": d.strftime("%d/%m/%Y")})
        except ValueError:
            pass

    if mes:
        try:
            ano, m = (int(x) for x in mes.split("-")[:2])
        except (ValueError, IndexError):
            ano, m = hoje.year, hoje.month
    else:
        ano, m = hoje.year, hoje.month
    if not (1 <= m <= 12):
        ano, m = hoje.year, hoje.month

    ultimo = calendar.monthrange(ano, m)[1]
    inicio = date(ano, m, 1)
    fim = date(ano, m, ultimo)
    return (inicio.isoformat(), fim.isoformat(),
            {"mes": f"{ano:04d}-{m:02d}", "dia": "", "label": f"{_NOMES_MES[m]}/{ano}"})

import config
from . import planos
from . import db, gestao_db, portal_db, whatsapp
from .pdf_utils import pdf_context, render_pdf_response

SECOES = [
    ("consultas",   "Consultas"),
    ("vacinas",     "Vacinas"),
    ("receituario", "Receituário"),
    ("requisicoes", "Requisições"),
    ("exames",      "Exames"),
    ("cirurgias",   "Cirurgias"),
    ("pesagens",    "Pesagens"),
    ("anotacoes",   "Anotações"),
    ("anexos",      "Anexos"),
]

# Busca de cliente do atendimento → "Cliente novo": depois de cadastrar o cliente e o
# pet, o sistema segue direto para a tela do que estava sendo feito.
ACAO_DESTINO = {
    "agendamento": ("novo_agendamento", "o agendamento"),
    "banho":       ("petshop_servico_novo", "o banho/tosa"),
    "internamento": ("internamento_novo", "a internação"),
    "consulta":    ("nova_consulta", "a consulta"),
    "receita":     ("nova_receita", "a receita"),
    "requisicao":  ("nova_requisicao", "a requisição / encaminhamento"),
    "laudo":       ("laudo_novo", "o laudo"),
    "orcamento":   ("novo_orcamento", "o orçamento"),
    "ticket":      ("novo_ticket", "o ticket"),
}


def _valor_brl(txt):
    """'1.234,56' / 'R$ 80,00' / 80.0 -> float (0 se não der)."""
    if isinstance(txt, (int, float)):
        return float(txt)
    t = str(txt or "").replace("R$", "").replace(" ", "")
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return 0.0


def _cliente_extras(id_cliente, cliente, animais, visitas, tickets_novos):
    """Dados do cabeçalho novo do cliente: contatos, resumo, internados e linha do tempo."""
    import re as _re
    from datetime import date as _date
    from urllib.parse import quote

    extras = {"zap": "", "tel": "", "mapa": "", "endereco_linha": "", "resumo": {},
              "internado_por_animal": {}, "linha_tempo": []}
    if not cliente:
        return extras

    # Contatos
    fone = cliente.get("celular") or cliente.get("telefone") or ""
    dig = _re.sub(r"\D", "", fone)
    if len(dig) in (10, 11):
        dig = "55" + dig
    if len(dig) >= 12:
        extras["zap"] = f"https://wa.me/{dig}"
        extras["tel"] = "tel:+" + dig
    partes = [p for p in [
        (cliente.get("endereco") or "") + (f", {cliente['numero']}" if cliente.get("numero") else ""),
        cliente.get("bairro"),
        " - ".join(p for p in [cliente.get("cidade"), cliente.get("estado")] if p),
    ] if p]
    extras["endereco_linha"] = " · ".join(partes)
    if cliente.get("endereco"):
        extras["mapa"] = "https://www.google.com/maps/search/?api=1&query=" + quote(", ".join(partes + [cliente.get("cep") or ""]))

    linha = []
    hoje = _date.today()

    # Visitas / agenda
    ultima = None
    for v in visitas or []:
        d = v.get("appointment_date")
        if not d:
            continue
        if hasattr(d, "date") and not isinstance(d, _date):
            d = d.date()
        realizada = v.get("status") in ("attended", "done")
        cancelada = v.get("status") == "cancelled"
        if d <= hoje and not cancelada and (ultima is None or d > ultima):
            ultima = d
        hora_v = v["start_time"].strftime("%H:%M") if v.get("start_time") else ""
        linha.append({"data": d, "hora": "" if hora_v == "00:00" else hora_v,
                      "icone": "bi-calendar-check", "classe": "pill-green" if realizada else "pill-amber" if cancelada else "pill-blue",
                      "rotulo": "Visita realizada" if realizada else "Visita cancelada" if cancelada else "Visita agendada",
                      "titulo": v.get("agenda_type") or "Visita", "animal": v.get("animal_name") or "",
                      "detalhe": v.get("notes") or "", "url": ""})

    # Tickets (financeiro)
    pago = pendente = 0.0
    for t in tickets_novos or []:
        valor = _valor_brl(t.get("total_liquido"))
        if t.get("pago"):
            pago += valor
        else:
            pendente += valor
        d = db._parse_date(t.get("data"))
        if d:
            linha.append({"data": d, "hora": "", "icone": "bi-receipt",
                          "classe": "pill-green" if t.get("pago") else "pill-amber",
                          "rotulo": "Ticket pago" if t.get("pago") else "Ticket pendente",
                          "titulo": f"Ticket #{t.get('numero') or t.get('id')} · R$ {t.get('total_liquido') or '0,00'}",
                          "animal": t.get("nome_animal") or t.get("animal") or "", "detalhe": "",
                          "url": url_for("ticket_pdf", ticket_id=t["id"]) if t.get("id") else ""})

    # Internações
    n_intern = 0
    try:
        from . import internacao_db as idb
        for i in idb.internacoes_cliente(id_cliente):
            n_intern += 1
            if i["internado"] and i["id_animal"]:
                extras["internado_por_animal"][i["id_animal"]] = i
            d = db._parse_date(i["entrada"][:10])
            linha.append({"data": d, "hora": i["entrada"][-5:], "icone": "bi-hospital",
                          "classe": "pill-red" if i["internado"] else "pill-gray",
                          "rotulo": "Internado agora" if i["internado"] else f"Internação · {i['saida_rotulo']}",
                          "titulo": (f"Box {i['box']} · " if i["box"] else "") + (i["motivo"] or "Internação"),
                          "animal": i["pet"], "detalhe": f"{i['tempo']} de internação",
                          "url": url_for("internamento_ver", internacao_id=i["id"])})
    except Exception:
        log.exception("cliente: internações indisponíveis")

    # Banho e tosa (Acesso Pet)
    try:
        client_row = db._resolve_client_pg(id_cliente)
        if client_row and planos.liberado("petshop"):
            for s in db._pg_fetchall(
                    """select service_date, start_time, pet_name, services, price, status
                         from public.petshop_services where client_id = %s and status <> 'cancelado'
                        order by service_date desc limit 20""", (client_row["id"],)):
                linha.append({"data": s["service_date"], "hora": s["start_time"].strftime("%H:%M") if s.get("start_time") else "",
                              "icone": "bi-droplet-half", "classe": "pill-soft", "rotulo": "Banho e tosa",
                              "titulo": ", ".join(s.get("services") or []) or "Banho e tosa",
                              "animal": s.get("pet_name") or "", "detalhe": "",
                              "url": url_for("petshop_servicos", dia=s["service_date"].isoformat())})
    except Exception:
        pass   # tabela do pet shop ainda não existe

    linha = [x for x in linha if x["data"]]
    linha.sort(key=lambda x: (x["data"], x["hora"]), reverse=True)
    for x in linha:
        x["data_txt"] = x["data"].strftime("%d/%m/%Y")
        x["futuro"] = x["data"] > hoje
    extras["linha_tempo"] = linha[:40]
    extras["resumo"] = {"pets": len(animais or []), "ultima": ultima.strftime("%d/%m/%Y") if ultima else "",
                        "pago": pago, "pendente": pendente, "internacoes": n_intern}
    return extras


def _acao_fluxo():
    acao = (request.values.get("acao") or "").strip()
    return acao if acao in ACAO_DESTINO else ""


ENDPOINTS_PUBLICOS = {"login", "solicitar_redefinicao", "redefinir_senha", "static",
                      "pre_cadastro_publico", "marca_arquivo",
                      "tarefas_automacoes",   # cron da VPS: protegido por token próprio
                      # Site público (webapp/site_vitrine.py): /privacidade em todas; o resto só com SITE_VITRINE=1.
                      "site_inicio", "site_demo", "site_demo_obrigado", "site_privacidade",
                      # Link do anestesista (webapp/anestesia_link.py): entra só na ficha daquele caso.
                      "anestesia_link_entrar", "anestesia_link_sair",
                      "campanha_descadastrar",
                      "pwa_manifest", "pwa_sw", "pwa_assetlinks",
                      "entrar_sso"}   # link único: passe assinado de 60 s (webapp/multi_clinica.py)   # app instalável / Play Store (webapp/pwa.py)   # mala direta: link "sair da lista" do e-mail


def parse_receita_itens(texto):
    """Cada linha vira um item no formato 'nome --- quantidade --- posologia'.

    Os campos são separados por '---'. Campos ausentes ficam vazios. Receitas
    antigas (só o nome, sem '---') continuam funcionando: viram só o nome.
    """
    itens = []
    for linha in (texto or "").splitlines():
        linha = linha.strip()
        if not linha:
            continue
        partes = [p.strip() for p in linha.split("---")]
        itens.append({
            "nome":  partes[0],
            "qtd":   partes[1] if len(partes) > 1 else "",
            "instr": partes[2] if len(partes) > 2 else "",
        })
    return itens

VIA_PADRAO = {"uso_oral": "USO ORAL", "uso_topico": "USO TÓPICO"}


def blocos_receita(receita):
    """Blocos por via de uso: [{"via": "USO OFTÁLMICO", "itens": [...]}, ...].

    A via é livre: linhas "## TEXTO" dentro do texto da receita abrem um bloco novo.
    Receitas antigas (sem "##") continuam: uso_oral → USO ORAL, uso_topico → USO TÓPICO."""
    blocos = []
    for campo in ("uso_oral", "uso_topico"):
        atual = {"via": VIA_PADRAO[campo], "linhas": []}
        for linha in (receita.get(campo) or "").splitlines():
            t = linha.strip()
            if not t:
                continue
            if t.startswith("##"):
                if atual["linhas"]:
                    blocos.append(atual)
                atual = {"via": t.lstrip("#").strip().upper() or VIA_PADRAO[campo], "linhas": []}
            else:
                atual["linhas"].append(t)
        if atual["linhas"]:
            blocos.append(atual)
    return [{"via": b["via"], "itens": parse_receita_itens("\n".join(b["linhas"]))} for b in blocos]


def _receita_para_tela(receita):
    receita["blocos"] = blocos_receita(receita)
    receita["oral_itens"] = [i for b in receita["blocos"] for i in b["itens"]]  # compatibilidade
    receita["topico_itens"] = []
    return receita


def _lembrar_mapa(mapa):
    """Guarda o último registro MAPA usado para já vir preenchido na próxima receita especial."""
    if not mapa:
        return
    try:
        from .extras_comum import salvar_ajustes
        salvar_ajustes("receita_especial", {"mapa": mapa})
    except Exception:
        log.exception("receita: falha ao guardar o MAPA")


def _mapa_padrao():
    try:
        from .extras_comum import ajustes
        return ajustes("receita_especial", {"mapa": ""})["mapa"]
    except Exception:
        return ""


def _data_extenso(data_br):
    meses = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro",
             "outubro", "novembro", "dezembro"]
    try:
        d, m, a = [int(x) for x in (data_br or "").split("/")]
        return d, meses[m - 1].capitalize(), a
    except Exception:
        hoje = date.today()
        return hoje.day, meses[hoje.month - 1].capitalize(), hoje.year


CONSULTA_FIELDS = [
    "consultation_date",
    "is_return",
    "return_date",
    "chief_complaint",
    "anamnesis",
    "digestive_system",
    "cardiorespiratory_system",
    "genitourinary_system",
    "nervous_musculoskeletal_system",
    "central_temperature",
    "peripheral_temperature",
    "heart_rate",
    "respiratory_rate",
    "tpc",
    "lymph_nodes",
    "mucosa",
    "hydration",
    "ectoparasites",
    "abdominal_palpation",
    "cardiac_auscultation",
    "pulmonary_auscultation",
    "blood_pressure",
    "glycemia",
    "delta",
    "weight",
    "clinical_suspicion",
    "requested_exams",
    "diagnosis",
    "outpatient_treatment",
    "integumentary_system",
    "previous_diseases_treatments",
    "observations",
    "veterinarian",
    "crmv",
    "status",
]


def _brl(valor):
    """Formata float -> '1.234,56'."""
    return f"{valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _consulta_blank(cliente=None, animal=None):
    hoje = date.today().isoformat()
    return {
        "id": "",
        "id_cliente": cliente.get("id_cliente") if cliente else "",
        "id_animal": animal.get("id_animal") if animal else "",
        "nome_cliente": cliente.get("nome") if cliente else "",
        "cpf": cliente.get("cpf") if cliente else "",
        "celular": cliente.get("celular") if cliente else "",
        "endereco": cliente.get("endereco") if cliente else "",
        "bairro": cliente.get("bairro") if cliente else "",
        "cidade": cliente.get("cidade") if cliente else "",
        "estado": cliente.get("estado") if cliente else "",
        "cep": cliente.get("cep") if cliente else "",
        "nome_animal": animal.get("nome_animal") if animal else "",
        "especie": animal.get("especie") if animal else "",
        "raca": animal.get("raca") if animal else "",
        "sexo": animal.get("sexo") if animal else "",
        "pelagem": animal.get("pelagem") if animal else "",
        "nascimento": animal.get("nascimento") if animal else "",
        "castrado": animal.get("castrado") if animal else "",
        "castrado_label": animal.get("castrado_label") if animal else "",
        "data_da_consulta": hoje,
        "is_retorno": False,
        "data_retorno": "",
        "status": "draft",
        "veterinario": "Luana Maria Feitosa Barroso",
        "crmv": "CRMV-PB 02956",
    }


# Campos clínicos que valem a pena copiar de uma consulta anterior
# (não copiamos data, retorno nem status — esses começam "do zero").
_CONSULTA_PREFILL_FIELDS = [f for f in CONSULTA_FIELDS
                            if f not in ("consultation_date", "is_return",
                                         "return_date", "status")]

# Alguns campos do exame têm chave em PT no dicionário da consulta.
_CONSULTA_PREFILL_FALLBACK = {
    "heart_rate": "freq_cardiaca",
    "respiratory_rate": "freq_respiratoria",
    "lymph_nodes": "linfonodos",
    "hydration": "hidratacao",
    "ectoparasites": "ectoparasitas",
    "abdominal_palpation": "palpacao_abdominal",
    "cardiac_auscultation": "ausculta_cardiaca",
    "pulmonary_auscultation": "ausculta_pulmonar",
    "blood_pressure": "pressao_arterial",
    "glycemia": "glicemia",
    "weight": "peso",
}


def _consulta_prefill(full):
    """Monta {campo_do_form: valor} a partir de uma consulta completa, para reaproveitar."""
    valores = {}
    for field in _CONSULTA_PREFILL_FIELDS:
        valor = full.get(field)
        if not valor and field in _CONSULTA_PREFILL_FALLBACK:
            valor = full.get(_CONSULTA_PREFILL_FALLBACK[field])
        valores[field] = valor or ""
    return {
        "id":        full.get("id", ""),
        "data":      full.get("data_da_consulta", ""),
        "descricao": (full.get("queixa_principal") or full.get("diagnostico") or "Consulta"),
        "valores":   valores,
    }


def _consulta_form_data():
    dados = {}
    for field in CONSULTA_FIELDS:
        dados[field] = request.form.get(field, "").strip()
    dados["is_return"] = request.form.get("is_return", "0").strip() in {"1", "true", "True", "sim"}
    dados["id_cliente"] = request.form.get("id_cliente", "").strip()
    dados["id_animal"] = request.form.get("id_animal", "").strip()
    dados["acao"] = request.form.get("acao", "salvar").strip()
    dados["completed_by"] = session.get("usuario", {}).get("nome") or session.get("usuario", {}).get("username") or ""
    return dados


def _idade_texto(nascimento):
    if not nascimento:
        return ""
    if isinstance(nascimento, date):
        nasc = nascimento
    else:
        texto = str(nascimento).strip()
        if not texto:
            return ""
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
            try:
                nasc = datetime.strptime(texto, fmt).date()
                break
            except ValueError:
                nasc = None
        if not nasc:
            return ""
    hoje = date.today()
    anos = hoje.year - nasc.year - ((hoje.month, hoje.day) < (nasc.month, nasc.day))
    meses = hoje.month - nasc.month
    if hoje.day < nasc.day:
        meses -= 1
    meses %= 12
    if anos < 0:
        anos = 0
    return f"{anos} anos {meses} meses"


def _idade_curta(nascimento):
    """Idade compacta pro receituário, no formato dos modelos da Luana:
    '50 dias' quando filhote, '11 meses' no 1º ano, senão só '5 anos'.
    Nada de 'X anos e Y meses' — não cabe na coluna Idade sem encolher a
    fonte e deixar a linha visivelmente menor que as outras."""
    if not nascimento:
        return ""
    if isinstance(nascimento, date):
        nasc = nascimento
    else:
        texto = str(nascimento).strip()
        if not texto:
            return ""
        nasc = None
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
            try:
                nasc = datetime.strptime(texto, fmt).date()
                break
            except ValueError:
                nasc = None
        if not nasc:
            return ""
    hoje = date.today()
    dias_totais = (hoje - nasc).days
    if dias_totais < 0:
        dias_totais = 0
    if dias_totais < 60:
        return f"{dias_totais} dias"
    anos = hoje.year - nasc.year - ((hoje.month, hoje.day) < (nasc.month, nasc.day))
    if anos < 0:
        anos = 0
    if anos >= 1:
        return f"{anos} ano" + ("s" if anos != 1 else "")
    meses = hoje.month - nasc.month
    if hoje.day < nasc.day:
        meses -= 1
    meses %= 12
    return f"{meses} mes" + ("es" if meses != 1 else "") if meses else "1 mes"


def _idade_para_campos(nascimento):
    """Converte uma data de nascimento em anos/meses para pré-preencher o form."""
    if not nascimento:
        return {"idade_anos": "", "idade_meses": "", "idade_dias": ""}
    if isinstance(nascimento, date):
        nasc = nascimento
    else:
        texto = str(nascimento).strip()
        if not texto:
            return {"idade_anos": "", "idade_meses": "", "idade_dias": ""}
        nasc = None
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
            try:
                nasc = datetime.strptime(texto, fmt).date()
                break
            except ValueError:
                continue
        if not nasc:
            return {"idade_anos": "", "idade_meses": "", "idade_dias": ""}

    hoje = date.today()
    if nasc > hoje:
        return {"idade_anos": "", "idade_meses": "", "idade_dias": ""}

    anos = hoje.year - nasc.year - ((hoje.month, hoje.day) < (nasc.month, nasc.day))
    meses = hoje.month - nasc.month
    if hoje.day < nasc.day:
        meses -= 1
    meses %= 12
    if anos < 0:
        anos = 0
    return {
        "idade_anos": str(anos),
        "idade_meses": str(meses),
        "idade_dias": "0",
    }


def _idade_aproximada_preenchida(form):
    for chave in ("idade_anos", "idade_meses", "idade_dias"):
        try:
            if int((form.get(chave) or "").strip() or 0) > 0:
                return True
        except ValueError:
            continue
    return False


def _ticket_do_form(cliente_dados, animal, id_cliente, id_animal):
    """Monta o ticket (itens + totais + pagamento) a partir do formulário.
    Usado ao registrar e ao editar um ticket."""
    itens, total_svc, total_prod, total_desc = [], 0.0, 0.0, 0.0
    descricoes = request.form.getlist("descricao[]")
    # Produto do estoque da clínica que saiu nesta linha (opcional). Toda linha
    # manda os dois campos (vazios quando não usa), então os índices batem.
    est_ids = request.form.getlist("estoque_id[]")
    est_qtds = request.form.getlist("estoque_qtd[]")
    est_ids += [""] * (len(descricoes) - len(est_ids))
    est_qtds += [""] * (len(descricoes) - len(est_qtds))
    # Profissional que fez a linha (comissões). Vazio = o veterinário do ticket.
    prof_ids = request.form.getlist("profissional_id[]")
    prof_ids += [""] * (len(descricoes) - len(prof_ids))
    nomes_prof = {}
    if any((p or "").strip() for p in prof_ids):
        from . import comissoes_db
        nomes_prof = comissoes_db.nomes_equipe()
    campos = zip(descricoes,
                 request.form.getlist("tipo_svc[]"),
                 request.form.getlist("qtd[]"),
                 request.form.getlist("valor[]"),
                 request.form.getlist("desconto[]"),
                 est_ids, est_qtds, prof_ids)
    for desc, tp, qtd, val, desc_val, est_id, est_qtd, prof_id in campos:
        if not desc.strip():
            continue
        try:
            v = float(val.replace(",", ".") or 0)
            q = int(qtd or 1)
            d = float(desc_val.replace(",", ".") or 0)
            bruto_item = v * q          # bruto da linha (sem desconto)
            sub = bruto_item - d        # subtotal da linha (já com desconto)
            if tp == "produto":
                total_prod += bruto_item
            else:
                total_svc += bruto_item
            total_desc += d
            item = {"descricao": desc, "tipo": tp, "qtd": q,
                    "valor": f"{v:.2f}".replace(".", ","),
                    "desconto": f"{d:.2f}".replace(".", ","),
                    "subtotal": f"{sub:.2f}".replace(".", ",")}
            if (est_id or "").strip():
                item["estoque_id"] = est_id.strip()
                item["estoque_qtd"] = (est_qtd or "").strip()
            prof_id = (prof_id or "").strip()
            if prof_id in nomes_prof:
                item["profissional_id"] = prof_id
                item["profissional_nome"] = nomes_prof[prof_id]
            itens.append(item)
        except (ValueError, TypeError):
            continue

    bruto   = total_svc + total_prod
    liquido = bruto - total_desc
    c = cliente_dados or {}
    ticket = {
        "id":            None,
        "data":          request.form.get("data", date.today().strftime("%d/%m/%Y")),
        "veterinario":   request.form.get("veterinario", ""),
        "id_cliente":    id_cliente, "id_animal": id_animal,
        "nome_cliente":  c.get("nome", ""), "cpf": c.get("cpf", ""),
        "celular":       c.get("celular", ""), "email": c.get("email", ""),
        "endereco":      c.get("endereco", ""), "cidade": c.get("cidade", ""),
        "nome_animal":   animal.get("nome_animal") or animal.get("nome", ""),
        "especie":       animal.get("especie", ""), "raca": animal.get("raca", ""),
        "pelagem":       animal.get("pelagem", ""), "nascimento": animal.get("nascimento", ""),
        "sexo":          animal.get("sexo", ""), "chip": animal.get("chip", ""),
        "itens":         itens,
        "total_servicos": f"{total_svc:.2f}".replace(".", ","),
        "total_produtos": f"{total_prod:.2f}".replace(".", ","),
        "total_bruto":    f"{bruto:.2f}".replace(".", ","),
        "total_descontos": f"{total_desc:.2f}".replace(".", ","),
        "total_liquido":  f"{liquido:.2f}".replace(".", ","),
        # Antes ia direto como "pago" no banco, sem perguntar nada.
        # Agora só fica pago se ela marcar isso no formulário.
        "status":         request.form.get("status_pagamento", "pending"),
        "payment_method": request.form.get("forma_pagamento", "").strip() or None,
    }
    return ticket


def register_routes(app):

    # ─── Autenticação (proteção global) ───────────────────────────────────────
    @app.before_request
    def exigir_login():
        if request.endpoint in ENDPOINTS_PUBLICOS:
            return
        # Portal do Tutor: tem login próprio (código no e-mail), ver portal_routes.py.
        if (request.endpoint or "").startswith("portal_"):
            return
        if not session.get("usuario"):
            # Anestesista pelo link da ficha: só os endpoints da ficha dele.
            from .anestesia_link import convidado, convidado_pode
            if convidado():
                if convidado_pode(request.endpoint, request.view_args):
                    return
                flash("Este acesso é só para a ficha anestésica.", "info")
                c = convidado()
                if c:
                    return redirect(url_for("anestesia_ver", caso_id=c["caso"]))
                return redirect(url_for("login"))
            # Vitrine da Atrator (SITE_VITRINE=1): quem não está logado vê o site em vez do login.
            if request.endpoint == "dashboard":
                from .site_vitrine import site_ativo, pagina_inicial
                if site_ativo():
                    return pagina_inicial()
            return redirect(url_for("login", next=request.path))
        # Login da equipe vale no máximo SESSAO_EQUIPE_HORAS (padrão 10h).
        agora = time.time()
        inicio = session.get("login_em")
        if inicio is None:
            session["login_em"] = agora          # sessões abertas antes desta regra
        elif agora - inicio > config.SESSAO_EQUIPE_HORAS * 3600:
            session.pop("usuario", None)
            session.pop("login_em", None)
            flash("Sua sessão expirou. Entre novamente.", "info")
            return redirect(url_for("login", next=request.path))

    @app.context_processor
    def injetar_notificacoes():
        if not session.get("usuario"):
            return {}
        try:
            notif = db.get_notificacoes_pendentes()
        except Exception:
            notif = []
        try:
            # Mapa de execução: o que passou do horário aparece para todo mundo.
            from . import internacao_db
            por_animal = {}
            for d in internacao_db.atrasadas(estender=False):
                por_animal.setdefault(d["internacao_id"], []).append(d)
            avisos = [{
                "icone": "bi-alarm", "atrasado": True, "id_cliente": "",
                "titulo": f"{ds[0]['pet'].title()}{' · box ' + ds[0]['box'] if ds[0]['box'] else ''}: passou do horário",
                "detalhe": ", ".join(f"{d['titulo']} {d['previsto']}" for d in ds[:3]) + ("…" if len(ds) > 3 else ""),
                "url": ("internamento_mapa", {}),
            } for ds in por_animal.values()]
            notif = avisos + list(notif or [])
        except Exception:
            # O sininho não pode derrubar a página se a consulta falhar.
            log.exception("sininho: falha ao ler o mapa de execução")
        return {"notificacoes": notif}

    @app.route("/login", methods=["GET", "POST"])
    def login():
        db.garantir_usuario_padrao()
        if request.method == "POST":
            user = db.verificar_login(request.form.get("username", ""),
                                      request.form.get("senha", ""))
            if user:
                # Perfil e áreas liberadas (webapp/permissoes.py); relidos a cada request.
                try:
                    from . import permissoes, usuarios_db
                    permissoes.preencher_sessao(user, usuarios_db.linha_permissoes(user["id"]))
                    usuarios_db.registrar_acesso(user["id"])
                except Exception:
                    log.exception("login: falha ao carregar as permissões")
                session["usuario"] = user
                session["login_em"] = time.time()
                flash(f"Bem-vinda, {user['nome'] or user['username']}!", "success")
                from .multi_clinica import marcar_local
                proximo = request.args.get("next") or ""
                if not (proximo.startswith("/") and not proximo.startswith("//")):
                    proximo = url_for("dashboard")
                return marcar_local(redirect(proximo))
            # Link único: o e-mail pode ser de outra clínica (cada uma no próprio banco).
            from .multi_clinica import procurar, redirecionar_para
            achou = procurar(request.form.get("username", ""), request.form.get("senha", ""))
            if achou:
                return redirecionar_para(*achou)
            flash("E-mail ou senha incorretos.", "danger")
        from .planos import vitrine
        return render_template("login.html", vit=vitrine())

    @app.route("/logout")
    def logout():
        session.clear()
        flash("Sessão encerrada.", "info")
        resp = redirect(url_for("login"))
        resp.delete_cookie("atravet_clinica")      # link único: volta para o login comum
        return resp

    @app.route("/conta", methods=["GET", "POST"])
    def conta():
        if request.method == "POST":
            atual = request.form.get("senha_atual", "")
            nova  = request.form.get("senha_nova", "")
            conf  = request.form.get("senha_conf", "")
            verif = db.verificar_login(session["usuario"]["username"], atual)
            if not verif:
                flash("Senha atual incorreta.", "danger")
            elif nova != conf:
                flash("A confirmação não confere.", "danger")
            elif len(nova) < 4:
                flash("A nova senha deve ter ao menos 4 caracteres.", "danger")
            else:
                try:
                    db.trocar_senha(
                        session["usuario"]["id"],
                        nova,
                        access_token=session["usuario"].get("auth_access_token") or verif.get("auth_access_token"),
                    )
                    flash("Senha alterada com sucesso!", "success")
                except Exception as exc:
                    flash(f"Nao foi possivel alterar a senha: {exc}", "danger")
            return redirect(url_for("conta"))
        return render_template("conta.html")

    @app.route("/esqueci-senha", methods=["GET", "POST"])
    def solicitar_redefinicao():
        if request.method == "POST":
            username = (request.form.get("username") or "").strip()
            if not username:
                flash("Informe o nome de usuário.", "danger")
                return render_template("esqueci_senha.html")
            try:
                db.solicitar_reset_senha(username, url_for("redefinir_senha", _external=True))
                flash("Se o usuário estiver configurado com e-mail, o link de redefinição foi enviado.", "success")
                return redirect(url_for("login"))
            except Exception as exc:
                flash(str(exc), "danger")
        return render_template("esqueci_senha.html")

    @app.route("/redefinir-senha", methods=["GET", "POST"])
    def redefinir_senha():
        token_hash = (
            request.values.get("token_hash")
            or request.values.get("token")
            or request.args.get("token_hash")
            or request.args.get("token")
            or ""
        ).strip()
        tipo = (request.values.get("type") or request.args.get("type") or "recovery").strip()
        redirect_to = request.args.get("redirect_to") or request.form.get("redirect_to") or ""
        if request.method == "POST":
            senha = request.form.get("senha_nova", "")
            conf = request.form.get("senha_conf", "")
            if not token_hash:
                flash("Link de redefinição inválido ou incompleto.", "danger")
            elif senha != conf:
                flash("A confirmação não confere.", "danger")
            elif len(senha) < 4:
                flash("A nova senha deve ter ao menos 4 caracteres.", "danger")
            else:
                try:
                    db.confirmar_reset_senha(token_hash, senha, tipo=tipo)
                    flash("Senha redefinida com sucesso. Você já pode entrar no sistema.", "success")
                    return redirect(url_for("login"))
                except Exception as exc:
                    flash(str(exc), "danger")
        return render_template(
            "redefinir_senha.html",
            token_hash=token_hash,
            tipo=tipo,
            redirect_to=redirect_to,
        )

    # ─── Dashboard ────────────────────────────────────────────────────────────
    @app.route("/")
    def dashboard():
        inicio, fim, filtro = _periodo_request()
        dados = db.dashboard_overview(inicio, fim)
        try:
            ag_hoje = gestao_db.resumo_agendamentos_hoje()
        except Exception:
            log.exception("resumo de agendamentos indisponível")
            ag_hoje = None
        return render_template(
            "dashboard.html",
            ag_hoje=ag_hoje,
            stats=dados["stats"],
            fin=dados["fin"],
            ultimos=dados["ultimos"],
            retornos=dados.get("retornos", []),
            filtro=filtro,
        )

    @app.route("/financeiro")
    def financeiro():
        inicio, fim, filtro = _periodo_request()
        fin = db.resumo_financeiro(inicio, fim)
        try:
            contas, tot_contas = gestao_db.contas_periodo(inicio, fim)
            categorias = gestao_db.despesas_por_categoria(inicio, fim)
            desp = gestao_db.resumo_despesas(inicio, fim, [m["mes_key"] for m in fin["fluxo"]])
        except Exception:
            log.exception("contas a pagar indisponíveis")
            contas, tot_contas, categorias = [], None, []
            desp = {"total": 0, "pagas": 0, "por_mes": {}}
        # Faturamento já descontando as contas a pagar (lucro = recebido − despesas do mês).
        for m in fin["fluxo"]:
            m["despesa"] = round(desp["por_mes"].get(m["mes_key"], 0), 2)
            m["lucro"] = round(m["valor"] - m["despesa"], 2)
        fin["fluxo_max"] = max([m["valor"] for m in fin["fluxo"]] + [m["despesa"] for m in fin["fluxo"]] + [1])
        fin["despesas"] = round(desp["total"], 2)
        fin["despesas_pagas"] = round(desp["pagas"], 2)
        fin["lucro"] = round(fin["total_recebido"] - desp["total"], 2)
        fin["lucro_previsto"] = round(fin["total_geral"] - desp["total"], 2)
        return render_template("financeiro.html",
                               fin=fin,
                               tickets=db.ultimos_tickets(500, inicio, fim),
                               contas=contas, tot_contas=tot_contas, categorias=categorias,
                               cat_despesa=gestao_db.CATEGORIAS_DESPESA,
                               formas_pag=gestao_db.FORMAS_PAGAMENTO,
                               fornecedores=_fornecedores_ativos(),
                               hoje=date.today().isoformat(),
                               filtro=filtro)

    def _fornecedores_ativos():
        try:
            return gestao_db.listar_fornecedores()
        except Exception:
            log.exception("fornecedores indisponíveis")
            return []

    # ─── Atendimento rápido ───────────────────────────────────────────────────
    @app.route("/ticket/<ticket_id>/status", methods=["POST"])
    def ticket_status(ticket_id):
        novo_status = (request.form.get("status") or "").strip().lower()
        if novo_status not in {"paid", "pending", "cancelled", "draft"}:
            flash("Status inválido para o ticket.", "warning")
            return redirect(request.referrer or url_for("financeiro"))
        forma_pagamento = (request.form.get("forma_pagamento") or "").strip()
        try:
            anterior = (db.get_ticket(ticket_id) or {}).get("status", "")
            db.atualizar_status_ticket(ticket_id, novo_status, forma_pagamento, request.form.get("data_baixa"))
            flash("Status do ticket atualizado.", "success")
            from . import estoque_uso
            if novo_status == "cancelled" and anterior != "cancelled":
                # Ticket cancelado: o que tinha saído do estoque volta.
                estoque_uso.desfazer("ticket", ticket_id, motivo="Ticket cancelado",
                                     usuario=estoque_uso.usuario_atual())
            elif anterior == "cancelled" and novo_status != "cancelled":
                flash("Este ticket estava cancelado e os produtos tinham voltado ao estoque. "
                      "Se eles saíram de novo, abra o ticket em Editar e salve para dar a baixa.", "info")
        except Exception as exc:
            flash(f"Não foi possível atualizar o ticket: {exc}", "danger")
        return redirect(request.referrer or url_for("financeiro"))

    @app.route("/ticket/<ticket_id>/apagar", methods=["POST"])
    def apagar_ticket(ticket_id):
        try:
            apagado = db.apagar_ticket(ticket_id)
            flash("Ticket apagado.", "success")
            try:
                # O que este ticket tinha baixado do estoque da clínica volta.
                from . import estoque_uso as eu
                if eu.itens_ativos("ticket", apagado):
                    eu.desfazer("ticket", apagado, motivo="Ticket apagado", usuario=eu.usuario_atual())
                    flash("Os itens do estoque usados neste ticket voltaram ao estoque.", "info")
            except Exception:
                log.exception("ticket: falha ao devolver o estoque")
                flash("Ticket apagado, mas não consegui devolver os itens ao estoque. Ajuste pelo Estoque da clínica.",
                      "danger")
        except Exception as exc:
            flash(f"Não foi possível apagar o ticket: {exc}", "danger")
        return redirect(request.referrer or url_for("financeiro"))

    @app.route("/atendimento")
    def atendimento():
        q    = request.args.get("q", "").strip()
        acao = request.args.get("acao", "ticket")
        achados = []
        if q:
            achados = db.buscar_clientes_com_animais(q=q, limite=20)
        return render_template("atendimento.html", q=q, acao=acao, achados=achados)

    # ─── Pré-cadastro (link enviado ao cliente) ───────────────────────────────
    @app.route("/pre-cadastros", methods=["GET", "POST"])
    def pre_cadastros():
        if request.method == "POST":
            try:
                token = db.criar_pre_cadastro(request.form.get("apelido"),
                                              request.form.get("data"),
                                              request.form.get("hora"))
                flash("Link gerado! É só copiar e mandar para o cliente.", "success")
                return redirect(url_for("pre_cadastros", novo=token))
            except Exception as exc:
                flash(str(exc), "danger")
                return redirect(url_for("pre_cadastros"))
        try:
            lista = db.listar_pre_cadastros()
        except Exception as exc:
            flash(str(exc), "danger")
            lista = []
        links = {p["token"]: url_for("pre_cadastro_publico", token=p["token"], _external=True)
                 for p in lista}
        return render_template("pre_cadastros.html", lista=lista, links=links,
                               novo=request.args.get("novo", ""), hoje=date.today().isoformat())

    @app.route("/pre-cadastros/<pre_id>/confirmar", methods=["POST"])
    def confirmar_pre_cadastro(pre_id):
        try:
            id_cliente = db.confirmar_pre_cadastro(pre_id)
            flash("Visita lançada no cadastro do cliente.", "success")
            return redirect(url_for("cliente", id_cliente=id_cliente))
        except Exception as exc:
            flash(str(exc), "danger")
            return redirect(url_for("pre_cadastros"))

    @app.route("/pre-cadastros/<pre_id>/apagar", methods=["POST"])
    def apagar_pre_cadastro(pre_id):
        db.apagar_pre_cadastro(pre_id)
        flash("Pré-cadastro removido.", "success")
        return redirect(url_for("pre_cadastros"))

    @app.route("/pre-cadastro/<token>", methods=["GET", "POST"])
    def pre_cadastro_publico(token):
        """Formulário que o cliente recebe — rota pública, sem login."""
        try:
            pre = db.get_pre_cadastro_por_token(token)
        except Exception:
            log.exception("pré-cadastro indisponível")
            pre = None
        if not pre:
            return render_template("pre_cadastro_cliente.html", estado="invalido"), 404
        if pre["status"] != "waiting":
            return render_template("pre_cadastro_cliente.html", estado="usado", pre=pre)

        form = {}
        erro = ""
        if request.method == "POST":
            campos = ("nome", "cpf", "telefone", "email", "cep", "rua", "numero", "bairro", "cidade",
                      "uf", "complemento", "pet", "raca", "idade", "idade_unidade", "obs")
            form = {k: request.form.get(k, "").strip() for k in campos}
            obrigatorios = ("nome", "cpf", "telefone", "rua", "numero", "bairro", "pet")
            if any(not form[k] for k in obrigatorios):
                erro = "Preencha os campos obrigatórios."
            elif not db.cpf_valido(form["cpf"]):
                erro = "CPF inválido. Confira os números."
            elif len(db._so_digitos(form["telefone"])) < 10:
                erro = "Informe o WhatsApp com DDD."
            elif form["email"] and not portal_db.email_valido(form["email"]):
                erro = "E-mail inválido. Confira ou deixe em branco."
            else:
                try:
                    db.responder_pre_cadastro(token, form)
                    from . import atividades
                    atividades.registrar(
                        "pre_cadastro", f"{form['nome']} respondeu o pré-cadastro",
                        detalhe=f"Pet: {form['pet']} · visita {pre['visit_date'].strftime('%d/%m/%Y')}",
                        link=("pre_cadastros", {}))
                    quando = pre["visit_date"].strftime("%d/%m/%Y") + (
                        f" às {pre['visit_time'].strftime('%H:%M')}" if pre.get("visit_time") else "")
                    msg_tutor = (f"Olá! Sou {form['nome']} e acabei de preencher o cadastro "
                                 f"do(a) {form['pet']} para a visita de {quando}.")
                    whatsapp.avisar_clinica(
                        f"🐾 *Pré-cadastro respondido*\n{form['nome']} ({form['telefone']}) preencheu o "
                        f"cadastro do(a) *{form['pet']}* para a visita de *{quando}*.\n"
                        f"Endereço: {form['rua']}, {form['numero']} · {form['bairro']}\n"
                        + (f"Motivo: {form['obs']}\n" if form.get("obs") else "")
                        + "Entre em contato para confirmar.",
                        assunto=f"Pré-cadastro respondido: {form['pet']} ({quando})")
                    return render_template("pre_cadastro_cliente.html", estado="ok", pre=pre,
                                           nome=form["nome"].split()[0], pet=form["pet"],
                                           link_whatsapp=whatsapp.link_clinica(msg_tutor))
                except ValueError:
                    return render_template("pre_cadastro_cliente.html", estado="usado", pre=pre)
                except Exception:
                    log.exception("falha ao gravar pré-cadastro")
                    erro = "Não foi possível enviar agora. Tente novamente em instantes."
        return render_template("pre_cadastro_cliente.html", estado="form", pre=pre,
                               form=form, erro=erro)

    # ─── Clientes ─────────────────────────────────────────────────────────────
    @app.route("/clientes")
    def clientes():
        q       = request.args.get("q", "").strip()
        pagina  = int(request.args.get("p", 1))
        por_pag = 50
        offset  = (pagina - 1) * por_pag
        clientes, total = db.buscar_clientes_paginado(q=q, limite=por_pag, offset=offset)
        return render_template("clientes.html",
                               clientes=clientes,
                               q=q, pagina=pagina,
                               paginas=(total + por_pag - 1) // por_pag)

    @app.route("/clientes/novo", methods=["GET", "POST"])
    def novo_cliente():
        acao = _acao_fluxo()
        fluxo = {"acao": acao, "acao_rotulo": ACAO_DESTINO[acao][1] if acao else ""}
        if request.method == "POST":
            dados = {k: request.form.get(k, "").strip()
                     for k in ("nome", "cpf", "celular", "telefone",
                               "email", "endereco", "numero", "bairro", "cidade", "estado", "cep", "nascimento", "observacao")}
            if not dados["nome"]:
                flash("Nome é obrigatório.", "danger")
                return render_template("novo_cliente.html", form=dados, **fluxo)
            id_novo = db.inserir_cliente(dados)
            flash(f"Cliente '{dados['nome']}' cadastrado!", "success")
            if acao:
                flash("Agora cadastre o pet.", "info")
                return redirect(url_for("novo_animal", id_cliente=f"new_{id_novo}", acao=acao))
            return redirect(url_for("cliente", id_cliente=f"new_{id_novo}"))
        # Vindo da busca, o nome digitado já entra no cadastro.
        return render_template("novo_cliente.html", form={"nome": (request.args.get("nome") or "").strip()}, **fluxo)

    @app.route("/clientes/<id_cliente>/editar", methods=["GET", "POST"])
    def editar_cliente(id_cliente):
        if request.method == "POST":
            dados = {k: request.form.get(k, "").strip()
                     for k in ("nome", "cpf", "celular", "telefone",
                               "email", "endereco", "numero", "bairro", "cidade", "estado", "cep", "nascimento", "observacao")}
            if not dados["nome"]:
                flash("Nome é obrigatório.", "danger")
                return render_template("novo_cliente.html", form=dados,
                                       editando=True, id_cliente=id_cliente)
            try:
                db.atualizar_cliente(id_cliente, dados)
                flash("Cliente atualizado!", "success")
                return redirect(url_for("cliente", id_cliente=id_cliente))
            except Exception as exc:
                flash(str(exc), "danger")
                return render_template("novo_cliente.html", form=dados,
                                       editando=True, id_cliente=id_cliente)
        cliente_dados = db.get_cliente(id_cliente)
        if not cliente_dados:
            flash("Cliente não encontrado.", "warning")
            return redirect(url_for("clientes"))
        return render_template("novo_cliente.html", form=cliente_dados,
                               editando=True, id_cliente=id_cliente)

    @app.route("/clientes/<id_cliente>")
    def cliente(id_cliente):
        secao     = request.args.get("secao", "")
        id_animal = request.args.get("animal", "")
        registros = []
        if secao and id_animal:
            if secao == "consultas":
                registros = db.get_consultas_animal(id_cliente, id_animal)
            elif secao == "anexos":
                pass   # anexos vêm de portal_db.listar_anexos (abaixo)
            elif secao in ("receituario", "requisicoes"):
                # Renderizados a partir de `receitas_criadas` / `requisicoes`;
                # `registros` não é usado, então evitamos uma query inútil.
                pass
            else:
                registros = db.get_registros_animal(id_cliente, id_animal, secao)
        anexos = []
        if secao == "anexos" and id_animal:
            try:
                animal_row = db._resolve_animal_pg(id_animal)
                anexos = portal_db.listar_anexos(animal_row["id"]) if animal_row else []
            except Exception:
                log.exception("anexos indisponíveis")
        receitas_criadas = []
        if secao == "receituario" and id_animal:
            receitas_criadas = db.get_receitas_animal(id_cliente, id_animal)
        requisicoes = []
        if secao == "requisicoes" and id_animal:
            try:
                from .requisicoes import do_pet
                requisicoes = do_pet(id_cliente, id_animal)
            except Exception:
                log.exception("requisições indisponíveis")
        tickets_imp, tickets_novos = db.get_tickets_cliente(id_cliente)
        try:
            portal_cfg = portal_db.get_config_cliente(id_cliente)
        except Exception:
            log.exception("portal: configuração do cliente indisponível")
            portal_cfg = None
        animais = db.get_animais_cliente(id_cliente)
        try:
            fotos_pets = portal_db.versoes_fotos([a.get("id_animal") for a in animais])
        except Exception:
            log.exception("fotos dos pets indisponíveis")
            fotos_pets = {}
        portal_convite = session.get("portal_convite")
        if portal_convite and portal_convite.get("cliente") == str(id_cliente):
            session.pop("portal_convite", None)
        else:
            portal_convite = None
        cliente_d = db.get_cliente(id_cliente)
        visitas = db.get_visitas_cliente(id_cliente)
        extras = _cliente_extras(id_cliente, cliente_d, animais, visitas, tickets_novos)
        return render_template("cliente.html", **extras,
                               portal_cfg=portal_cfg, portal_convite=portal_convite, anexos=anexos, portal_secoes=portal_db.SECOES_OPCIONAIS,
                               cliente=cliente_d,
                               id_cliente=id_cliente,
                               animais=animais, fotos_pets=fotos_pets,
                               secoes=SECOES, secao_ativa=secao,
                               id_animal_ativo=id_animal, registros=registros,
                               receitas_criadas=receitas_criadas, requisicoes=requisicoes,
                               tickets_imp=tickets_imp, tickets_novos=tickets_novos,
                               orcamentos=db.get_orcamentos_cliente(id_cliente),
                               visitas=visitas)

    @app.route("/clientes/<id_cliente>/apagar", methods=["POST"])
    def apagar_cliente(id_cliente):
        try:
            nome = db.apagar_cliente(id_cliente)
            flash(f"Cliente '{nome}' apagado.", "success")
            return redirect(url_for("clientes"))
        except Exception as exc:
            flash(str(exc), "danger")
            return redirect(url_for("cliente", id_cliente=id_cliente))

    # ─── Animais ──────────────────────────────────────────────────────────────
    @app.route("/clientes/<id_cliente>/novo-animal", methods=["GET", "POST"])
    def novo_animal(id_cliente):
        cliente_dados = db.get_cliente(id_cliente)
        acao = _acao_fluxo()
        fluxo = {"acao": acao, "acao_rotulo": ACAO_DESTINO[acao][1] if acao else ""}
        if request.method == "POST":
            dados = {k: request.form.get(k, "").strip()
                     for k in ("nome", "especie", "raca", "sexo",
                               "nascimento", "pelagem", "chip", "castrado", "observacao",
                               "idade_modo", "idade_anos", "idade_meses", "idade_dias")}
            dados["id_cliente"] = id_cliente
            if dados.get("idade_modo") == "aproximada" and not _idade_aproximada_preenchida(dados):
                flash("Preencha a idade aproximada antes de salvar o animal.", "danger")
                return render_template("novo_animal.html", cliente=cliente_dados,
                                       id_cliente=id_cliente, form=dados, **fluxo)
            if not dados["nome"]:
                flash("Nome do animal é obrigatório.", "danger")
                return render_template("novo_animal.html", cliente=cliente_dados,
                                       id_cliente=id_cliente, form=dados, **fluxo)
            id_animal_novo = db.inserir_animal(dados)
            flash(f"Animal '{dados['nome']}' cadastrado!", "success")
            if acao:
                return redirect(url_for(ACAO_DESTINO[acao][0], id_cliente=id_cliente, id_animal=id_animal_novo))
            return redirect(url_for("cliente", id_cliente=id_cliente))
        return render_template("novo_animal.html", cliente=cliente_dados,
                               id_cliente=id_cliente, form={}, **fluxo)

    @app.route("/clientes/<id_cliente>/animais/<id_animal>/editar", methods=["GET", "POST"])
    def editar_animal(id_cliente, id_animal):
        cliente_dados = db.get_cliente(id_cliente)
        if request.method == "POST":
            dados = {k: request.form.get(k, "").strip()
                     for k in ("nome", "especie", "raca", "sexo",
                               "nascimento", "pelagem", "chip", "castrado", "observacao",
                               "idade_modo", "idade_anos", "idade_meses", "idade_dias")}
            if dados.get("idade_modo") == "aproximada" and not _idade_aproximada_preenchida(dados):
                flash("Preencha a idade aproximada antes de salvar o animal.", "danger")
                return render_template("novo_animal.html", cliente=cliente_dados,
                                       id_cliente=id_cliente, id_animal=id_animal,
                                       form=dados, editando=True)
            if not dados["nome"]:
                flash("Nome do animal é obrigatório.", "danger")
                return render_template("novo_animal.html", cliente=cliente_dados,
                                       id_cliente=id_cliente, id_animal=id_animal,
                                       form=dados, editando=True)
            try:
                db.atualizar_animal(id_animal, dados)
                flash(f"Animal '{dados['nome']}' atualizado!", "success")
                return redirect(url_for("cliente", id_cliente=id_cliente, animal=id_animal))
            except Exception as exc:
                flash(str(exc), "danger")
                return render_template("novo_animal.html", cliente=cliente_dados,
                                       id_cliente=id_cliente, id_animal=id_animal,
                                       form=dados, editando=True)
        animais = db.get_animais_cliente(id_cliente)
        animal  = next((a for a in animais
                        if str(a.get("id_animal") or a.get("id", "")) == str(id_animal)), None)
        if not animal:
            flash("Animal não encontrado.", "warning")
            return redirect(url_for("cliente", id_cliente=id_cliente))
        form = {
            **animal,
            "nome": animal.get("nome_animal") or animal.get("nome", ""),
            "castrado": "sim" if animal.get("castrado") is True else ("nao" if animal.get("castrado") is False else ""),
            "idade_modo": "exata",
            **_idade_para_campos(animal.get("nascimento")),
        }
        return render_template("novo_animal.html", cliente=cliente_dados,
                               id_cliente=id_cliente, id_animal=id_animal,
                               form=form, editando=True)

    @app.route("/clientes/<id_cliente>/animais/<id_animal>/apagar", methods=["POST"])
    def apagar_animal(id_cliente, id_animal):
        try:
            nome = db.apagar_animal(id_animal)
            flash(f"Animal '{nome}' apagado.", "success")
        except Exception as exc:
            flash(str(exc), "danger")
        return redirect(url_for("cliente", id_cliente=id_cliente))

    # ─── Registros médicos ────────────────────────────────────────────────────
    def _render_consulta_form(consulta, cliente, animal, consultas_anteriores=None):
        from . import estoque_uso as eu
        return render_template(
            "nova_consulta.html",
            cliente=cliente,
            animal=animal,
            id_cliente=cliente.get("id_cliente") if cliente else "",
            id_animal=animal.get("id_animal") if animal else "",
            consulta=consulta,
            consultas_anteriores=consultas_anteriores or [],
            estoque=eu.produtos_clinica(),
            uso_itens=eu.itens_ativos("consulta", consulta.get("id")) if consulta.get("id") else [],
        )

    def _consulta_estoque(consulta_id, dados, animal):
        """Baixa (ou ajusta) no estoque da clínica o que foi usado na consulta.
        Consulta cancelada devolve tudo. Devolve False se o formulário do estoque
        tinha erro (a consulta já está salva; a tela de edição mostra o aviso)."""
        from . import estoque_uso as eu
        cancelada = dados.get("acao") == "cancelar" or (
            dados.get("acao") == "salvar" and (dados.get("status") or "").lower() == "cancelled")
        try:
            usos = [] if cancelada else eu.ler_form(request.form)
            eu.avisar(eu.sincronizar(
                "consulta", consulta_id, usos,
                pet=(animal or {}).get("nome_animal") or (animal or {}).get("nome") or "",
                usuario=eu.usuario_atual(), cliente=dados.get("id_cliente"), animal=dados.get("id_animal"),
                motivo="Consulta cancelada" if cancelada else "Consulta alterada"))
            return True
        except ValueError as e:
            flash(f"Consulta salva, mas o estoque não foi baixado: {e}", "warning")
        except Exception:
            log.exception("consulta: falha na baixa do estoque")
            flash("Consulta salva, mas não consegui dar baixa no estoque. Salve de novo para tentar.", "danger")
        return False

    @app.route("/clientes/<id_cliente>/animais/<id_animal>/consulta", methods=["GET", "POST"])
    def nova_consulta(id_cliente, id_animal):
        cliente = db.get_cliente(id_cliente)
        animais = db.get_animais_cliente(id_cliente)
        animal = next((a for a in animais if str(a.get("id_animal") or a.get("id", "")) == str(id_animal)), {})
        if request.method == "POST":
            dados = _consulta_form_data()
            dados["id_cliente"] = id_cliente
            dados["id_animal"] = id_animal
            consulta_id = db.salvar_consulta(dados)
            flash("Consulta salva com sucesso!", "success")
            estoque_ok = _consulta_estoque(consulta_id, dados, animal)
            if dados["acao"] == "finalizar" and estoque_ok:
                return redirect(url_for("ver_consulta", consulta_id=consulta_id))
            return redirect(url_for("editar_consulta", consulta_id=consulta_id))
        # Consultas anteriores deste animal (completas) para reaproveitar
        consultas_anteriores = []
        for c in db.get_consultas_animal(id_cliente, id_animal):
            full = db.get_consulta(c.get("id"))
            if full:
                consultas_anteriores.append(_consulta_prefill(full))
        return _render_consulta_form(_consulta_blank(cliente, animal), cliente, animal,
                                     consultas_anteriores)

    @app.route("/consultas/<consulta_id>", methods=["GET", "POST"])
    def editar_consulta(consulta_id):
        consulta = db.get_consulta(consulta_id)
        if not consulta:
            flash("Consulta não encontrada.", "warning")
            return redirect(url_for("dashboard"))
        cliente = consulta.get("cliente") or db.get_cliente(consulta.get("id_cliente"))
        animal = consulta.get("animal") or {}
        if request.method == "POST":
            dados = _consulta_form_data()
            dados["id"] = consulta_id
            dados["id_cliente"] = consulta.get("id_cliente")
            dados["id_animal"] = consulta.get("id_animal")
            consulta_id = db.salvar_consulta(dados)
            flash("Consulta atualizada!", "success")
            if not _consulta_estoque(consulta_id, dados, animal):
                return redirect(url_for("editar_consulta", consulta_id=consulta_id))
            if dados["acao"] == "finalizar":
                return redirect(url_for("ver_consulta", consulta_id=consulta_id))
            if dados["acao"] == "cancelar":
                return redirect(url_for("cliente", id_cliente=dados["id_cliente"], animal=dados["id_animal"], secao="consultas"))
            return redirect(url_for("editar_consulta", consulta_id=consulta_id))
        return _render_consulta_form(consulta, cliente, animal)

    @app.route("/consultas/<consulta_id>/ver")
    def ver_consulta(consulta_id):
        consulta = db.get_consulta(consulta_id)
        if not consulta:
            flash("Consulta não encontrada.", "warning")
            return redirect(url_for("dashboard"))
        cliente = consulta.get("cliente") or db.get_cliente(consulta.get("id_cliente"))
        animal = consulta.get("animal") or {}
        return render_template(
            "consulta_print.html",
            **pdf_context(
                consulta=consulta,
                cliente=cliente,
                animal=animal,
                animal_idade=_idade_texto(animal.get("nascimento")),
                clinica=config.CLINICA,
            ),
        )

    @app.route("/consultas/<consulta_id>/pdf")
    def consulta_pdf(consulta_id):
        consulta = db.get_consulta(consulta_id)
        if not consulta:
            flash("Consulta não encontrada.", "warning")
            return redirect(url_for("dashboard"))
        cliente = consulta.get("cliente") or db.get_cliente(consulta.get("id_cliente"))
        animal = consulta.get("animal") or {}
        return render_pdf_response(
            "consulta_print.html",
            f"consulta-{consulta_id}.pdf",
            **pdf_context(
                consulta=consulta,
                cliente=cliente,
                animal=animal,
                animal_idade=_idade_texto(animal.get("nascimento")),
                clinica=config.CLINICA,
            ),
        )

    @app.route("/clientes/<id_cliente>/animais/<id_animal>/novo-registro",
               methods=["GET", "POST"])
    def novo_registro(id_cliente, id_animal):
        cliente_dados = db.get_cliente(id_cliente)
        # "tipo" aqui é sempre a mesma chave (plural) usada em SECOES/nas abas
        # do cliente — ex.: "pesagens", "vacinas". Nada de tirar/adicionar "s"
        # na mão: isso já causou registros de pesagem indo parar em anotações.
        tipo = request.args.get("tipo", "consultas")
        if request.method == "GET" and tipo == "consultas":
            return redirect(url_for("nova_consulta", id_cliente=id_cliente, id_animal=id_animal))
        from . import estoque_uso as eu
        if request.method == "POST":
            tipo  = request.form.get("tipo", tipo)
            dados = {k: request.form.get(k, "").strip()
                     for k in ("data", "descricao", "veterinario", "observacao")}
            dados.update({"tipo": tipo, "id_cliente": id_cliente,
                          "id_animal": id_animal, "arquivo": ""})
            # Vacina: pode sair do estoque da clínica (1 dose ou o que informar).
            usos = []
            if tipo == "vacinas":
                try:
                    usos = eu.ler_form(request.form)
                except ValueError as e:
                    flash(str(e), "warning")
                    return render_template("novo_registro.html", cliente=cliente_dados,
                                           id_cliente=id_cliente, id_animal=id_animal,
                                           tipo=tipo, tipos=SECOES, form=request.form,
                                           estoque=eu.produtos_clinica("vacinas"))
                if usos and not dados["descricao"]:
                    dados["descricao"] = usos[0]["nome"]
                lotes = [f"Lote {u['lote']}" for u in usos if u.get("lote")]
                if lotes and not any(l.lower() in dados["observacao"].lower() for l in lotes):
                    dados["observacao"] = " · ".join(filter(None, [dados["observacao"], ", ".join(lotes)]))
            arquivo = request.files.get("arquivo")
            if arquivo and arquivo.filename:
                pasta = os.path.join(config.OUTPUT_DIR, "exames_pdf")
                os.makedirs(pasta, exist_ok=True)
                caminho = os.path.join(pasta, f"manual_{id_cliente}_{id_animal}_{arquivo.filename}")
                arquivo.save(caminho)
                dados["arquivo"] = caminho
            novo_id = db.inserir_registro(dados)
            flash("Registro adicionado!", "success")
            if usos and novo_id:
                try:
                    animal = next((a for a in db.get_animais_cliente(id_cliente)
                                   if str(a.get("id_animal") or a.get("id", "")) == str(id_animal)), {})
                    eu.avisar(eu.sincronizar("vacina", novo_id, usos,
                                             pet=animal.get("nome_animal") or animal.get("nome") or "",
                                             usuario=eu.usuario_atual(), cliente=id_cliente, animal=id_animal))
                    flash("Baixa feita no estoque da clínica: " + ", ".join(
                        f"{u['nome']} ({eu.fmt(u['qtd'])} {u['unidade']})" for u in usos) + ".", "info")
                except Exception:
                    log.exception("vacina: falha na baixa do estoque")
                    flash("Vacina registrada, mas não consegui dar baixa no estoque. Lance o uso pelo Estoque da clínica.",
                          "danger")
            return redirect(url_for("cliente", id_cliente=id_cliente,
                                    animal=id_animal, secao=tipo))
        return render_template("novo_registro.html", cliente=cliente_dados,
                               id_cliente=id_cliente, id_animal=id_animal,
                               tipo=tipo, tipos=SECOES,
                               form={"descricao": (request.args.get("descricao") or "")[:200]},
                               estoque=eu.produtos_clinica("vacinas"))

    # ─── Tickets ──────────────────────────────────────────────────────────────
    @app.route("/clientes/<id_cliente>/animais/<id_animal>/ticket",
               methods=["GET", "POST"])
    def novo_ticket(id_cliente, id_animal):
        cliente_dados = db.get_cliente(id_cliente)
        animais = db.get_animais_cliente(id_cliente)
        animal  = next((a for a in animais
                        if str(a.get("id_animal") or a.get("id", "")) == str(id_animal)), {})

        from . import estoque_uso as eu
        if request.method == "POST":
            ticket = _ticket_do_form(cliente_dados, animal, id_cliente, id_animal)
            try:
                # Confere os itens do estoque antes de gravar (nada é salvo se algo estiver errado).
                usos = eu.itens_do_ticket(ticket)
            except ValueError as e:
                flash(str(e), "warning")
                return render_template("novo_ticket.html", cliente=cliente_dados, animal=animal,
                                       id_cliente=id_cliente, id_animal=id_animal,
                                       servicos=db.get_servicos(), tickets_anteriores=[],
                                       rascunho=ticket, estoque=eu.produtos_clinica())
            ticket["id"] = db.proximo_id_ticket()
            saved_ticket_id = db.salvar_ticket(ticket)
            ticket["id"] = saved_ticket_id or ticket["id"]
            if usos and saved_ticket_id:
                try:
                    eu.avisar(eu.sincronizar("ticket", saved_ticket_id, usos,
                                             pet=ticket.get("nome_animal"), usuario=eu.usuario_atual(),
                                             cliente=id_cliente, animal=id_animal))
                except Exception:
                    log.exception("ticket: falha na baixa do estoque")
                    flash("Ticket salvo, mas não consegui dar baixa no estoque. Edite o ticket para tentar de novo.",
                          "danger")
            return render_template("ticket.html", **pdf_context(ticket=ticket, clinica=config.CLINICA))

        # Tickets anteriores deste animal (com itens) para reaproveitar
        _, tickets_cli = db.get_tickets_cliente(id_cliente)
        tickets_anteriores = []
        for t in tickets_cli:
            full = db.get_ticket(t.get("id"))
            if full and str(full.get("id_animal")) == str(id_animal) and full.get("itens"):
                tickets_anteriores.append({
                    "id":    full.get("id"),
                    "data":  full.get("data", ""),
                    "total": full.get("total_liquido", ""),
                    "itens": full.get("itens", []),
                })
        return render_template("novo_ticket.html", cliente=cliente_dados, animal=animal,
                               id_cliente=id_cliente, id_animal=id_animal,
                               servicos=db.get_servicos(),
                               tickets_anteriores=tickets_anteriores,
                               estoque=eu.produtos_clinica())

    # ─── Orçamentos ───────────────────────────────────────────────────────────
    @app.route("/clientes/<id_cliente>/animais/<id_animal>/orcamento",
               methods=["GET", "POST"])
    def novo_orcamento(id_cliente, id_animal):
        cliente_dados = db.get_cliente(id_cliente)
        animais = db.get_animais_cliente(id_cliente)
        animal  = next((a for a in animais
                        if str(a.get("id_animal") or a.get("id", "")) == str(id_animal)), {})

        if request.method == "POST":
            itens, total_svc, total_prod, total_desc = [], 0.0, 0.0, 0.0
            campos = zip(request.form.getlist("descricao[]"),
                         request.form.getlist("tipo_svc[]"),
                         request.form.getlist("qtd[]"),
                         request.form.getlist("valor[]"),
                         request.form.getlist("desconto[]"))
            for desc, tp, qtd, val, desc_val in campos:
                if not desc.strip():
                    continue
                try:
                    v = float(val.replace(",", ".") or 0)
                    q = int(qtd or 1)
                    d = float(desc_val.replace(",", ".") or 0)
                    bruto_item = v * q
                    sub = bruto_item - d
                    if tp == "produto":
                        total_prod += bruto_item
                    else:
                        total_svc += bruto_item
                    total_desc += d
                    itens.append({"descricao": desc, "tipo": tp, "qtd": q,
                                  "valor": f"{v:.2f}".replace(".", ","),
                                  "desconto": f"{d:.2f}".replace(".", ","),
                                  "subtotal": f"{sub:.2f}".replace(".", ",")})
                except (ValueError, TypeError):
                    continue

            bruto   = total_svc + total_prod
            liquido = bruto - total_desc
            c = cliente_dados or {}
            orcamento = {
                "id":            db.proximo_id_ticket(),
                "data":          request.form.get("data", date.today().strftime("%d/%m/%Y")),
                "veterinario":   request.form.get("veterinario", ""),
                "id_cliente":    id_cliente, "id_animal": id_animal,
                "nome_cliente":  c.get("nome", ""), "cpf": c.get("cpf", ""),
                "celular":       c.get("celular", ""), "email": c.get("email", ""),
                "endereco":      c.get("endereco", ""), "cidade": c.get("cidade", ""),
                "nome_animal":   animal.get("nome_animal") or animal.get("nome", ""),
                "especie":       animal.get("especie", ""), "raca": animal.get("raca", ""),
                "pelagem":       animal.get("pelagem", ""), "nascimento": animal.get("nascimento", ""),
                "sexo":          animal.get("sexo", ""), "chip": animal.get("chip", ""),
                "itens":         itens,
                "total_servicos": f"{total_svc:.2f}".replace(".", ","),
                "total_produtos": f"{total_prod:.2f}".replace(".", ","),
                "total_bruto":    f"{bruto:.2f}".replace(".", ","),
                "total_descontos": f"{total_desc:.2f}".replace(".", ","),
                "total_liquido":  f"{liquido:.2f}".replace(".", ","),
                "record_type":   "budget",
            }
            saved_id = db.salvar_ticket(orcamento)
            orcamento["id"] = saved_id or orcamento["id"]
            return render_template("ticket.html", **pdf_context(ticket=orcamento, clinica=config.CLINICA))

        # Orçamentos anteriores deste animal (com itens) para reaproveitar
        orcamentos_cli = db.get_orcamentos_cliente(id_cliente)
        orcamentos_anteriores = []
        for o in orcamentos_cli:
            full = db.get_ticket(o.get("id"))
            if full and str(full.get("id_animal")) == str(id_animal) and full.get("itens"):
                orcamentos_anteriores.append({
                    "id":    full.get("id"),
                    "data":  full.get("data", ""),
                    "total": full.get("total_liquido", ""),
                    "itens": full.get("itens", []),
                })
        return render_template("novo_orcamento.html", cliente=cliente_dados, animal=animal,
                               id_cliente=id_cliente, id_animal=id_animal,
                               servicos=db.get_servicos(),
                               orcamentos_anteriores=orcamentos_anteriores)

    @app.route("/ticket/<ticket_id>")
    def ver_ticket(ticket_id):
        ticket = db.get_ticket(ticket_id)
        if not ticket:
            flash("Ticket não encontrado.", "warning")
            return redirect(url_for("dashboard"))
        return render_template("ticket.html", **pdf_context(ticket=ticket, clinica=config.CLINICA))

    @app.route("/ticket/<ticket_id>/editar", methods=["GET", "POST"])
    def editar_ticket(ticket_id):
        atual = db.get_ticket(ticket_id)
        if not atual:
            flash("Ticket não encontrado.", "warning")
            return redirect(url_for("financeiro"))
        if atual.get("record_type") == "budget":
            from .permissoes import pode
            if not pode("editar_lancados"):
                flash("Seu usuário não pode editar orçamentos. Peça ao administrador para liberar "
                      "“Editar lançamentos” em Usuários e permissões.", "warning")
                return redirect(url_for("cliente", id_cliente=atual["id_cliente"]))
        id_cliente, id_animal = atual["id_cliente"], atual["id_animal"]
        cliente_dados = db.get_cliente(id_cliente)
        animal = next((a for a in db.get_animais_cliente(id_cliente)
                       if str(a.get("id_animal") or "") == str(id_animal)), {})
        from . import estoque_uso as eu
        # Orçamento não mexe no estoque (não foi feito ainda).
        com_estoque = atual.get("record_type") != "budget"
        if request.method == "POST":
            ticket = _ticket_do_form(cliente_dados, animal, id_cliente, id_animal)
            try:
                usos = eu.itens_do_ticket(ticket) if com_estoque else []
                db.atualizar_ticket(ticket_id, ticket)
                if com_estoque:
                    try:
                        # Ajusta só a diferença: devolve o que mudou e baixa o novo.
                        eu.avisar(eu.sincronizar("ticket", atual["id"], usos,
                                                 pet=ticket.get("nome_animal"), usuario=eu.usuario_atual(),
                                                 cliente=id_cliente, animal=id_animal, motivo="Ticket alterado"))
                    except Exception:
                        log.exception("ticket: falha ao ajustar o estoque")
                        flash("Ticket salvo, mas não consegui ajustar o estoque. Tente salvar de novo.", "danger")
                flash("Ticket atualizado.", "success")
                return redirect(url_for("ver_ticket", ticket_id=ticket_id))
            except ValueError as e:
                flash(str(e), "warning")
                atual = {**atual, "itens": ticket.get("itens", [])}
            except Exception:
                log.exception("falha ao editar ticket")
                flash("Não foi possível salvar as alterações.", "danger")
        else:
            atual["itens"] = eu.estoque_das_linhas_ticket(atual["id"], atual.get("itens") or [])
            try:
                from . import comissoes_db
                atual["itens"] = comissoes_db.profissional_das_linhas(atual["id"], atual["itens"])
            except Exception:
                log.exception("ticket: falha ao ler o profissional das linhas")
        return render_template("novo_ticket.html", cliente=cliente_dados, animal=animal,
                               id_cliente=id_cliente, id_animal=id_animal,
                               servicos=db.get_servicos(), tickets_anteriores=[], edicao=atual,
                               estoque=eu.produtos_clinica() if com_estoque else [],
                               ja_usado=eu.itens_ativos("ticket", atual["id"]) if com_estoque else [])

    @app.route("/ticket/<ticket_id>/pdf")
    def ticket_pdf(ticket_id):
        ticket = db.get_ticket(ticket_id)
        if not ticket:
            flash("Ticket não encontrado.", "warning")
            return redirect(url_for("dashboard"))
        return render_pdf_response(
            "ticket.html",
            f"ticket-{ticket_id}.pdf",
            **pdf_context(ticket=ticket, clinica=config.CLINICA),
        )

    # ─── Receitas ─────────────────────────────────────────────────────────────
    @app.route("/clientes/<id_cliente>/animais/<id_animal>/receita",
               methods=["GET", "POST"])
    def nova_receita(id_cliente, id_animal):
        cliente_dados = db.get_cliente(id_cliente)
        animais = db.get_animais_cliente(id_cliente)
        animal  = next((a for a in animais
                        if str(a.get("id_animal") or a.get("id", "")) == str(id_animal)), {})
        if request.method == "POST":
            dados = {
                "id_cliente": id_cliente, "id_animal": id_animal,
                "tipo":        request.form.get("tipo", "simples"),
                "data":        request.form.get("data", date.today().strftime("%d/%m/%Y")),
                "veterinario": request.form.get("veterinario", "").strip(),
                "crmv":        request.form.get("crmv", "").strip(),
                "uso_oral":    request.form.get("uso_oral", "").strip(),
                "uso_topico":  request.form.get("uso_topico", "").strip(),
                "observacao":  request.form.get("observacao", "").strip(),
                "mapa":        request.form.get("mapa", "").strip()[:40],
            }
            _lembrar_mapa(dados["mapa"])
            rid = db.salvar_receita(dados)
            dados["id"] = rid
            # Salvar como receita personalizada (modelo reutilizável)?
            if request.form.get("salvar_template"):
                nome_tpl = request.form.get("template_nome", "").strip()
                try:
                    db.salvar_receita_template(nome_tpl, dados)
                    flash(f"Receita personalizada '{nome_tpl}' salva!", "success")
                except Exception as exc:
                    flash(f"Receita criada, mas não consegui salvar o modelo: {exc}", "warning")
            flash("Receita criada! Abrindo para impressão...", "success")
            return redirect(url_for("ver_receita", receita_id=rid))
        receitas_anteriores = db.get_receitas_animal(id_cliente, id_animal)
        receitas_personalizadas = db.get_receita_templates()
        return render_template("nova_receita.html", cliente=cliente_dados,
                               animal=animal, id_cliente=id_cliente, id_animal=id_animal,
                               receitas_anteriores=receitas_anteriores,
                               receitas_personalizadas=receitas_personalizadas,
                               medicamentos=db.get_medicamentos_recentes(), mapa_padrao=_mapa_padrao())

    @app.route("/receita/<receita_id>/editar", methods=["GET", "POST"])
    def editar_receita(receita_id):
        receita = db.get_receita(receita_id)
        if not receita:
            flash("Receita não encontrada.", "warning")
            return redirect(url_for("dashboard"))
        id_cliente = receita["id_cliente"]
        id_animal  = receita["id_animal"]
        cliente_dados = db.get_cliente(id_cliente)
        animais = db.get_animais_cliente(id_cliente)
        animal  = next((a for a in animais
                        if str(a.get("id_animal") or a.get("id", "")) == str(id_animal)), {})
        if request.method == "POST":
            dados = {
                "tipo":        request.form.get("tipo", "simples"),
                "data":        request.form.get("data", date.today().strftime("%d/%m/%Y")),
                "veterinario": request.form.get("veterinario", "").strip(),
                "crmv":        request.form.get("crmv", "").strip(),
                "uso_oral":    request.form.get("uso_oral", "").strip(),
                "uso_topico":  request.form.get("uso_topico", "").strip(),
                "observacao":  request.form.get("observacao", "").strip(),
                "mapa":        request.form.get("mapa", "").strip()[:40],
            }
            _lembrar_mapa(dados["mapa"])
            db.atualizar_receita(receita_id, dados)
            flash("Receita atualizada!", "success")
            # A caixinha "Salvar como receita personalizada" também vale ao editar.
            if request.form.get("salvar_template"):
                nome_tpl = request.form.get("template_nome", "").strip()
                try:
                    db.salvar_receita_template(nome_tpl, dados)
                    flash(f"Receita personalizada '{nome_tpl}' salva!", "success")
                except Exception as exc:
                    flash(f"Receita atualizada, mas não consegui salvar o modelo: {exc}", "warning")
            return redirect(url_for("ver_receita", receita_id=receita_id))
        return render_template("nova_receita.html", cliente=cliente_dados,
                               animal=animal, id_cliente=id_cliente, id_animal=id_animal,
                               receitas_anteriores=None, receitas_personalizadas=db.get_receita_templates(),
                               editando=True, receita=receita,
                               medicamentos=db.get_medicamentos_recentes(), mapa_padrao=_mapa_padrao())

    @app.route("/receitas-personalizadas")
    def receitas_personalizadas():
        return render_template("receitas_personalizadas.html",
                               templates=db.get_receita_templates())

    def _receita_template_form_data():
        return {k: request.form.get(k, "").strip()
                for k in ("nome", "tipo", "veterinario", "crmv",
                          "uso_oral", "uso_topico", "observacao")}

    @app.route("/receitas-personalizadas/nova", methods=["GET", "POST"])
    def nova_receita_personalizada():
        if request.method == "POST":
            dados = _receita_template_form_data()
            try:
                db.salvar_receita_template(dados.get("nome"), dados)
                flash("Receita personalizada criada!", "success")
                return redirect(url_for("receitas_personalizadas"))
            except Exception as exc:
                flash(str(exc), "danger")
                return render_template("receita_personalizada_form.html",
                                       form=dados, editando=False)
        return render_template("receita_personalizada_form.html",
                               form={"veterinario": "Luana Maria Feitosa Barroso",
                                     "crmv": "CRMV-PB 02956", "tipo": "simples"},
                               editando=False)

    @app.route("/receitas-personalizadas/<template_id>/editar", methods=["GET", "POST"])
    def editar_receita_personalizada(template_id):
        if request.method == "POST":
            dados = _receita_template_form_data()
            try:
                db.atualizar_receita_template(template_id, dados)
                flash("Receita personalizada atualizada!", "success")
                return redirect(url_for("receitas_personalizadas"))
            except Exception as exc:
                flash(str(exc), "danger")
                return render_template("receita_personalizada_form.html",
                                       form=dados, editando=True, template_id=template_id)
        tpl = db.get_receita_template(template_id)
        if not tpl:
            flash("Receita personalizada não encontrada.", "warning")
            return redirect(url_for("receitas_personalizadas"))
        return render_template("receita_personalizada_form.html",
                               form=tpl, editando=True, template_id=template_id)

    @app.route("/receitas-personalizadas/<template_id>/apagar", methods=["POST"])
    def apagar_receita_personalizada(template_id):
        try:
            db.apagar_receita_template(template_id)
            flash("Receita personalizada apagada.", "success")
        except Exception as exc:
            flash(f"Não foi possível apagar: {exc}", "danger")
        return redirect(url_for("receitas_personalizadas"))

    @app.route("/receita/<receita_id>")
    def ver_receita(receita_id):
        receita = db.get_receita(receita_id)
        if not receita:
            flash("Receita não encontrada.", "warning")
            return redirect(url_for("dashboard"))
        animais = db.get_animais_cliente(receita["id_cliente"])
        animal  = next((a for a in animais
                        if str(a.get("id_animal") or a.get("id", "")) == str(receita["id_animal"])), {})
        if animal:
            animal = {**animal, "idade": _idade_curta(animal.get("nascimento")),
                      "peso": db.get_peso_atual(receita["id_cliente"], receita["id_animal"])}
        _receita_para_tela(receita)
        cliente = db.get_cliente(receita["id_cliente"])

        if receita.get("tipo") == "especial":
            return render_template("receita_especial.html", tela=True, **pdf_context(
                receita=receita, cliente=cliente, animal=animal, clinica=config.CLINICA,
                data_ext=_data_extenso(receita.get("data"))))

        if receita.get("tipo") != "especial":
            try:
                from webapp.receita_pdf_fill import TEMPLATE_PATH
                usa_pdf_real = TEMPLATE_PATH.exists()
            except Exception:
                log.exception("receita_pdf_fill indisponível — caindo pro HTML reconstruído")
                usa_pdf_real = False
            if usa_pdf_real:
                # Mostra o PDF de verdade (preenchido em cima do modelo da
                # Luana) em vez da reconstrução em HTML — visor e download
                # ficam idênticos.
                return render_template("receita_pdf_view.html", receita=receita, animal=animal)

        return render_template(
            "receita_print.html",
            **pdf_context(
                receita=receita,
                cliente=cliente,
                animal=animal,
                clinica=config.CLINICA,
            ),
        )

    @app.route("/receita/<receita_id>/pdf")
    def receita_pdf(receita_id):
        receita = db.get_receita(receita_id)
        if not receita:
            flash("Receita não encontrada.", "warning")
            return redirect(url_for("dashboard"))
        animais = db.get_animais_cliente(receita["id_cliente"])
        animal  = next((a for a in animais
                        if str(a.get("id_animal") or a.get("id", "")) == str(receita["id_animal"])), {})
        if animal:
            animal = {**animal, "idade": _idade_curta(animal.get("nascimento")),
                      "peso": db.get_peso_atual(receita["id_cliente"], receita["id_animal"])}
        _receita_para_tela(receita)
        cliente = db.get_cliente(receita["id_cliente"])

        if receita.get("tipo") == "especial":
            return render_pdf_response("receita_especial.html", f"receita-controle-especial-{receita_id}.pdf",
                                       **pdf_context(receita=receita, cliente=cliente, animal=animal,
                                                     clinica=config.CLINICA, data_ext=_data_extenso(receita.get("data"))))

        if receita.get("tipo") != "especial":
            # Receituário Simples: preenche direto em cima do PDF de referência
            # da Luana (pixel-perfeito) em vez de reconstruir em HTML/Playwright.
            try:
                from webapp.receita_pdf_fill import gerar_receita_pdf_bytes
                pdf_bytes = gerar_receita_pdf_bytes(receita, cliente, animal)
                buffer = BytesIO(pdf_bytes)
                buffer.seek(0)
                return send_file(
                    buffer, mimetype="application/pdf", as_attachment=False,
                    download_name=f"receita-{receita_id}.pdf", max_age=0,
                )
            except Exception:
                log.exception("Falha ao preencher receitasimples.pdf — caindo pro HTML/Playwright")

        return render_pdf_response(
            "receita_print.html",
            f"receita-{receita_id}.pdf",
            **pdf_context(
                receita=receita,
                cliente=cliente,
                animal=animal,
                clinica=config.CLINICA,
            ),
        )

    # ─── PDF local ────────────────────────────────────────────────────────────
    @app.route("/pdf")
    def ver_pdf():
        caminho = request.args.get("f", "")
        if caminho and os.path.exists(caminho):
            return send_file(os.path.abspath(caminho), mimetype="application/pdf")
        flash("PDF não encontrado localmente.", "warning")
        return redirect(request.referrer or url_for("dashboard"))
