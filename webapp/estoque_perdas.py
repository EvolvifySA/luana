"""
webapp/estoque_perdas.py — Perdas e baixas do estoque (clínica e pet shop).

Não cria tabela nova: usa as movimentações que já existem (petshop_db.py).
  * Perda lançada aqui  → petshop_stock_moves.kind = 'perda',
                          ref_kind = 'perda', ref_id = chave do motivo (MOTIVOS),
                          unit_price = custo do produto no momento (para o valor em R$).
  * Inventário rápido   → diferença a menos = 'perda' com motivo 'inventario';
                          diferença a mais  = 'ajuste' (sobra) com ref_kind = 'inventario'.
  * O relatório também conta o que já existia: 'perda' sem motivo (lançada na tela do
    produto) e 'ajuste' de contagem para menos.
Valor da perda = quantidade × custo gravado na movimentação (ou o custo atual do
produto, para lançamentos antigos sem custo).
"""

import csv
import io
from collections import OrderedDict
from datetime import date, datetime, timedelta
from decimal import Decimal

from . import db, petshop_db as pdb

MOTIVOS = OrderedDict([
    ("vencido",     ("Vencido",               "bi-calendar-x",        "#dc2626")),
    ("quebrado",    ("Quebrado / avariado",   "bi-heartbreak",        "#d97706")),
    ("contaminado", ("Contaminado",           "bi-virus",             "#7c3aed")),
    ("extravio",    ("Extravio / sumiu",      "bi-question-circle",   "#0891b2")),
    ("uso_interno", ("Uso interno",           "bi-droplet-half",      "#2563eb")),
    ("doacao",      ("Doação",                "bi-gift",              "#16a34a")),
    ("inventario",  ("Ajuste de inventário",  "bi-clipboard-check",   "#64748b")),
])
# Só aparecem no relatório (lançamentos feitos antes, por outras telas).
MOTIVOS_ANTIGOS = {
    "sem_motivo": ("Perda sem motivo informado", "bi-dash-circle", "#9ca3af"),
    "contagem":   ("Ajuste de contagem (para menos)", "bi-sliders", "#94a3b8"),
}
TODOS_MOTIVOS = OrderedDict(list(MOTIVOS.items()) + list(MOTIVOS_ANTIGOS.items()))
LANCAVEIS = [k for k in MOTIVOS if k != "inventario"]     # inventário só pela tela de contagem

DIAS_ALERTA = 30
_MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def _setor(s):
    return s if s in pdb.SETORES else "clinica"


def _uuid(v):
    return db._uuid_or_none(v)


# ─── Lançar ──────────────────────────────────────────────────────────────────

def lancar_perda(produto_id, setor, motivo, quantidade, obs="", usuario=""):
    """Baixa `quantidade` do produto como perda. Devolve {nome, qtd, unidade, valor, saldo}."""
    pdb._init()
    if motivo not in MOTIVOS:
        raise ValueError("Escolha o motivo da perda.")
    if not _uuid(produto_id):
        raise ValueError("Escolha o produto.")
    qtd = pdb._numero(quantidade, "a quantidade", obrigatorio=True, positivo=True)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("select setor, cost_price, active from public.petshop_products where id = %s::uuid",
                        (produto_id,))
            row = cur.fetchone()
            if not row or (row[0] or "petshop") != _setor(setor) or not row[2]:
                raise ValueError("Produto não encontrado neste estoque.")
            custo = row[1]
            r = pdb.mover_na_transacao(cur, produto_id, "perda", qtd, obs=(obs or "").strip()[:300],
                                       usuario=usuario, ref_kind="perda", ref_id=motivo)
            cur.execute("update public.petshop_stock_moves set unit_price = %s where id = %s",
                        (custo, r["move_id"]))
        conn.commit()
    return {"nome": r["nome"], "qtd": qtd, "unidade": r["unidade"], "saldo": r["saldo"],
            "valor": (qtd * custo) if custo is not None else None}


def baixa_vencido(produto_id, setor, usuario=""):
    """Tira do estoque todo o saldo de um produto vencido."""
    pdb._init()
    p = pdb.get_produto(produto_id, _setor(setor))
    if not p:
        raise ValueError("Produto não encontrado neste estoque.")
    if p["qtd"] <= 0:
        raise ValueError("Este produto já está sem saldo.")
    if not p["validade_iso"] or date.fromisoformat(p["validade_iso"]) >= date.today():
        raise ValueError("Este produto ainda não venceu. Use Lançar perda se for outro motivo.")
    obs = "Baixa de vencido" + (f" · lote {p['lote']}" if p["lote"] else "") + f" · validade {p['validade_txt']}"
    return lancar_perda(produto_id, setor, "vencido", str(p["qtd"]), obs, usuario)


def inventario(setor, contagens, usuario=""):
    """contagens: {produto_id: 'texto contado'}. Lança a diferença. Devolve lista do que mudou."""
    pdb._init()
    setor = _setor(setor)
    feitos = []
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            for pid, texto in contagens.items():
                if not _uuid(pid) or str(texto or "").strip() == "":
                    continue
                contado = pdb._numero(texto, "a contagem")
                if contado is None or contado < 0:
                    raise ValueError("A contagem não pode ser negativa.")
                cur.execute("select quantity, cost_price, name, unit, setor from public.petshop_products "
                            "where id = %s::uuid and active for update", (pid,))
                row = cur.fetchone()
                if not row or (row[4] or "petshop") != setor:
                    continue
                saldo, custo, nome, unidade = row[0], row[1], row[2], row[3]
                dif = contado - saldo
                if dif == 0:
                    continue
                if dif < 0:
                    r = pdb.mover_na_transacao(cur, pid, "perda", -dif, obs=f"Inventário: contado {pdb.fmt_qtd(contado)}, "
                                               f"sistema {pdb.fmt_qtd(saldo)}", usuario=usuario,
                                               ref_kind="perda", ref_id="inventario")
                    cur.execute("update public.petshop_stock_moves set unit_price = %s where id = %s",
                                (custo, r["move_id"]))
                else:
                    cur.execute(
                        """insert into public.petshop_stock_moves
                             (product_id, kind, quantity, balance, unit_price, notes, created_by, ref_kind, ref_id)
                           values (%s::uuid, 'ajuste', %s, %s, %s, %s, %s, 'inventario', 'sobra')""",
                        (pid, dif, contado, custo, f"Inventário: contado {pdb.fmt_qtd(contado)}, "
                         f"sistema {pdb.fmt_qtd(saldo)}", usuario or None))
                    cur.execute("update public.petshop_products set quantity = %s, updated_at = now() "
                                "where id = %s::uuid", (contado, pid))
                feitos.append({"nome": nome, "unidade": unidade, "dif": dif,
                               "valor": abs(dif) * custo if custo is not None else None})
        conn.commit()
    return feitos


# ─── Relatório ───────────────────────────────────────────────────────────────

def _motivo(r):
    if r["kind"] == "perda":
        if r.get("ref_kind") == "perda" and r.get("ref_id") in MOTIVOS:
            return r["ref_id"]
        return "sem_motivo"
    return "inventario" if r.get("ref_kind") == "inventario" else "contagem"


def _q(v):
    return Decimal(v or 0).quantize(Decimal("0.01"))


def periodo_padrao():
    hoje = date.today()
    return hoje - timedelta(days=89), hoje


def periodos_rapidos():
    hoje = date.today()
    ini_mes = hoje.replace(day=1)
    fim_ant = ini_mes - timedelta(days=1)
    return [("Este mês", ini_mes, hoje), ("Mês passado", fim_ant.replace(day=1), fim_ant),
            ("Últimos 90 dias", hoje - timedelta(days=89), hoje), ("Este ano", hoje.replace(month=1, day=1), hoje)]


def movimentos(setor, inicio, fim):
    pdb._init()
    rows = db._pg_fetchall(
        """select m.id, m.kind, m.quantity, m.unit_price, m.notes, m.created_by, m.created_at, m.ref_kind, m.ref_id,
                  p.id as product_id, p.name, p.unit, p.category, p.cost_price, p.setor
             from public.petshop_stock_moves m
             join public.petshop_products p on p.id = m.product_id
            where p.setor = %s
              and (m.kind = 'perda' or m.kind = 'ajuste')
              and (m.created_at at time zone 'America/Sao_Paulo')::date between %s and %s
            order by m.created_at desc""",
        (_setor(setor), inicio, fim))
    out = []
    for r in rows:
        qtd = Decimal(r["quantity"])
        sobra = r["kind"] == "ajuste" and qtd > 0
        custo = r["unit_price"] if r["unit_price"] is not None else r["cost_price"]
        valor = _q(abs(qtd) * custo) if custo is not None else None
        mot = "sobra" if sobra else _motivo(r)
        rot = ("Sobra no inventário", "bi-plus-circle", "#16a34a") if sobra else TODOS_MOTIVOS[mot]
        quando = pdb._brt(r["created_at"])
        out.append({
            "id": str(r["id"]), "sobra": sobra, "motivo": mot, "motivo_rotulo": rot[0], "motivo_icone": rot[1],
            "cor": rot[2], "produto": r["name"], "produto_id": str(r["product_id"]), "unidade": r["unit"] or "un",
            "qtd": abs(qtd), "qtd_txt": pdb.fmt_qtd(abs(qtd)), "custo": custo,
            "custo_txt": pdb.fmt_brl(custo) if custo is not None else "",
            "valor": valor, "valor_txt": pdb.fmt_brl(valor) if valor is not None else "",
            "sem_custo": custo is None, "obs": r.get("notes") or "", "por": r.get("created_by") or "",
            "quando": quando.strftime("%d/%m/%Y %H:%M"), "mes": quando.strftime("%Y-%m"), "data": quando.date(),
        })
    return out


def _qtd_por_unidade(itens):
    por = OrderedDict()
    for i in itens:
        por[i["unidade"]] = por.get(i["unidade"], Decimal(0)) + i["qtd"]
    return [f"{pdb.fmt_qtd(v)} {k}" for k, v in sorted(por.items(), key=lambda x: -x[1])]


def relatorio(setor, inicio, fim):
    todos = movimentos(setor, inicio, fim)
    perdas = [m for m in todos if not m["sobra"]]
    sobras = [m for m in todos if m["sobra"]]
    total = sum((m["valor"] or 0 for m in perdas), Decimal(0))

    por_motivo = OrderedDict()
    for m in perdas:
        d = por_motivo.setdefault(m["motivo"], {"chave": m["motivo"], "rotulo": m["motivo_rotulo"],
                                                "icone": m["motivo_icone"], "cor": m["cor"],
                                                "n": 0, "valor": Decimal(0)})
        d["n"] += 1
        d["valor"] += m["valor"] or 0
    motivos = sorted(por_motivo.values(), key=lambda d: -d["valor"])
    for d in motivos:
        d["pct"] = float(d["valor"] / total * 100) if total else 0
        d["valor_txt"] = pdb.fmt_brl(d["valor"])

    por_prod = OrderedDict()
    for m in perdas:
        d = por_prod.setdefault(m["produto_id"], {"id": m["produto_id"], "nome": m["produto"], "unidade": m["unidade"],
                                                  "qtd": Decimal(0), "valor": Decimal(0), "n": 0, "motivos": set()})
        d["qtd"] += m["qtd"]
        d["valor"] += m["valor"] or 0
        d["n"] += 1
        d["motivos"].add(m["motivo_rotulo"])
    produtos = sorted(por_prod.values(), key=lambda d: (-d["valor"], d["nome"].lower()))
    for d in produtos:
        d["qtd_txt"] = pdb.fmt_qtd(d["qtd"])
        d["valor_txt"] = pdb.fmt_brl(d["valor"])
        d["motivos"] = ", ".join(sorted(d["motivos"]))

    # Meses do período (mesmo os sem perda, para o gráfico não pular).
    meses = OrderedDict()
    cur = inicio.replace(day=1)
    while cur <= fim:
        meses[cur.strftime("%Y-%m")] = {"rotulo": f"{_MESES[cur.month - 1]}/{cur.strftime('%y')}", "valor": Decimal(0), "n": 0}
        cur = (cur.replace(day=28) + timedelta(days=4)).replace(day=1)
    for m in perdas:
        if m["mes"] in meses:
            meses[m["mes"]]["valor"] += m["valor"] or 0
            meses[m["mes"]]["n"] += 1
    maior = max([d["valor"] for d in meses.values()] + [Decimal(0)])
    lista_meses = []
    for k, d in meses.items():
        d["pct"] = float(d["valor"] / maior * 100) if maior else 0
        d["valor_txt"] = pdb.fmt_brl(d["valor"])
        lista_meses.append(d)

    total_sobras = sum((m["valor"] or 0 for m in sobras), Decimal(0))
    return {
        "inicio": inicio, "fim": fim, "itens": perdas, "sobras": sobras, "lancamentos": todos,
        "total": total, "total_txt": pdb.fmt_brl(total), "n": len(perdas),
        "qtd_unidades": _qtd_por_unidade(perdas), "n_produtos": len(produtos),
        "sem_custo": sum(1 for m in perdas if m["sem_custo"]),
        "motivos": motivos, "produtos": produtos, "meses": lista_meses,
        "total_sobras": total_sobras, "total_sobras_txt": pdb.fmt_brl(total_sobras),
        "liquido_txt": pdb.fmt_brl(total - total_sobras),
    }


def em_risco(setor):
    """Vencidos ainda com saldo e os que vencem em DIAS_ALERTA dias, com o valor pelo custo."""
    pdb._init()
    rows = db._pg_fetchall(
        """select * from public.petshop_products
            where active and setor = %s and quantity > 0 and expiry_date is not null
              and expiry_date <= current_date + %s
            order by expiry_date, lower(name)""", (_setor(setor), DIAS_ALERTA))
    vencidos, vencendo = [], []
    for r in rows:
        p = pdb._map_produto(r)
        p["valor"] = _q(p["qtd"] * p["custo"]) if p["custo"] is not None else None
        p["valor_txt"] = pdb.fmt_brl(p["valor"]) if p["valor"] is not None else ""
        (vencidos if p["validade"] == "vencido" else vencendo).append(p)

    def soma(lista):
        return sum((p["valor"] or 0 for p in lista), Decimal(0))
    return {"vencidos": vencidos, "vencendo": vencendo,
            "valor_vencidos": soma(vencidos), "valor_vencidos_txt": pdb.fmt_brl(soma(vencidos)),
            "valor_vencendo": soma(vencendo), "valor_vencendo_txt": pdb.fmt_brl(soma(vencendo))}


def csv_relatorio(setor, inicio, fim):
    """CSV (separador ;, vírgula decimal) que abre direto no Excel."""
    rel = relatorio(setor, inicio, fim)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Data", "Produto", "Motivo", "Quantidade", "Unidade", "Custo unitário (R$)", "Valor (R$)",
                "Observação", "Lançado por"])
    for m in rel["lancamentos"]:
        w.writerow([m["quando"], m["produto"], m["motivo_rotulo"], ("" if not m["sobra"] else "+") + m["qtd_txt"],
                    m["unidade"], m["custo_txt"], ("-" if m["sobra"] and m["valor_txt"] else "") + m["valor_txt"],
                    m["obs"], m["por"]])
    w.writerow([])
    w.writerow(["Total das perdas", "", "", "", "", "", rel["total_txt"]])
    if rel["sobras"]:
        w.writerow(["Sobras no inventário", "", "", "", "", "", rel["total_sobras_txt"]])
    return "﻿" + buf.getvalue()


def parse_periodo(de, ate):
    ini_p, fim_p = periodo_padrao()
    ini = db._parse_date(de) or ini_p
    fim = db._parse_date(ate) or fim_p
    if ini > fim:
        ini, fim = fim, ini
    if (fim - ini).days > 3 * 366:
        ini = fim - timedelta(days=3 * 366)
    return ini, fim


def produtos_para_lancar(setor):
    return [p for p in pdb.listar_produtos(setor=_setor(setor)) if p["qtd"] > 0]
