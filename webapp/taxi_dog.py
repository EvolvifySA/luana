"""
webapp/taxi_dog.py — Táxi dog (busca e entrega do pet).

Cada corrida é uma busca ou uma entrega, ligada (opcional) a um banho/tosa, hospedagem, creche
ou pedido da loja. A tela do dia mostra a rota do motorista com mapa e WhatsApp "estou a caminho".
O tutor pede pelo portal (Ajustes → Portal do tutor liga/desliga).

Endpoints: taxi_* (equipe; módulo hotel OU pet shop) e portal_taxi (tutor).
Tabela: public.taxi_runs. Configuração: app_settings 'taxi_dog'.
"""

import logging
from datetime import date, timedelta
from urllib.parse import quote

from flask import flash, redirect, render_template, request, url_for

from . import db
from .extras_comum import ajustes, salvar_ajustes, num, brl, usuario_atual, endereco_cliente, cobrar, recurso_no_portal

log = logging.getLogger(__name__)

STATUS = {
    "pendente":  ("Pedido do tutor", "pill-amber"),
    "agendado":  ("Agendado", "pill-blue"),
    "a_caminho": ("A caminho", "pill-soft"),
    "concluido": ("Concluído", "pill-green"),
    "cancelado": ("Cancelado", "pill-gray"),
}
TIPOS = {"banho": "Banho e tosa", "hotel": "Hotel", "creche": "Creche", "loja": "Pedido da loja", "avulso": "Avulso"}
SENTIDOS = {"busca": "Buscar em casa", "entrega": "Levar para casa"}
PADRAO = {"taxa": "15,00", "motoristas": "", "aceitar_portal": True, "aviso_portal": ""}

_pronto = {"ok": False}


def _init():
    if _pronto["ok"]:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.taxi_runs (
                    id uuid primary key default gen_random_uuid(),
                    kind text not null default 'avulso',
                    ref_id uuid,
                    client_id uuid references public.clients(id) on delete cascade,
                    animal_id uuid references public.animals(id) on delete set null,
                    pet_name text, tutor_name text, phone text,
                    direction text not null default 'busca' check (direction in ('busca', 'entrega')),
                    run_date date not null,
                    run_time time,
                    address text,
                    fee numeric(10,2) not null default 0,
                    status text not null default 'agendado'
                        check (status in ('pendente', 'agendado', 'a_caminho', 'concluido', 'cancelado')),
                    driver text,
                    notes text,
                    source text not null default 'equipe',
                    ticket_id uuid,
                    created_by text,
                    created_at timestamptz not null default now(),
                    updated_at timestamptz not null default now()
                )""")
            cur.execute("create index if not exists taxi_runs_dia on public.taxi_runs (run_date, run_time)")
            cur.execute("alter table public.taxi_runs enable row level security")
        conn.commit()
    _pronto["ok"] = True


def config():
    return ajustes("taxi_dog", PADRAO)


def motoristas():
    return [m.strip() for m in (config().get("motoristas") or "").replace(";", ",").split(",") if m.strip()]


def _voltar(padrao):
    v = request.form.get("voltar") or ""
    return redirect(v if v.startswith("/") and not v.startswith("//") else padrao)


def _hora(t):
    from .gestao_db import _hora as h
    return h(t)


def _map(r):
    rot, cls = STATUS.get(r["status"], (r["status"], "pill-gray"))
    fone = "".join(ch for ch in (r.get("phone") or "") if ch.isdigit())
    if len(fone) in (10, 11):
        fone = "55" + fone
    hora = r["run_time"].strftime("%H:%M") if r.get("run_time") else ""
    pet = (r.get("pet_name") or "seu pet").title()
    primeiro = (r.get("tutor_name") or "").split(" ")[0].title()
    msg = (f"Olá{', ' + primeiro if primeiro else ''}! O táxi dog está a caminho "
           f"{'para buscar' if r['direction'] == 'busca' else 'para levar'} o(a) {pet}. Chegamos em alguns minutos!")
    return {
        "id": str(r["id"]), "tipo": r["kind"], "tipo_txt": TIPOS.get(r["kind"], r["kind"]),
        "sentido": r["direction"], "sentido_txt": SENTIDOS.get(r["direction"], r["direction"]),
        "data": r["run_date"].strftime("%d/%m/%Y"), "data_iso": r["run_date"].isoformat(), "hora": hora,
        "pet": r.get("pet_name") or "", "tutor": r.get("tutor_name") or "", "fone": r.get("phone") or "",
        "endereco": r.get("address") or "", "taxa": r.get("fee") or 0, "taxa_txt": brl(r.get("fee") or 0),
        "status": r["status"], "status_txt": rot, "status_cls": cls, "motorista": r.get("driver") or "",
        "obs": r.get("notes") or "", "origem": r.get("source") or "equipe", "cobrado": bool(r.get("ticket_id")),
        "id_cliente": str(r["client_id"]) if r.get("client_id") else "",
        "id_animal": str(r["animal_id"]) if r.get("animal_id") else "",
        "mapa": ("https://www.google.com/maps/search/?api=1&query=" + quote(r["address"])) if r.get("address") else "",
        "zap": (f"https://wa.me/{fone}?text={quote(msg)}") if len(fone) >= 12 else "",
    }


def listar(dia=None, ate=None, status=None):
    _init()
    dia = dia or date.today()
    ate = ate or dia
    sql = "select * from public.taxi_runs where run_date between %s and %s"
    args = [dia, ate]
    if status:
        sql += " and status = %s"
        args.append(status)
    sql += " order by run_date, run_time nulls last, created_at"
    return [_map(r) for r in db._pg_fetchall(sql, tuple(args))]


def pendentes_portal():
    _init()
    return [_map(r) for r in db._pg_fetchall(
        "select * from public.taxi_runs where status = 'pendente' order by run_date, run_time nulls last")]


def criar(dados, origem="equipe", usuario=""):
    """Cria 1 ou 2 corridas (busca e/ou entrega). Devolve a lista de ids."""
    _init()
    client = db._resolve_client_pg(dados.get("id_cliente"))
    animal = db._resolve_animal_pg(dados.get("id_animal")) if dados.get("id_animal") else None
    if not client:
        raise ValueError("Escolha o cliente / pet.")
    if animal and str(animal.get("client_id")) != str(client["id"]):
        raise ValueError("Esse pet não é deste cliente.")
    dia = db._parse_date(dados.get("data"))
    if not dia:
        raise ValueError("Informe o dia.")
    if origem == "portal" and dia < date.today():
        raise ValueError("Escolha hoje ou um dia futuro.")
    endereco = (dados.get("endereco") or "").strip()[:300] or endereco_cliente(client)
    if not endereco:
        raise ValueError("Informe o endereço.")
    sentido = dados.get("sentido") or "busca"
    sentidos = ["busca", "entrega"] if sentido == "ambos" else [sentido]
    if any(s not in SENTIDOS for s in sentidos):
        raise ValueError("Escolha buscar, levar ou os dois.")
    tipo = dados.get("tipo") if dados.get("tipo") in TIPOS else "avulso"
    taxa = num(dados.get("taxa"), None)
    if taxa is None:
        taxa = num(config()["taxa"], 0) or 0
    horas = {"busca": _hora(dados.get("hora")), "entrega": _hora(dados.get("hora_entrega") or dados.get("hora"))}
    status = "pendente" if origem == "portal" else "agendado"
    ids = []
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            for s in sentidos:
                cur.execute(
                    """insert into public.taxi_runs (kind, ref_id, client_id, animal_id, pet_name, tutor_name, phone,
                         direction, run_date, run_time, address, fee, status, driver, notes, source, created_by)
                       values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                    (tipo, db._uuid_or_none(dados.get("ref_id")), client["id"], animal["id"] if animal else None,
                     (animal or {}).get("name") or (dados.get("pet") or "").strip()[:80] or None,
                     client.get("name"), client.get("mobile") or client.get("phone"),
                     s, dia, horas[s], endereco, taxa, status,
                     (dados.get("motorista") or "").strip()[:80] or None,
                     (dados.get("obs") or "").strip()[:500] or None, origem, usuario or None))
                ids.append(str(cur.fetchone()[0]))
        conn.commit()
    return ids


def mudar_status(run_id, status, motorista=None):
    if status not in STATUS or not db._uuid_or_none(run_id):
        raise ValueError("Status inválido.")
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if motorista is not None:
                cur.execute("update public.taxi_runs set status=%s, driver=%s, updated_at=now() where id=%s::uuid",
                            (status, motorista.strip()[:80] or None, run_id))
            else:
                cur.execute("update public.taxi_runs set status=%s, updated_at=now() where id=%s::uuid", (status, run_id))
        conn.commit()


def cobrar_corrida(run_id):
    _init()
    r = db._pg_fetchone("select * from public.taxi_runs where id = %s::uuid", (run_id,))
    if not r:
        raise ValueError("Corrida não encontrada.")
    if r.get("ticket_id"):
        raise ValueError("Esta corrida já foi cobrada.")
    if not r.get("fee"):
        raise ValueError("A corrida está sem taxa.")
    desc = f"Táxi dog · {SENTIDOS[r['direction']].lower()} · {r['run_date'].strftime('%d/%m/%Y')}"
    tid = cobrar(r["client_id"], r.get("animal_id"), desc, r["fee"])
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.taxi_runs set ticket_id=%s::uuid, updated_at=now() where id=%s::uuid", (tid, run_id))
        conn.commit()
    return tid


def do_tutor(ids_clientes):
    _init()
    rows = db._pg_fetchall(
        """select * from public.taxi_runs where client_id = any(%s::uuid[])
             and run_date >= current_date - 7 order by run_date desc, run_time nulls last limit 20""",
        ([str(i) for i in ids_clientes],))
    return [_map(r) for r in rows]


def cancelar_pelo_tutor(run_id, ids_clientes):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.taxi_runs set status='cancelado', updated_at=now()
                            where id=%s::uuid and client_id = any(%s::uuid[]) and status in ('pendente','agendado')""",
                        (run_id, [str(i) for i in ids_clientes]))
            ok = cur.rowcount == 1
        conn.commit()
    if not ok:
        raise ValueError("Não dá para cancelar esta corrida. Fale com a equipe.")


# ─── Rotas ────────────────────────────────────────────────────────────────────
def register_taxi_routes(app):
    from .portal_routes import tutor_obrigatorio
    from . import portal_db

    @app.route("/taxi-dog", methods=["GET", "POST"])
    def taxi_dog():
        if request.method == "POST":
            try:
                ids = criar(request.form, "equipe", usuario_atual())
                flash("Corrida agendada." if len(ids) == 1 else "Busca e entrega agendadas.", "success")
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                log.exception("táxi: falha ao criar")
                flash("Não foi possível agendar a corrida.", "danger")
            return redirect(url_for("taxi_dog", dia=request.form.get("data") or ""))
        dia = db._parse_date(request.args.get("dia")) or date.today()
        q = (request.args.get("q") or "").strip()
        from .pacotes_db import buscar_pets
        achados = buscar_pets(q) if q else []
        escolhido = None
        if request.args.get("id_animal"):
            a = db._resolve_animal_pg(request.args.get("id_animal"))
            if a:
                c = db._resolve_client_pg(str(a["client_id"]))
                escolhido = {"id_animal": str(a["id"]), "id_cliente": str(c["id"]), "pet": a.get("name"),
                             "tutor": c.get("name"), "endereco": endereco_cliente(c)}
        corridas = listar(dia)
        return render_template("taxi_dog.html", dia=dia, corridas=corridas, pendentes=pendentes_portal(),
                               cfg=config(), motoristas=motoristas(), status=STATUS, tipos=TIPOS, sentidos=SENTIDOS,
                               achados=achados, q=q, escolhido=escolhido,
                               ontem=dia - timedelta(days=1), amanha=dia + timedelta(days=1),
                               total=sum(float(c["taxa"] or 0) for c in corridas if c["status"] != "cancelado"),
                               pre={"tipo": request.args.get("tipo") or "avulso", "ref_id": request.args.get("ref_id") or "",
                                    "data": request.args.get("data") or dia.isoformat(), "hora": request.args.get("hora") or "",
                                    "sentido": request.args.get("sentido") or "busca"})

    @app.route("/taxi-dog/<run_id>/status", methods=["POST"])
    def taxi_status(run_id):
        try:
            mudar_status(run_id, request.form.get("status"), request.form.get("motorista"))
        except ValueError as e:
            flash(str(e), "warning")
        return _voltar(url_for("taxi_dog"))

    @app.route("/taxi-dog/<run_id>/cobrar", methods=["POST"])
    def taxi_cobrar(run_id):
        try:
            cobrar_corrida(run_id)
            flash("Taxa lançada como cobrança (ticket pendente) na ficha do cliente.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("táxi: falha ao cobrar")
            flash("Não foi possível lançar a cobrança.", "danger")
        return _voltar(url_for("taxi_dog"))

    @app.route("/taxi-dog/ajustes", methods=["POST"])
    def taxi_ajustes():
        try:
            taxa = num(request.form.get("taxa"), 0)
            salvar_ajustes("taxi_dog", {"taxa": f"{taxa:.2f}".replace(".", ","),
                                        "motoristas": (request.form.get("motoristas") or "")[:300],
                                        "aceitar_portal": request.form.get("aceitar_portal") == "1",
                                        "aviso_portal": (request.form.get("aviso_portal") or "")[:300]})
            flash("Ajustes do táxi dog salvos.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        return redirect(url_for("taxi_dog"))

    # ─── Portal do tutor ──────────────────────────────────────────────────────
    @app.route("/portal/taxi-dog", methods=["GET", "POST"])
    @tutor_obrigatorio
    def portal_taxi(clientes):
        if not recurso_no_portal("taxi"):
            return redirect(url_for("portal_inicio"))
        cfg = config()
        ids = [str(c["id"]) for c in clientes]
        animais = portal_db.animais_do_tutor(clientes)
        if request.method == "POST":
            if request.form.get("cancelar"):
                try:
                    cancelar_pelo_tutor(request.form.get("cancelar"), ids)
                    flash("Pedido cancelado.", "ok")
                except ValueError as e:
                    flash(str(e), "erro")
                return redirect(url_for("portal_taxi"))
            if not cfg.get("aceitar_portal", True):
                flash("No momento os pedidos de táxi dog são feitos com a equipe.", "erro")
                return redirect(url_for("portal_taxi"))
            animal = portal_db.animal_do_tutor(request.form.get("id_animal"), clientes)
            if not animal:
                flash("Escolha o pet.", "erro")
                return redirect(url_for("portal_taxi"))
            try:
                d = dict(request.form.items())
                d.update({"id_cliente": str(animal["client_id"]), "id_animal": str(animal["id"]), "taxa": None})
                criar(d, "portal")
                flash("Pedido enviado! A equipe confirma o horário com você.", "ok")
            except ValueError as e:
                flash(str(e), "erro")
            return redirect(url_for("portal_taxi"))
        return render_template("portal_taxi.html", cfg=cfg, animais=animais, corridas=do_tutor(ids),
                               endereco=endereco_cliente(clientes[0]), taxa=brl(num(cfg["taxa"], 0) or 0),
                               tipos={k: v for k, v in TIPOS.items() if k in ("banho", "hotel", "creche", "avulso")},
                               hoje=date.today().isoformat())
