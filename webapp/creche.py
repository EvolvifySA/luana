"""
webapp/creche.py — Creche (day care): o pet passa o dia e volta para casa.

  * Presença do dia: agendado → chegou → saiu (ou faltou), com lotação máxima.
  * Diária avulsa (gera cobrança na chegada) ou pacote de diárias (desconta 1 por dia, com validade).
  * Portal: o tutor vê o saldo do pacote e agenda os dias (Ajustes → Portal do tutor liga/desliga).

Faz parte do módulo Hotel (planos: hospedagem e creche). Endpoints creche_* e portal_creche.
Tabelas: creche_plans, creche_credits, creche_days. Ajustes: app_settings 'creche'.
"""

import logging
import uuid as _uuid
from datetime import date, datetime, timedelta

from flask import flash, redirect, render_template, request, url_for

from . import db
from .extras_comum import ajustes, salvar_ajustes, num, brl, usuario_atual, cobrar, recurso_no_portal

log = logging.getLogger(__name__)

PADRAO = {"diaria": "60,00", "capacidade": 20, "entrada": "07:00", "saida": "19:00", "aceitar_portal": True}
STATUS = {"agendado": ("Agendado", "pill-blue"), "presente": ("Na creche", "pill-green"),
          "saiu": ("Já saiu", "pill-soft"), "faltou": ("Faltou", "pill-red"), "cancelado": ("Cancelado", "pill-gray")}
CONTA = ("presente", "saiu")          # dias que consomem diária
_pronto = {"ok": False}


def _init():
    if _pronto["ok"]:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""create table if not exists public.creche_plans (
                id uuid primary key default gen_random_uuid(), name text not null, days int not null,
                validity_days int not null default 30, price numeric(10,2) not null, active boolean not null default true,
                created_at timestamptz not null default now())""")
            cur.execute("""create table if not exists public.creche_credits (
                id uuid primary key default gen_random_uuid(), plan_id uuid, name text not null,
                client_id uuid not null references public.clients(id) on delete cascade,
                animal_id uuid not null references public.animals(id) on delete cascade,
                days_total int not null, price numeric(10,2) not null default 0,
                start_date date not null default current_date, expires_on date not null,
                ticket_id uuid, sale_token text unique, cancelled_at timestamptz, created_by text,
                created_at timestamptz not null default now())""")
            cur.execute("""create table if not exists public.creche_days (
                id uuid primary key default gen_random_uuid(),
                client_id uuid not null references public.clients(id) on delete cascade,
                animal_id uuid not null references public.animals(id) on delete cascade,
                day date not null,
                status text not null default 'agendado' check (status in ('agendado','presente','saiu','faltou','cancelado')),
                check_in time, check_out time, credit_id uuid references public.creche_credits(id) on delete set null,
                price numeric(10,2), ticket_id uuid, source text not null default 'equipe', notes text,
                created_by text, created_at timestamptz not null default now())""")
            cur.execute("create unique index if not exists creche_days_pet_dia on public.creche_days (animal_id, day) "
                        "where status <> 'cancelado'")
            for t in ("creche_plans", "creche_credits", "creche_days"):
                cur.execute(f"alter table public.{t} enable row level security")
        conn.commit()
    _pronto["ok"] = True


def config():
    c = ajustes("creche", PADRAO)
    try:
        c["capacidade"] = int(c.get("capacidade") or 0)
    except (TypeError, ValueError):
        c["capacidade"] = 0
    return c


# ─── Pacotes ──────────────────────────────────────────────────────────────────
def planos(so_ativos=False):
    _init()
    rows = db._pg_fetchall("select * from public.creche_plans" + (" where active" if so_ativos else "")
                           + " order by active desc, days")
    return [{"id": str(r["id"]), "nome": r["name"], "dias": r["days"], "validade": r["validity_days"],
             "preco": r["price"], "preco_txt": brl(r["price"]), "ativo": r["active"],
             "por_dia": brl(r["price"] / r["days"]) if r["days"] else ""} for r in rows]


def salvar_plano(dados):
    _init()
    nome = (dados.get("nome") or "").strip()[:120]
    dias = int(num(dados.get("dias"), 0) or 0)
    validade = int(num(dados.get("validade"), 30) or 30)
    preco = num(dados.get("preco"), 0) or 0
    if not nome or dias < 1 or preco <= 0:
        raise ValueError("Preencha nome, nº de diárias e preço.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("insert into public.creche_plans (name, days, validity_days, price) values (%s,%s,%s,%s)",
                        (nome, dias, validade, preco))
        conn.commit()


def alternar_plano(plano_id):
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.creche_plans set active = not active where id = %s::uuid", (plano_id,))
        conn.commit()


def _creditos_sql(onde, args):
    return db._pg_fetchall(
        f"""select k.*, a.name as pet, c.name as tutor,
                   (select count(*) from public.creche_days d where d.credit_id = k.id and d.status in ('presente','saiu')) as usados
              from public.creche_credits k join public.animals a on a.id = k.animal_id join public.clients c on c.id = k.client_id
             where k.cancelled_at is null and {onde} order by k.expires_on""", args)


def _map_credito(r):
    rest = int(r["days_total"]) - int(r["usados"] or 0)
    return {"id": str(r["id"]), "nome": r["name"], "pet": r["pet"], "tutor": r["tutor"],
            "id_cliente": str(r["client_id"]), "id_animal": str(r["animal_id"]),
            "total": r["days_total"], "usados": int(r["usados"] or 0), "restantes": rest,
            "validade": r["expires_on"].strftime("%d/%m/%Y"), "vencido": r["expires_on"] < date.today()}


def creditos_ativos():
    _init()
    return [c for c in map(_map_credito, _creditos_sql("k.expires_on >= current_date", ())) if c["restantes"] > 0]


def creditos_do_pet(animal_id, dia=None):
    _init()
    dia = dia or date.today()
    return [c for c in map(_map_credito, _creditos_sql("k.animal_id = %s and k.expires_on >= %s", (animal_id, dia)))
            if c["restantes"] > 0]


def vender(dados):
    _init()
    p = db._pg_fetchone("select * from public.creche_plans where id = %s::uuid and active",
                        (db._uuid_or_none(dados.get("plano_id")),)) if db._uuid_or_none(dados.get("plano_id")) else None
    if not p:
        raise ValueError("Escolha o pacote.")
    animal = db._resolve_animal_pg(dados.get("id_animal"))
    if not animal:
        raise ValueError("Escolha o pet.")
    token = (dados.get("token") or "").strip()[:64] or str(_uuid.uuid4())
    if db._pg_fetchone("select 1 from public.creche_credits where sale_token = %s", (token,)):
        return
    inicio = date.today()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""insert into public.creche_credits (plan_id, name, client_id, animal_id, days_total, price,
                             start_date, expires_on, sale_token, created_by)
                           values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                        (p["id"], p["name"], animal["client_id"], animal["id"], p["days"], p["price"], inicio,
                         inicio + timedelta(days=p["validity_days"] - 1), token, usuario_atual() or None))
            cid = str(cur.fetchone()[0])
        conn.commit()
    pago = dados.get("pago") == "1"
    tid = cobrar(animal["client_id"], animal["id"], f"Creche · pacote {p['name']} ({p['days']} diárias)", p["price"],
                 pago=pago, forma=dados.get("forma") or "")
    if tid:
        with db._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("update public.creche_credits set ticket_id=%s::uuid where id=%s::uuid", (tid, cid))
            conn.commit()


# ─── Dias ─────────────────────────────────────────────────────────────────────
def _map_dia(r):
    rot, cls = STATUS.get(r["status"], (r["status"], "pill-gray"))
    return {"id": str(r["id"]), "pet": r["pet"], "tutor": r["tutor"], "dia": r["day"].strftime("%d/%m/%Y"),
            "dia_iso": r["day"].isoformat(), "status": r["status"], "status_txt": rot, "status_cls": cls,
            "entrada": r["check_in"].strftime("%H:%M") if r.get("check_in") else "",
            "saida": r["check_out"].strftime("%H:%M") if r.get("check_out") else "",
            "pacote": r.get("pacote") or "", "preco": r.get("price"), "origem": r.get("source"),
            "id_cliente": str(r["client_id"]), "id_animal": str(r["animal_id"]), "obs": r.get("notes") or ""}


def dias(dia):
    _init()
    rows = db._pg_fetchall(
        """select d.*, a.name as pet, c.name as tutor, k.name as pacote from public.creche_days d
             join public.animals a on a.id = d.animal_id join public.clients c on c.id = d.client_id
        left join public.creche_credits k on k.id = d.credit_id
            where d.day = %s order by d.status = 'cancelado', lower(a.name)""", (dia,))
    return [_map_dia(r) for r in rows]


def agendar(id_animal, dia, origem="equipe", obs=""):
    _init()
    animal = db._resolve_animal_pg(id_animal)
    if not animal:
        raise ValueError("Escolha o pet.")
    if not dia:
        raise ValueError("Escolha o dia.")
    if origem == "portal" and dia < date.today():
        raise ValueError("Escolha hoje ou um dia futuro.")
    cfg = config()
    ocupados = db._pg_fetchone("select count(*) n from public.creche_days where day=%s and status in ('agendado','presente')",
                               (dia,))["n"]
    if cfg["capacidade"] and ocupados >= cfg["capacidade"]:
        raise ValueError(f"A creche está lotada em {dia.strftime('%d/%m')}.")
    if db._pg_fetchone("select 1 from public.creche_days where animal_id=%s and day=%s and status <> 'cancelado'",
                       (animal["id"], dia)):
        raise ValueError(f"{(animal.get('name') or 'O pet').title()} já está na creche em {dia.strftime('%d/%m')}.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""insert into public.creche_days (client_id, animal_id, day, source, notes, created_by)
                           values (%s,%s,%s,%s,%s,%s)""",
                        (animal["client_id"], animal["id"], dia, origem, (obs or "").strip()[:300] or None,
                         usuario_atual() or None))
        conn.commit()


def mudar(dia_id, acao):
    """chegou / saiu / faltou / cancelar / desfazer. Na chegada desconta do pacote ou cobra a diária."""
    _init()
    r = db._pg_fetchone("select * from public.creche_days where id = %s::uuid", (dia_id,))
    if not r:
        raise ValueError("Registro não encontrado.")
    agora = datetime.now().strftime("%H:%M")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if acao == "chegou":
                credito = creditos_do_pet(r["animal_id"], r["day"])
                credito_id = credito[0]["id"] if credito else None
                preco = None if credito_id else (num(config()["diaria"], 0) or 0)
                cur.execute("""update public.creche_days set status='presente', check_in=coalesce(check_in, %s),
                                 credit_id=%s, price=%s where id=%s::uuid""", (agora, credito_id, preco, dia_id))
            elif acao == "saiu":
                cur.execute("update public.creche_days set status='saiu', check_out=%s where id=%s::uuid", (agora, dia_id))
            elif acao == "faltou":
                cur.execute("update public.creche_days set status='faltou' where id=%s::uuid", (dia_id,))
            elif acao == "cancelar":
                cur.execute("update public.creche_days set status='cancelado' where id=%s::uuid", (dia_id,))
            elif acao == "desfazer":
                if r.get("ticket_id"):
                    raise ValueError("A diária já foi cobrada; apague a cobrança antes.")
                cur.execute("""update public.creche_days set status='agendado', check_in=null, check_out=null,
                                 credit_id=null, price=null where id=%s::uuid""", (dia_id,))
            else:
                raise ValueError("Ação inválida.")
        conn.commit()
    # Diária avulsa vira cobrança na chegada.
    if acao == "chegou":
        r2 = db._pg_fetchone("select * from public.creche_days where id = %s::uuid", (dia_id,))
        if r2 and not r2.get("credit_id") and r2.get("price") and not r2.get("ticket_id"):
            tid = cobrar(r2["client_id"], r2["animal_id"], f"Creche · diária {r2['day'].strftime('%d/%m/%Y')}", r2["price"])
            with db._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("update public.creche_days set ticket_id=%s::uuid where id=%s::uuid", (tid, dia_id))
                conn.commit()
            return "avulsa"
        return "pacote"


def do_tutor(ids_clientes):
    _init()
    ids = [str(i) for i in ids_clientes]
    proximos = [_map_dia(r) for r in db._pg_fetchall(
        """select d.*, a.name as pet, c.name as tutor, k.name as pacote from public.creche_days d
             join public.animals a on a.id=d.animal_id join public.clients c on c.id=d.client_id
        left join public.creche_credits k on k.id=d.credit_id
            where d.client_id = any(%s::uuid[]) and d.day >= current_date - 14 and d.status <> 'cancelado'
            order by d.day desc limit 30""", (ids,))]
    saldos = [c for c in map(_map_credito, _creditos_sql("k.client_id = any(%s::uuid[]) and k.expires_on >= current_date", (ids,)))]
    return proximos, saldos


# ─── Rotas ────────────────────────────────────────────────────────────────────
def register_creche_routes(app):
    from .portal_routes import tutor_obrigatorio
    from . import portal_db

    def _voltar(padrao):
        v = request.form.get("voltar") or ""
        return redirect(v if v.startswith("/") and not v.startswith("//") else padrao)

    @app.route("/creche", methods=["GET", "POST"])
    def creche():
        if request.method == "POST":
            try:
                d = db._parse_date(request.form.get("data"))
                for i in range(max(1, min(int(request.form.get("repetir") or 1), 30))):
                    agendar(request.form.get("id_animal"), d + timedelta(days=i) if d else None, "equipe",
                            request.form.get("obs"))
                flash("Agendado na creche.", "success")
            except ValueError as e:
                flash(str(e), "warning")
            return redirect(url_for("creche", dia=request.form.get("data") or ""))
        dia = db._parse_date(request.args.get("dia")) or date.today()
        q = (request.args.get("q") or "").strip()
        from .pacotes_db import buscar_pets
        escolhido = None
        if request.args.get("id_animal"):
            a = db._resolve_animal_pg(request.args.get("id_animal"))
            if a:
                c = db._resolve_client_pg(str(a["client_id"]))
                escolhido = {"id_animal": str(a["id"]), "id_cliente": str(c["id"]), "pet": a.get("name"), "tutor": c.get("name"),
                             "saldo": creditos_do_pet(a["id"], dia)}
        lista = dias(dia)
        cfg = config()
        return render_template("creche.html", dia=dia, lista=lista, cfg=cfg, planos=planos(),
                               creditos=creditos_ativos(), q=q, achados=buscar_pets(q) if q else [],
                               escolhido=escolhido, ontem=dia - timedelta(days=1), amanha=dia + timedelta(days=1),
                               ocupados=sum(1 for x in lista if x["status"] in ("agendado", "presente")),
                               token=str(_uuid.uuid4()))

    @app.route("/creche/dia/<dia_id>", methods=["POST"])
    def creche_mudar(dia_id):
        try:
            r = mudar(dia_id, request.form.get("acao"))
            if r == "avulsa":
                flash("Chegada registrada. A diária avulsa foi lançada como cobrança.", "success")
            elif r == "pacote":
                flash("Chegada registrada. Descontou 1 diária do pacote.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        return _voltar(url_for("creche"))

    @app.route("/creche/pacotes", methods=["POST"])
    def creche_pacotes():
        try:
            if request.form.get("acao") == "vender":
                vender(request.form)
                flash("Pacote de creche vendido e cobrança lançada.", "success")
            elif request.form.get("acao") == "alternar":
                alternar_plano(request.form.get("plano_id"))
            else:
                salvar_plano(request.form)
                flash("Pacote criado.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("creche: falha nos pacotes")
            flash("Não foi possível salvar.", "danger")
        return _voltar(url_for("creche"))

    @app.route("/creche/ajustes", methods=["POST"])
    def creche_ajustes():
        try:
            salvar_ajustes("creche", {"diaria": f"{num(request.form.get('diaria'), 0):.2f}".replace(".", ","),
                                      "capacidade": int(num(request.form.get("capacidade"), 0) or 0),
                                      "entrada": (request.form.get("entrada") or "")[:5],
                                      "saida": (request.form.get("saida") or "")[:5],
                                      "aceitar_portal": request.form.get("aceitar_portal") == "1"})
            flash("Ajustes da creche salvos.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        return redirect(url_for("creche"))

    @app.route("/portal/creche", methods=["GET", "POST"])
    @tutor_obrigatorio
    def portal_creche(clientes):
        if not recurso_no_portal("creche"):
            return redirect(url_for("portal_inicio"))
        cfg = config()
        ids = [str(c["id"]) for c in clientes]
        if request.method == "POST":
            if request.form.get("cancelar"):
                with db._pg_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute("""update public.creche_days set status='cancelado' where id=%s::uuid
                                         and client_id = any(%s::uuid[]) and status='agendado' and day >= current_date""",
                                    (db._uuid_or_none(request.form.get("cancelar")), ids))
                    conn.commit()
                flash("Dia cancelado.", "ok")
                return redirect(url_for("portal_creche"))
            if not cfg.get("aceitar_portal", True):
                flash("No momento a creche é agendada com a equipe.", "erro")
                return redirect(url_for("portal_creche"))
            animal = portal_db.animal_do_tutor(request.form.get("id_animal"), clientes)
            if not animal:
                flash("Escolha o pet.", "erro")
                return redirect(url_for("portal_creche"))
            dias_ok, erros = 0, []
            for d in request.form.getlist("dias")[:14]:
                try:
                    agendar(str(animal["id"]), db._parse_date(d), "portal")
                    dias_ok += 1
                except ValueError as e:
                    erros.append(str(e))
            if dias_ok:
                flash(f"{dias_ok} dia(s) agendado(s) na creche.", "ok")
            for e in erros[:3]:
                flash(e, "erro")
            return redirect(url_for("portal_creche"))
        proximos, saldos = do_tutor(ids)
        hoje = date.today()
        return render_template("portal_creche.html", cfg=cfg, animais=portal_db.animais_do_tutor(clientes),
                               proximos=proximos, saldos=saldos, diaria=brl(num(cfg["diaria"], 0) or 0),
                               dias_op=[hoje + timedelta(days=i) for i in range(0, 21) if (hoje + timedelta(days=i)).weekday() < 6])
