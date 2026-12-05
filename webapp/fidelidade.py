"""
webapp/fidelidade.py — Programa de fidelidade.

  * Cartão de carimbos: cada banho/tosa entregue vale 1 carimbo por pet; a cada N carimbos, 1 prêmio.
  * Pontos: X pontos por real pago (tickets pagos + vendas da loja), trocados por desconto.
Conta só o que aconteceu a partir da data de início do programa (para não dar pontos retroativos).
Resgates ficam em public.fidelity_redemptions. Ajustes: app_settings 'fidelidade'.
O tutor vê o cartão e os pontos no portal (Ajustes → Portal do tutor liga/desliga).
"""

import logging
from datetime import date
from decimal import Decimal, ROUND_DOWN

from flask import flash, redirect, render_template, request, url_for

from . import db
from .extras_comum import ajustes, salvar_ajustes, num, brl, usuario_atual, recurso_no_portal

log = logging.getLogger(__name__)

PADRAO = {"cartao_ativo": True, "cartao_meta": 10, "cartao_premio": "1 banho grátis",
          "pontos_ativo": True, "pontos_por_real": "1", "pontos_resgate": 100, "valor_resgate": "10,00",
          "inicio": ""}
_pronto = {"ok": False}


def _init():
    if _pronto["ok"]:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""create table if not exists public.fidelity_redemptions (
                id uuid primary key default gen_random_uuid(),
                client_id uuid not null references public.clients(id) on delete cascade,
                animal_id uuid references public.animals(id) on delete set null,
                kind text not null check (kind in ('cartao', 'pontos')),
                points int not null default 0, value numeric(10,2) not null default 0,
                notes text, created_by text, created_at timestamptz not null default now())""")
            cur.execute("alter table public.fidelity_redemptions enable row level security")
        conn.commit()
    _pronto["ok"] = True


def config():
    c = ajustes("fidelidade", PADRAO)
    if not c.get("inicio"):
        c["inicio"] = date.today().isoformat()
        salvar_ajustes("fidelidade", c)
    for k in ("cartao_meta", "pontos_resgate"):
        try:
            c[k] = max(1, int(c[k]))
        except (TypeError, ValueError):
            c[k] = PADRAO[k]
    return c


def _inicio(c):
    return db._parse_date(c.get("inicio")) or date.today()


def cartao_pets(client_id, c=None):
    """Carimbos por pet do cliente: [{pet, id_animal, carimbos, premios}]."""
    _init()
    c = c or config()
    meta = c["cartao_meta"]
    rows = db._pg_fetchall(
        """select a.id, a.name,
                  (select count(*) from public.petshop_services s where s.animal_id = a.id and s.status = 'entregue'
                     and s.service_date >= %s) as feitos,
                  (select count(*) from public.fidelity_redemptions r where r.animal_id = a.id and r.kind = 'cartao') as resgatados
             from public.animals a where a.client_id = %s and a.deceased_at is null order by lower(a.name)""",
        (_inicio(c), client_id))
    out = []
    for r in rows:
        saldo = int(r["feitos"] or 0) - meta * int(r["resgatados"] or 0)
        out.append({"id_animal": str(r["id"]), "pet": r["name"], "carimbos": saldo % meta if saldo >= 0 else 0,
                    "premios": max(0, saldo // meta), "meta": meta, "total": int(r["feitos"] or 0)})
    return out


def pontos(client_id, c=None):
    """Saldo de pontos do cliente."""
    _init()
    c = c or config()
    taxa = num(c.get("pontos_por_real"), Decimal(1)) or Decimal(0)
    ini = _inicio(c)
    r = db._pg_fetchone(
        """select coalesce((select sum(net_total) from public.tickets where client_id = %s and status = 'paid'
                             and coalesce(record_type, 'ticket') <> 'budget' and ticket_date >= %s), 0)
                + coalesce((select sum(total) from public.petshop_sales where client_id = %s and status = 'paga'
                             and sold_at >= %s), 0) as gasto,
                  coalesce((select sum(points) from public.fidelity_redemptions where client_id = %s and kind = 'pontos'), 0) as usados""",
        (client_id, ini, client_id, ini, client_id))
    ganhos = int((Decimal(r["gasto"] or 0) * taxa).quantize(Decimal(1), rounding=ROUND_DOWN))
    saldo = ganhos - int(r["usados"] or 0)
    valor_ponto = (num(c["valor_resgate"], 0) or 0) / Decimal(c["pontos_resgate"])
    return {"ganhos": ganhos, "usados": int(r["usados"] or 0), "saldo": max(0, saldo),
            "vale": brl((Decimal(max(0, saldo)) // c["pontos_resgate"]) * (num(c["valor_resgate"], 0) or 0)),
            "falta": max(0, c["pontos_resgate"] - saldo), "gasto": brl(r["gasto"]), "valor_ponto": valor_ponto}


def resgatar(id_cliente, tipo, id_animal=None, qtd_resgates=1, obs=""):
    _init()
    c = config()
    client = db._resolve_client_pg(id_cliente)
    if not client:
        raise ValueError("Cliente não encontrado.")
    n = max(1, int(qtd_resgates or 1))
    if tipo == "cartao":
        pet = next((p for p in cartao_pets(client["id"], c) if p["id_animal"] == str(id_animal)), None)
        if not pet or pet["premios"] < n:
            raise ValueError("Ainda não completou o cartão.")
        pts, valor, nota = 0, 0, f"{c['cartao_premio']} (cartão de {c['cartao_meta']} carimbos)"
    elif tipo == "pontos":
        saldo = pontos(client["id"], c)["saldo"]
        pts = n * c["pontos_resgate"]
        if pts > saldo:
            raise ValueError(f"Saldo insuficiente: {saldo} pontos.")
        valor = n * (num(c["valor_resgate"], 0) or 0)
        nota = f"{pts} pontos = {brl(valor)} de desconto"
    else:
        raise ValueError("Tipo de resgate inválido.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""insert into public.fidelity_redemptions (client_id, animal_id, kind, points, value, notes, created_by)
                           values (%s,%s,%s,%s,%s,%s,%s)""",
                        (client["id"], db._uuid_or_none(id_animal) if tipo == "cartao" else None, tipo, pts, valor,
                         (nota + (" · " + obs.strip() if obs and obs.strip() else ""))[:300], usuario_atual() or None))
        conn.commit()
    return nota


def ranking(limite=15):
    _init()
    c = config()
    ini = _inicio(c)
    rows = db._pg_fetchall(
        """with g as (select client_id, sum(net_total) v from public.tickets where status='paid'
                        and coalesce(record_type,'ticket') <> 'budget' and ticket_date >= %s and client_id is not null group by 1
                      union all
                      select client_id, sum(total) from public.petshop_sales where status='paga' and sold_at >= %s
                        and client_id is not null group by 1)
           select c.id, c.name, sum(g.v) gasto from g join public.clients c on c.id = g.client_id
            group by c.id, c.name order by gasto desc limit %s""", (ini, ini, limite))
    out = []
    for r in rows:
        p = pontos(r["id"], c)
        out.append({"id": str(r["id"]), "nome": r["name"], "gasto": brl(r["gasto"]), "saldo": p["saldo"], "vale": p["vale"]})
    return out


def resgates_recentes(limite=15):
    _init()
    rows = db._pg_fetchall(
        """select r.*, c.name as cliente, a.name as pet from public.fidelity_redemptions r
             join public.clients c on c.id = r.client_id left join public.animals a on a.id = r.animal_id
            order by r.created_at desc limit %s""", (limite,))
    return [{"quando": r["created_at"].strftime("%d/%m/%Y %H:%M"), "cliente": r["cliente"], "pet": r.get("pet") or "",
             "tipo": "Cartão" if r["kind"] == "cartao" else "Pontos", "nota": r.get("notes") or "",
             "por": r.get("created_by") or "", "id_cliente": str(r["client_id"])} for r in rows]


def register_fidelidade_routes(app):
    from .portal_routes import tutor_obrigatorio

    @app.route("/fidelidade")
    def fidelidade():
        c = config()
        q = (request.args.get("q") or "").strip()
        from .pacotes_db import buscar_pets
        escolhido = None
        if request.args.get("id_animal"):
            a = db._resolve_animal_pg(request.args.get("id_animal"))
            if a:
                cl = db._resolve_client_pg(str(a["client_id"]))
                escolhido = {"id_animal": str(a["id"]), "id_cliente": str(cl["id"]), "pet": a.get("name"), "tutor": cl.get("name"),
                             "cartao": cartao_pets(cl["id"], c), "pontos": pontos(cl["id"], c)}
        return render_template("fidelidade.html", cfg=c, q=q, achados=buscar_pets(q) if q else [], escolhido=escolhido,
                               ranking=ranking(), resgates=resgates_recentes())

    @app.route("/fidelidade/resgatar", methods=["POST"])
    def fidelidade_resgatar():
        try:
            nota = resgatar(request.form.get("id_cliente"), request.form.get("tipo"), request.form.get("id_animal"),
                            request.form.get("qtd") or 1, request.form.get("obs") or "")
            flash(f"Resgate registrado: {nota}. Dê o desconto no ticket/venda.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        return redirect(url_for("fidelidade", id_animal=request.form.get("id_animal_volta") or ""))

    @app.route("/fidelidade/ajustes", methods=["POST"])
    def fidelidade_ajustes():
        try:
            atual = config()
            f = request.form
            salvar_ajustes("fidelidade", {
                "cartao_ativo": f.get("cartao_ativo") == "1", "cartao_meta": int(num(f.get("cartao_meta"), 10) or 10),
                "cartao_premio": (f.get("cartao_premio") or "1 banho grátis")[:80],
                "pontos_ativo": f.get("pontos_ativo") == "1",
                "pontos_por_real": str(num(f.get("pontos_por_real"), 1)).replace(".", ","),
                "pontos_resgate": int(num(f.get("pontos_resgate"), 100) or 100),
                "valor_resgate": f"{num(f.get('valor_resgate'), 10):.2f}".replace(".", ","),
                "inicio": atual["inicio"]})
            flash("Programa de fidelidade salvo.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        return redirect(url_for("fidelidade"))

    @app.route("/portal/fidelidade")
    @tutor_obrigatorio
    def portal_fidelidade(clientes):
        if not recurso_no_portal("fidelidade"):
            return redirect(url_for("portal_inicio"))
        c = config()
        cartoes, pts = [], None
        for cl in clientes:
            cartoes += cartao_pets(cl["id"], c)
            p = pontos(cl["id"], c)
            pts = p if pts is None else {**pts, "saldo": pts["saldo"] + p["saldo"]}
        return render_template("portal_fidelidade.html", cfg=c, cartoes=cartoes, pontos=pts)
