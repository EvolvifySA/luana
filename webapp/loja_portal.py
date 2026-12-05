"""
webapp/loja_portal.py — Loja no portal do tutor (catálogo de venda online).

O tutor vê os produtos do pet shop (com preço e saldo), monta o pedido e escolhe retirar na loja
ou receber em casa (vira uma entrega no táxi dog). A equipe vê em Acesso Pet → Pedidos da loja,
separa e finaliza a venda (baixa o estoque pela venda normal da loja).

Endpoints: portal_loja (tutor) e petshop_pedidos* (equipe; módulo pet shop).
Tabela: public.shop_orders.
"""

import logging
from datetime import date
from decimal import Decimal

from flask import flash, redirect, render_template, request, url_for

from . import db, petshop_db as pdb
from .extras_comum import brl, usuario_atual, endereco_cliente, recurso_no_portal

log = logging.getLogger(__name__)

STATUS = {"novo": ("Novo", "pill-amber"), "separado": ("Separado", "pill-blue"), "pronto": ("Pronto", "pill-soft"),
          "entregue": ("Entregue", "pill-green"), "cancelado": ("Cancelado", "pill-gray")}
_pronto = {"ok": False}


def _init():
    if _pronto["ok"]:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""create table if not exists public.shop_orders (
                id uuid primary key default gen_random_uuid(), number bigserial,
                client_id uuid references public.clients(id) on delete set null,
                customer_name text, phone text, items jsonb not null default '[]'::jsonb,
                total numeric(12,2) not null default 0, delivery text not null default 'retirada',
                address text, delivery_date date, taxi_id uuid,
                status text not null default 'novo' check (status in ('novo','separado','pronto','entregue','cancelado')),
                sale_id uuid, notes text, created_at timestamptz not null default now(), updated_at timestamptz not null default now())""")
            cur.execute("alter table public.shop_orders enable row level security")
        conn.commit()
    _pronto["ok"] = True


# Remédio e vacina não vão para a loja online: exigem receita ou aplicação pelo veterinário.
FORA_DA_LOJA_ONLINE = {"medicamentos", "vacinas"}


def catalogo():
    return [p for p in pdb.produtos_para_venda() if p.get("preco") and p.get("categoria") not in FORA_DA_LOJA_ONLINE]


def criar_pedido(clientes, form):
    _init()
    cat = {p["id"]: p for p in catalogo()}
    itens, total = [], Decimal(0)
    for pid, p in cat.items():
        try:
            q = int(form.get(f"q_{pid}") or 0)
        except ValueError:
            q = 0
        if q <= 0:
            continue
        q = min(q, int(p["saldo"]))
        if q <= 0:
            continue
        preco = Decimal(str(p["preco"]))
        itens.append({"id": pid, "nome": p["nome"], "qtd": q, "preco": float(preco), "unidade": p["unidade"]})
        total += preco * q
    if not itens:
        raise ValueError("Escolha pelo menos um produto.")
    cliente = clientes[0]
    entrega = form.get("entrega") == "entrega"
    endereco = (form.get("endereco") or "").strip()[:300] or endereco_cliente(cliente)
    dia = db._parse_date(form.get("data")) or date.today()
    if entrega and not endereco:
        raise ValueError("Informe o endereço para a entrega.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""insert into public.shop_orders (client_id, customer_name, phone, items, total, delivery, address,
                             delivery_date, notes) values (%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id, number""",
                        (cliente["id"], cliente.get("name"), cliente.get("mobile") or cliente.get("phone"), db.Json(itens),
                         total, "entrega" if entrega else "retirada", endereco if entrega else None, dia,
                         (form.get("obs") or "").strip()[:300] or None))
            oid, numero = cur.fetchone()
        conn.commit()
    if entrega:
        try:
            from . import taxi_dog
            animal = db._pg_fetchone("select id from public.animals where client_id = %s and deceased_at is null "
                                     "order by created_at limit 1", (cliente["id"],))
            ids = taxi_dog.criar({"id_cliente": str(cliente["id"]), "id_animal": str(animal["id"]) if animal else "",
                                  "data": dia.isoformat(), "sentido": "entrega", "tipo": "loja", "ref_id": str(oid),
                                  "endereco": endereco, "obs": f"Pedido da loja nº {numero}"}, "portal")
            with db._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("update public.shop_orders set taxi_id=%s::uuid where id=%s", (ids[0], oid))
                conn.commit()
        except Exception:
            log.exception("loja: falha ao criar a entrega no táxi dog")
    return numero


def _map(r):
    rot, cls = STATUS.get(r["status"], (r["status"], "pill-gray"))
    return {"id": str(r["id"]), "numero": r["number"], "cliente": r.get("customer_name") or "", "fone": r.get("phone") or "",
            "itens": r.get("items") or [], "total": r["total"], "total_txt": brl(r["total"]), "entrega": r["delivery"],
            "endereco": r.get("address") or "", "dia": r["delivery_date"].strftime("%d/%m/%Y") if r.get("delivery_date") else "",
            "status": r["status"], "status_txt": rot, "status_cls": cls, "venda": str(r["sale_id"]) if r.get("sale_id") else "",
            "obs": r.get("notes") or "", "quando": r["created_at"].strftime("%d/%m %H:%M"),
            "id_cliente": str(r["client_id"]) if r.get("client_id") else ""}


def listar(abertos=True):
    _init()
    sql = "select * from public.shop_orders"
    if abertos:
        sql += " where status in ('novo','separado','pronto') or created_at >= now() - interval '3 days'"
    return [_map(r) for r in db._pg_fetchall(sql + " order by created_at desc limit 100")]


def do_tutor(ids):
    _init()
    return [_map(r) for r in db._pg_fetchall(
        "select * from public.shop_orders where client_id = any(%s::uuid[]) order by created_at desc limit 15", (ids,))]


def finalizar(order_id, forma):
    _init()
    r = db._pg_fetchone("select * from public.shop_orders where id = %s::uuid", (order_id,))
    if not r:
        raise ValueError("Pedido não encontrado.")
    if r.get("sale_id"):
        raise ValueError("Este pedido já virou venda.")
    itens = [(i["id"], i["qtd"], str(i["preco"])) for i in (r.get("items") or [])]
    venda = pdb.registrar_venda(itens, forma=forma, cliente_nome=r.get("customer_name") or "",
                                cliente_fone=r.get("phone") or "", id_cliente=str(r["client_id"]) if r.get("client_id") else "",
                                obs=f"Pedido da loja online nº {r['number']}", usuario=usuario_atual())
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.shop_orders set sale_id=%s::uuid, status='entregue', updated_at=now() where id=%s::uuid",
                        (venda, order_id))
        conn.commit()
    return venda


def mudar_status(order_id, status):
    if status not in STATUS:
        raise ValueError("Status inválido.")
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.shop_orders set status=%s, updated_at=now() where id=%s::uuid and sale_id is null",
                        (status, order_id))
        conn.commit()


def register_loja_routes(app):
    from .portal_routes import tutor_obrigatorio

    @app.route("/portal/loja", methods=["GET", "POST"])
    @tutor_obrigatorio
    def portal_loja(clientes):
        if not recurso_no_portal("loja"):
            return redirect(url_for("portal_inicio"))
        if request.method == "POST":
            try:
                n = criar_pedido(clientes, request.form)
                flash(f"Pedido nº {n} enviado! A equipe avisa quando estiver pronto.", "ok")
            except ValueError as e:
                flash(str(e), "erro")
            return redirect(url_for("portal_loja"))
        produtos = catalogo()
        grupos = {}
        for p in produtos:
            grupos.setdefault(p["categoria_rotulo"] or "Outros", []).append(p)
        taxi = recurso_no_portal("taxi")
        from .taxi_dog import config as taxi_cfg
        return render_template("portal_loja.html", grupos=grupos, pedidos=do_tutor([str(c["id"]) for c in clientes]),
                               endereco=endereco_cliente(clientes[0]), entrega_ok=taxi,
                               taxa=taxi_cfg()["taxa"] if taxi else "", hoje=date.today().isoformat())

    @app.route("/acesso-pet/pedidos", methods=["GET", "POST"])
    def petshop_pedidos():
        if request.method == "POST":
            try:
                if request.form.get("acao") == "finalizar":
                    finalizar(request.form.get("id"), request.form.get("forma") or "")
                    flash("Venda registrada e estoque baixado.", "success")
                else:
                    mudar_status(request.form.get("id"), request.form.get("status"))
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                log.exception("loja: falha no pedido")
                flash("Não foi possível concluir.", "danger")
            return redirect(url_for("petshop_pedidos"))
        return render_template("petshop_pedidos.html", pedidos=listar(), status=STATUS)
