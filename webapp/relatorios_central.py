"""
webapp/relatorios_central.py — Central de relatórios.

Cada relatório é uma consulta pronta (com período quando faz sentido), mostrada em tabela e
exportável para planilha (CSV que abre no Excel). Endpoints relatorio* (área Financeiro).
Relatório de um módulo que a clínica não tem (hotel, creche, pet shop…) não aparece.
Se uma tabela ainda não existe (módulo nunca usado), o relatório mostra vazio em vez de erro.
"""

import csv
import io
import logging
from datetime import date, timedelta

from flask import Response, abort, render_template, request

from . import db, planos

log = logging.getLogger(__name__)

# (chave, grupo, título, descrição, usa_periodo, módulo exigido, SQL, colunas[(chave, rótulo, formato)])
# formato: "" texto · "brl" dinheiro · "n" número · "d" data
R = [
    # ── Financeiro ──
    ("faturamento_dia", "Financeiro", "Recebido por dia", "Tickets pagos (pela data da baixa) e vendas da loja, dia a dia.", True, None,
     """select d::date as dia,
               coalesce((select sum(net_total) from public.tickets t where t.status='paid' and coalesce(t.record_type,'ticket')<>'budget' and coalesce(t.paid_at, t.ticket_date)=d::date),0) as tickets,
               coalesce((select sum(total) from public.petshop_sales s where s.status='paga' and s.sold_at::date=d::date),0) as loja
          from generate_series(%(ini)s::date, %(fim)s::date, interval '1 day') d order by 1""",
     [("dia", "Dia", "d"), ("tickets", "Tickets", "brl"), ("loja", "Loja", "brl")]),
    ("formas_pagamento", "Financeiro", "Recebido por forma de pagamento", "Pix, dinheiro, cartão… no período.", True, None,
     """select coalesce(forma, 'Não informado') as forma, sum(v) as total, count(*) as qtd from (
          select payment_method forma, net_total v from public.tickets where status='paid' and coalesce(record_type,'ticket')<>'budget' and coalesce(paid_at, ticket_date) between %(ini)s and %(fim)s
          union all select payment_method, total from public.petshop_sales where status='paga' and sold_at::date between %(ini)s and %(fim)s) x
        group by 1 order by 2 desc""",
     [("forma", "Forma", ""), ("qtd", "Lançamentos", "n"), ("total", "Total", "brl")]),
    ("a_receber", "Financeiro", "Contas a receber", "Tickets pendentes (ainda não pagos).", False, None,
     """select t.ticket_date as data, c.name as cliente, t.net_total as valor, t.notes as obs
          from public.tickets t left join public.clients c on c.id=t.client_id
         where t.status='pending' and coalesce(t.record_type,'ticket')<>'budget' order by t.ticket_date""",
     [("data", "Data", "d"), ("cliente", "Cliente", ""), ("valor", "Valor", "brl"), ("obs", "Obs.", "")]),
    ("contas_pagar", "Financeiro", "Contas a pagar no período", "Vencimentos do período, pagas e em aberto.", True, None,
     """select due_date as vencimento, description as descricao, coalesce(supplier,'') as fornecedor, category as categoria,
               amount as valor, case when paid_at is null then 'Em aberto' else 'Paga' end as situacao
          from public.payables where due_date between %(ini)s and %(fim)s order by due_date""",
     [("vencimento", "Vencimento", "d"), ("descricao", "Descrição", ""), ("fornecedor", "Fornecedor", ""),
      ("categoria", "Categoria", ""), ("valor", "Valor", "brl"), ("situacao", "Situação", "")]),
    ("ticket_medio", "Financeiro", "Ticket médio por mês", "Faturamento, nº de tickets e ticket médio, últimos 12 meses.", False, None,
     """select to_char(date_trunc('month', ticket_date), 'MM/YYYY') as mes, count(*) as qtd, sum(net_total) as total,
               round(avg(net_total), 2) as medio
          from public.tickets where status='paid' and coalesce(record_type,'ticket')<>'budget'
           and ticket_date >= date_trunc('month', current_date) - interval '11 months'
         group by date_trunc('month', ticket_date) order by date_trunc('month', ticket_date)""",
     [("mes", "Mês", ""), ("qtd", "Tickets", "n"), ("total", "Faturamento", "brl"), ("medio", "Ticket médio", "brl")]),
    # ── Clientes ──
    ("clientes_novos", "Clientes", "Clientes novos", "Cadastrados no período.", True, None,
     """select created_at::date as data, name as cliente, coalesce(nullif(mobile,''), phone) as telefone, email,
               (select count(*) from public.animals a where a.client_id=c.id) as pets
          from public.clients c where created_at::date between %(ini)s and %(fim)s order by created_at""",
     [("data", "Cadastro", "d"), ("cliente", "Cliente", ""), ("telefone", "Telefone", ""), ("email", "E-mail", ""), ("pets", "Pets", "n")]),
    ("top_clientes", "Clientes", "Clientes que mais compram", "Soma de tickets pagos e compras na loja no período.", True, None,
     """select c.name as cliente, sum(x.v) as total, count(*) as compras from (
          select client_id, net_total v from public.tickets where status='paid' and coalesce(record_type,'ticket')<>'budget' and coalesce(paid_at, ticket_date) between %(ini)s and %(fim)s
          union all select client_id, total from public.petshop_sales where status='paga' and sold_at::date between %(ini)s and %(fim)s) x
          join public.clients c on c.id = x.client_id group by c.name order by 2 desc limit 50""",
     [("cliente", "Cliente", ""), ("compras", "Compras", "n"), ("total", "Total", "brl")]),
    ("inativos", "Clientes", "Clientes sem vir há 90 dias", "Bom público para a mala direta.", False, None,
     """select c.name as cliente, coalesce(nullif(c.mobile,''), c.phone) as telefone,
               greatest((select max(ticket_date) from public.tickets t where t.client_id=c.id),
                        (select max(service_date) from public.petshop_services s where s.client_id=c.id)) as ultima
          from public.clients c
         where greatest((select max(ticket_date) from public.tickets t where t.client_id=c.id),
                        (select max(service_date) from public.petshop_services s where s.client_id=c.id)) < current_date - 90
         order by 3 desc nulls last limit 300""",
     [("cliente", "Cliente", ""), ("telefone", "Telefone", ""), ("ultima", "Última vez", "d")]),
    ("aniversariantes", "Clientes", "Pets aniversariantes do mês", "Pets que fazem aniversário neste mês.", False, None,
     """select a.birth_date as nascimento, a.name as pet, a.species as especie, c.name as tutor,
               coalesce(nullif(c.mobile,''), c.phone) as telefone
          from public.animals a join public.clients c on c.id=a.client_id
         where a.deceased_at is null and extract(month from a.birth_date) = extract(month from current_date)
         order by extract(day from a.birth_date)""",
     [("nascimento", "Nascimento", "d"), ("pet", "Pet", ""), ("especie", "Espécie", ""), ("tutor", "Tutor", ""), ("telefone", "Telefone", "")]),
    ("vacinas_atrasadas", "Clientes", "Vacinas atrasadas", "Retornos de vacina vencidos e não feitos.", False, None,
     """select coalesce(v.return_at, v.applied_at + interval '1 year')::date as venceu, a.name as pet, v.vaccine_name as vacina,
               c.name as tutor, coalesce(nullif(c.mobile,''), c.phone) as telefone
          from public.vaccinations v join public.animals a on a.id=v.animal_id join public.clients c on c.id=v.client_id
         where a.deceased_at is null and coalesce(v.return_attended,false)=false and v.return_declined_at is null
           and coalesce(v.return_at, v.applied_at + interval '1 year') < current_date order by 1 desc limit 500""",
     [("venceu", "Venceu em", "d"), ("pet", "Pet", ""), ("vacina", "Vacina", ""), ("tutor", "Tutor", ""), ("telefone", "Telefone", "")]),
    ("pets_especie", "Clientes", "Pets por espécie", "Quantos pets de cada espécie (sem óbitos).", False, None,
     """select coalesce(nullif(initcap(species),''),'Não informada') as especie, count(*) as qtd
          from public.animals where deceased_at is null group by 1 order by 2 desc""",
     [("especie", "Espécie", ""), ("qtd", "Pets", "n")]),
    # ── Clínica ──
    ("consultas_vet", "Clínica", "Consultas por veterinário", "Consultas no período.", True, "clinica",
     """select coalesce(nullif(veterinarian,''),'Não informado') as veterinario, count(*) as qtd
          from public.consultations where consultation_date between %(ini)s and %(fim)s group by 1 order by 2 desc""",
     [("veterinario", "Veterinário", ""), ("qtd", "Consultas", "n")]),
    ("agenda_status", "Clínica", "Agendamentos por situação", "Atendidos, faltas, cancelados…", True, None,
     """select case status when 'scheduled' then 'Agendado' when 'waiting' then 'Confirmado' when 'attended' then 'Atendido'
                 when 'done' then 'Atendido' when 'absent' then 'Faltou' when 'cancelled' then 'Cancelado' else status end as situacao,
               count(*) as qtd
          from public.appointments where appointment_date between %(ini)s and %(fim)s group by 1 order by 2 desc""",
     [("situacao", "Situação", ""), ("qtd", "Agendamentos", "n")]),
    ("internacoes", "Clínica", "Internações", "Internações que começaram no período.", True, "internamento",
     """select admitted_at::date as entrada, pet_name as pet, tutor_name as tutor, reason as motivo, status as situacao,
               discharged_at::date as saida
          from public.hospitalizations where admitted_at::date between %(ini)s and %(fim)s order by admitted_at""",
     [("entrada", "Entrada", "d"), ("pet", "Pet", ""), ("tutor", "Tutor", ""), ("motivo", "Motivo", ""), ("situacao", "Situação", ""), ("saida", "Saída", "d")]),
    ("cirurgias", "Clínica", "Cirurgias e sedações", "Procedimentos agendados no período.", True, "cirurgia",
     """select scheduled_at::date as data, pet_name as pet, procedure as procedimento,
               case when coalesce(anesthesia_only,false) then 'Só anestesia' else 'Cirurgia' end as tipo, status as situacao, price as valor
          from public.surgical_cases where scheduled_at::date between %(ini)s and %(fim)s order by scheduled_at""",
     [("data", "Data", "d"), ("pet", "Pet", ""), ("procedimento", "Procedimento", ""), ("tipo", "Tipo", ""), ("situacao", "Situação", ""), ("valor", "Valor", "brl")]),
    # ── Pet shop ──
    ("banhos_servico", "Pet shop", "Banho e tosa por serviço", "Quantas vezes cada serviço foi feito.", True, "petshop",
     """select s as servico, count(*) as qtd from public.petshop_services p, unnest(p.services) s
         where p.service_date between %(ini)s and %(fim)s and p.status <> 'cancelado' group by 1 order by 2 desc""",
     [("servico", "Serviço", ""), ("qtd", "Vezes", "n")]),
    ("banhos_dia", "Pet shop", "Banho e tosa por dia", "Atendimentos e valor por dia.", True, "petshop",
     """select service_date as dia, count(*) as qtd, coalesce(sum(price),0) as valor
          from public.petshop_services where service_date between %(ini)s and %(fim)s and status <> 'cancelado'
         group by 1 order by 1""",
     [("dia", "Dia", "d"), ("qtd", "Atendimentos", "n"), ("valor", "Valor", "brl")]),
    ("produtos_vendidos", "Pet shop", "Produtos mais vendidos", "Na loja, no período.", True, "petshop",
     """select i.product_name as produto, sum(i.quantity) as qtd, sum(i.total) as total
          from public.petshop_sale_items i join public.petshop_sales s on s.id=i.sale_id
         where s.status='paga' and s.sold_at::date between %(ini)s and %(fim)s group by 1 order by 3 desc limit 50""",
     [("produto", "Produto", ""), ("qtd", "Quantidade", "n"), ("total", "Total", "brl")]),
    ("estoque_baixo", "Pet shop", "Estoque baixo", "Produtos no mínimo ou abaixo (loja e clínica).", False, None,
     """select case when setor='petshop' then 'Loja' else 'Clínica' end as setor, name as produto, quantity as saldo,
               min_quantity as minimo, unit as unidade
          from public.petshop_products where active and min_quantity > 0 and quantity <= min_quantity order by setor, name""",
     [("setor", "Setor", ""), ("produto", "Produto", ""), ("saldo", "Saldo", "n"), ("minimo", "Mínimo", "n"), ("unidade", "Un.", "")]),
    ("estoque_vencendo", "Pet shop", "Produtos vencendo em 60 dias", "Lote e validade (loja e clínica).", False, None,
     """select expiry_date as validade, name as produto, batch as lote, quantity as saldo,
               case when setor='petshop' then 'Loja' else 'Clínica' end as setor
          from public.petshop_products where active and quantity > 0 and expiry_date <= current_date + 60 order by expiry_date""",
     [("validade", "Validade", "d"), ("produto", "Produto", ""), ("lote", "Lote", ""), ("saldo", "Saldo", "n"), ("setor", "Setor", "")]),
    ("pacotes_banho", "Pet shop", "Pacotes de banho vendidos", "No período.", True, "petshop",
     """select created_at::date as data, pet_name as pet, tutor_name as tutor, name as pacote, sessions as sessoes, price as valor
          from public.petshop_packages where created_at::date between %(ini)s and %(fim)s and cancelled_at is null order by created_at""",
     [("data", "Data", "d"), ("pet", "Pet", ""), ("tutor", "Tutor", ""), ("pacote", "Pacote", ""), ("sessoes", "Sessões", "n"), ("valor", "Valor", "brl")]),
    # ── Hotel, creche e táxi ──
    ("hotel_estadias", "Hotel e creche", "Hospedagens", "Estadias que começaram no período.", True, "hotel",
     """select h.start_date as entrada, h.end_date as saida, a.name as pet, c.name as tutor,
               (h.end_date - h.start_date + 1) as diarias, h.daily_rate * (h.end_date - h.start_date + 1) + h.extras as valor, h.status as situacao
          from public.hotel_stays h join public.animals a on a.id=h.animal_id join public.clients c on c.id=h.client_id
         where h.start_date between %(ini)s and %(fim)s and h.status <> 'cancelado' order by h.start_date""",
     [("entrada", "Entrada", "d"), ("saida", "Saída", "d"), ("pet", "Pet", ""), ("tutor", "Tutor", ""), ("diarias", "Diárias", "n"), ("valor", "Valor", "brl"), ("situacao", "Situação", "")]),
    ("creche_dia", "Hotel e creche", "Creche: presenças por dia", "Pets por dia e quantos faltaram.", True, "hotel",
     """select day as dia, count(*) filter (where status in ('presente','saiu')) as presentes,
               count(*) filter (where status='faltou') as faltas, count(*) filter (where credit_id is not null) as por_pacote
          from public.creche_days where day between %(ini)s and %(fim)s and status <> 'cancelado' group by 1 order by 1""",
     [("dia", "Dia", "d"), ("presentes", "Presentes", "n"), ("faltas", "Faltas", "n"), ("por_pacote", "Por pacote", "n")]),
    ("taxi_motorista", "Hotel e creche", "Táxi dog por motorista", "Corridas concluídas e taxas no período.", True, None,
     """select coalesce(nullif(driver,''),'Sem motorista') as motorista, count(*) as corridas, sum(fee) as taxas
          from public.taxi_runs where run_date between %(ini)s and %(fim)s and status='concluido' group by 1 order by 2 desc""",
     [("motorista", "Motorista", ""), ("corridas", "Corridas", "n"), ("taxas", "Taxas", "brl")]),
    ("fidelidade_resgates", "Clientes", "Resgates de fidelidade", "Prêmios do cartão e trocas de pontos.", True, None,
     """select r.created_at::date as data, c.name as cliente, case when r.kind='cartao' then 'Cartão' else 'Pontos' end as tipo,
               r.points as pontos, r.value as valor, r.notes as obs
          from public.fidelity_redemptions r join public.clients c on c.id=r.client_id
         where r.created_at::date between %(ini)s and %(fim)s order by r.created_at""",
     [("data", "Data", "d"), ("cliente", "Cliente", ""), ("tipo", "Tipo", ""), ("pontos", "Pontos", "n"), ("valor", "Valor", "brl"), ("obs", "Obs.", "")]),
]
RELATORIOS = {r[0]: {"chave": r[0], "grupo": r[1], "titulo": r[2], "texto": r[3], "periodo": r[4], "modulo": r[5],
                     "sql": r[6], "colunas": r[7]} for r in R}


def disponiveis():
    out = {}
    for r in RELATORIOS.values():
        if r["modulo"] and not planos.liberado(r["modulo"]):
            continue
        out.setdefault(r["grupo"], []).append(r)
    return out


def _fmt(v, f):
    if v is None:
        return ""
    if f == "brl":
        return "R$ " + f"{float(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if f == "d":
        return v.strftime("%d/%m/%Y") if hasattr(v, "strftime") else str(v)
    if f == "n":
        f_ = float(v)
        return str(int(f_)) if f_ == int(f_) else f"{f_:.3f}".rstrip("0").replace(".", ",")
    return str(v)


def periodo():
    hoje = date.today()
    ini = db._parse_date(request.args.get("ini")) or hoje.replace(day=1)
    fim = db._parse_date(request.args.get("fim")) or hoje
    if fim < ini:
        ini, fim = fim, ini
    return ini, fim


def rodar(rel, ini, fim):
    try:
        db._init_data_baixa()      # relatórios do financeiro usam a data da baixa
        with db._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("set local statement_timeout = 20000")
                cur.execute(rel["sql"], {"ini": ini, "fim": fim})
                nomes = [d[0] for d in cur.description]
                rows = [dict(zip(nomes, r)) for r in cur.fetchall()]
        return rows, None
    except Exception as e:
        msg = str(e)
        if "does not exist" in msg:
            return [], None           # módulo nunca usado: tabela ainda não foi criada
        log.exception("relatório %s falhou", rel["chave"])
        return [], "Não foi possível gerar este relatório agora."


def register_relatorios_routes(app):

    @app.route("/relatorios")
    def relatorios():
        return render_template("relatorios.html", grupos=disponiveis(), total=len(RELATORIOS))

    @app.route("/relatorios/<chave>")
    def relatorio_ver(chave):
        rel = RELATORIOS.get(chave)
        if not rel or (rel["modulo"] and not planos.liberado(rel["modulo"])):
            abort(404)
        ini, fim = periodo()
        rows, erro = rodar(rel, ini, fim)
        if request.args.get("csv"):
            buf = io.StringIO()
            w = csv.writer(buf, delimiter=";")
            w.writerow([c[1] for c in rel["colunas"]])
            for r in rows:
                w.writerow([_fmt(r.get(k), f) for k, _, f in rel["colunas"]])
            nome = f"{chave}_{ini.isoformat()}_{fim.isoformat()}.csv" if rel["periodo"] else f"{chave}.csv"
            return Response("﻿" + buf.getvalue(), mimetype="text/csv; charset=utf-8",
                            headers={"Content-Disposition": f"attachment; filename={nome}"})
        totais = {}
        for k, _, f in rel["colunas"]:
            if f in ("brl", "n") and rows and k not in ("saldo", "minimo", "medio"):
                totais[k] = _fmt(sum(float(r.get(k) or 0) for r in rows), f)
        tabela = [[_fmt(r.get(k), f) for k, _, f in rel["colunas"]] for r in rows]
        return render_template("relatorio_ver.html", rel=rel, tabela=tabela, totais=totais, ini=ini, fim=fim, erro=erro,
                               grupos=disponiveis(),
                               atalhos=[("Este mês", date.today().replace(day=1), date.today()),
                                        ("Mês passado", (date.today().replace(day=1) - timedelta(days=1)).replace(day=1),
                                         date.today().replace(day=1) - timedelta(days=1)),
                                        ("Últimos 30 dias", date.today() - timedelta(days=29), date.today()),
                                        ("Este ano", date.today().replace(month=1, day=1), date.today())])
