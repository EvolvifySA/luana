"""
webapp/estoque_uso.py — Baixa automática no estoque da clínica.

Quando a veterinária registra um ticket, uma consulta ou uma vacina e informa o
que saiu do estoque (ex.: Dipirona 2,5 ml), o saldo do produto cai na hora
(movimentação 'uso'). Cada baixa fica em public.stock_usage, ligada ao
atendimento (origem + id), para:

  * ajustar na edição sem baixar duas vezes: só os produtos que mudaram são
    devolvidos (movimentação 'entrada', "Devolução") e baixados de novo;
  * devolver tudo ao apagar o ticket ou cancelar a consulta;
  * mostrar no histórico do produto de onde veio cada baixa (com link).

Só produtos do setor 'clinica' (o estoque do pet shop fica de fora).

Saldo insuficiente NÃO bloqueia: o procedimento já foi feito e travar o
salvamento faria perder o ticket/consulta. A baixa é gravada, o saldo fica
negativo e a tela avisa para conferir a contagem ou lançar a entrada.
"""

import logging
from collections import OrderedDict
from decimal import Decimal

from . import db, petshop_db as pdb

log = logging.getLogger(__name__)
fmt = pdb.fmt_qtd

SETOR = "clinica"
ORIGENS = pdb.ORIGENS_USO
# Unidades em que o padrão da quantidade é 1 (uma dose, uma ampola…).
UNIDADES_INTEIRAS = {"dose", "un", "ampola", "frasco", "comprimido", "seringa", "caixa", "cartela"}


def _init():
    pdb._init()


# ─── Lista para os seletores ─────────────────────────────────────────────────

def produtos_clinica(preferir_categoria=""):
    """Itens ativos do estoque da clínica, para os seletores das telas.
    Com `preferir_categoria` (ex.: 'vacinas'), esses vêm primeiro.
    Sem o módulo Estoque no plano, volta vazio (o quadro de baixa some das telas)."""
    from . import planos
    if not planos.liberado("estoque"):
        return []
    try:
        _init()
        produtos = pdb.listar_produtos(setor=SETOR)
    except Exception:
        # A tela do atendimento não pode cair por causa do estoque.
        log.exception("estoque_uso: falha ao listar o estoque da clínica")
        return []
    itens = []
    for p in produtos:
        itens.append({
            "id": p["id"], "nome": p["nome"], "un": p["unidade"],
            "saldo": float(p["qtd"]), "saldo_txt": p["qtd_txt"],
            "cat": p["categoria"], "cat_rotulo": p["categoria_rotulo"],
            "lote": p["lote"], "validade": p["validade_txt"], "vencido": p["validade"] == "vencido",
            "preco": p["preco_txt"], "emb": p["emb_txt"],
            "padrao": "1" if p["unidade"] in UNIDADES_INTEIRAS else "",
        })
    if preferir_categoria:
        itens.sort(key=lambda x: (x["cat"] != preferir_categoria, x["nome"].lower()))
    return itens


# ─── Leitura do formulário ───────────────────────────────────────────────────

def ler_itens(pares):
    """[(produto_id, quantidade_txt), ...] -> [{"produto_id", "qtd", "nome", "unidade"}].

    Linhas sem produto são ignoradas. Produto sem quantidade, quantidade inválida
    ou produto que não é do estoque da clínica geram ValueError (mensagem clara).
    """
    _init()
    itens = []
    for produto_id, qtd_txt in pares:
        produto_id = (produto_id or "").strip()
        if not produto_id:
            continue
        produto = pdb.get_produto(produto_id, SETOR)
        if not produto:
            raise ValueError("Um dos itens escolhidos não está no estoque da clínica. Atualize a tela e escolha de novo.")
        qtd = pdb._numero(qtd_txt, f"quanto usou de {produto['nome']}", obrigatorio=True, positivo=True)
        itens.append({"produto_id": produto["id"], "qtd": qtd, "nome": produto["nome"],
                      "unidade": produto["unidade"], "lote": produto["lote"]})
    return itens


def ler_form(form, campo_id="uso_produto[]", campo_qtd="uso_qtd[]"):
    return ler_itens(zip(form.getlist(campo_id), form.getlist(campo_qtd)))


def itens_do_ticket(ticket):
    """Produtos do estoque ligados às linhas do ticket (estoque_id / estoque_qtd)."""
    return ler_itens([(it.get("estoque_id"), it.get("estoque_qtd")) for it in ticket.get("itens", [])])


def usuario_atual():
    from flask import session
    u = session.get("usuario") or {}
    return u.get("nome") or u.get("username") or ""


def avisar(avisos):
    """Mostra na tela os avisos de saldo negativo."""
    from flask import flash
    for a in avisos or []:
        flash(f"Estoque: {a}", "warning")


# ─── Baixa / ajuste / devolução ──────────────────────────────────────────────

def _somar(itens):
    total = OrderedDict()
    for it in itens:
        total[it["produto_id"]] = total.get(it["produto_id"], Decimal(0)) + Decimal(it["qtd"])
    return total


def sincronizar(origem, origem_id, itens, pet="", usuario="", cliente="", animal="", motivo=""):
    """Deixa o estoque igual ao que o atendimento diz que foi usado.

    `itens` é o que está no formulário agora (lista de ler_itens). Compara com as
    baixas ativas desta origem; para cada produto cuja quantidade mudou, devolve
    o que tinha saído e baixa a quantidade nova. Produtos iguais não mexem.
    Tudo numa transação só. Devolve a lista de avisos (saldo negativo).
    """
    _init()
    if origem not in ORIGENS:
        raise ValueError("Origem de baixa inválida.")
    origem_id = str(origem_id or "").strip()
    if not origem_id:
        return []
    rotulo = ORIGENS[origem][0]
    pet_txt = (pet or "").strip().title()
    desejado = _somar(itens)
    avisos, mudou = [], False
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """select id, product_id::text, quantity from public.stock_usage
                    where origin = %s and origin_id = %s and reversed_at is null
                    for update""",
                (origem, origem_id))
            ativos = {}
            for uid, pid, q in cur.fetchall():
                a = ativos.setdefault(pid, {"ids": [], "qtd": Decimal(0)})
                a["ids"].append(uid)
                a["qtd"] += q
            # Ordem fixa dos produtos para não travar com outra baixa simultânea.
            for pid in sorted(set(desejado) | set(ativos)):
                atual = ativos.get(pid, {"ids": [], "qtd": Decimal(0)})
                novo = desejado.get(pid, Decimal(0))
                if atual["qtd"] == novo:
                    continue
                mudou = True
                if atual["qtd"] > 0:
                    r = pdb.mover_na_transacao(
                        cur, pid, "entrada", atual["qtd"],
                        obs=f"Devolução · {motivo or rotulo + ' alterado'}" + (f" · {pet_txt}" if pet_txt else ""),
                        usuario=usuario, ref_kind=origem, ref_id=origem_id)
                    cur.execute(
                        """update public.stock_usage set reversed_at = now(), reversed_by = %s,
                                  reverse_reason = %s, return_move_id = %s
                            where id = any(%s::uuid[])""",
                        (usuario or None, (motivo or f"{rotulo} alterado")[:200], r["move_id"],
                         [str(i) for i in atual["ids"]]))
                if novo > 0:
                    r = pdb.mover_na_transacao(
                        cur, pid, "uso", novo,
                        obs=f"{rotulo}" + (f" · {pet_txt}" if pet_txt else ""),
                        usuario=usuario, ref_kind=origem, ref_id=origem_id, permitir_negativo=True)
                    cur.execute(
                        """insert into public.stock_usage
                             (origin, origin_id, product_id, quantity, client_ref, animal_ref, pet_name,
                              move_id, created_by)
                           values (%s, %s, %s::uuid, %s, %s, %s, %s, %s, %s)""",
                        (origem, origem_id, pid, novo, str(cliente or "") or None, str(animal or "") or None,
                         pet_txt or None, r["move_id"], usuario or None))
                    if r["saldo"] < 0:
                        avisos.append(f"{r['nome']} ficou com saldo {pdb.fmt_qtd(r['saldo'])} {r['unidade']}. "
                                      "Confira a contagem ou lance a entrada no Estoque da clínica.")
        if mudou:
            conn.commit()
    return avisos


def desfazer(origem, origem_id, motivo="", usuario=""):
    """Devolve ao estoque tudo o que este atendimento tinha baixado."""
    return sincronizar(origem, origem_id, [], usuario=usuario, motivo=motivo or f"{ORIGENS[origem][0]} apagado")


def itens_ativos(origem, origem_id):
    """Baixas ativas da origem, para preencher a tela de edição."""
    _init()
    if not origem_id:
        return []
    rows = db._pg_fetchall(
        """select u.product_id::text as pid, sum(u.quantity) as qtd, p.name, p.unit
             from public.stock_usage u join public.petshop_products p on p.id = u.product_id
            where u.origin = %s and u.origin_id = %s and u.reversed_at is null
            group by 1, 3, 4 order by min(u.created_at)""",
        (origem, str(origem_id)))
    return [{"produto_id": r["pid"], "qtd": pdb.fmt_qtd(r["qtd"]), "nome": r["name"], "unidade": r["unit"]}
            for r in rows]


def estoque_das_linhas_ticket(ticket_id, itens):
    """Coloca em cada item do ticket (vindos de db.get_ticket) o produto do estoque
    e a quantidade gravados naquela linha (source_payload de ticket_items).
    As linhas são casadas pela descrição, na ordem."""
    if not ticket_id or not itens:
        return itens
    try:
        rows = db._pg_fetchall(
            "select description, source_payload from public.ticket_items where ticket_id::text = %s "
            "order by created_at, ctid", (str(ticket_id),))
    except Exception:
        return itens
    livres = [(r.get("description") or "", r.get("source_payload") or {}) for r in rows]
    for it in itens:
        for i, (desc, payload) in enumerate(livres):
            if desc == (it.get("descricao") or ""):
                if isinstance(payload, dict) and payload.get("estoque_id"):
                    it["estoque_id"] = payload.get("estoque_id")
                    it["estoque_qtd"] = payload.get("estoque_qtd") or ""
                livres.pop(i)
                break
    return itens
