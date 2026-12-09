"""
webapp/requisicoes.py — Requisição e encaminhamento (mesmo padrão do Emitir receita).

  * Requisição de exames: lista de exames + observações, para o laboratório / clínica de imagem.
  * Encaminhamento: para outro colega / especialista, com o motivo e o resumo do caso.
Sai em PDF no visual da clínica (logo, patinhas, dados do tutor e do pet automáticos).
Modelos salvos reaproveitam o texto em qualquer cliente.

Tabelas: clinical_requests, clinical_request_templates. Endpoints requisicao* (área Atendimento,
módulo Atendimento clínico). Aba "Requisições" no pet.
"""

import logging
from datetime import date

from flask import flash, redirect, render_template, request, session, url_for

import config

from . import db

log = logging.getLogger(__name__)

TIPOS = {"requisicao": "Requisição de exames", "encaminhamento": "Encaminhamento"}
EXAMES_RAPIDOS = ["Hemograma completo", "Bioquímico (ALT, FA, ureia, creatinina)", "Perfil hepático", "Perfil renal",
                  "Urinálise (EAS)", "Parasitológico de fezes", "Ultrassonografia abdominal", "Radiografia de tórax",
                  "Ecocardiograma", "Eletrocardiograma", "Citologia", "Teste rápido (FIV/FeLV)", "Teste rápido (Cinomose/Parvo)",
                  "Glicemia", "T4 total", "Cultura e antibiograma"]
_pronto = {"ok": False}


def _init():
    if _pronto["ok"]:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""create table if not exists public.clinical_requests (
                id uuid primary key default gen_random_uuid(),
                client_id uuid references public.clients(id) on delete cascade,
                animal_id uuid references public.animals(id) on delete set null,
                kind text not null default 'requisicao' check (kind in ('requisicao','encaminhamento')),
                doc_date date not null default current_date, recipient text, body text not null,
                veterinarian text, crmv text, created_by text, created_at timestamptz not null default now())""")
            cur.execute("""create table if not exists public.clinical_request_templates (
                id uuid primary key default gen_random_uuid(), name text not null, kind text not null,
                recipient text, body text not null, created_at timestamptz not null default now())""")
            for t in ("clinical_requests", "clinical_request_templates"):
                cur.execute(f"alter table public.{t} enable row level security")
        conn.commit()
    _pronto["ok"] = True


def _map(r):
    return {"id": str(r["id"]), "tipo": r["kind"], "tipo_txt": TIPOS.get(r["kind"], r["kind"]),
            "data": r["doc_date"].strftime("%d/%m/%Y"), "destino": r.get("recipient") or "", "texto": r["body"],
            "veterinario": r.get("veterinarian") or "", "crmv": r.get("crmv") or "",
            "id_cliente": str(r["client_id"]) if r.get("client_id") else "",
            "id_animal": str(r["animal_id"]) if r.get("animal_id") else ""}


def do_pet(id_cliente, id_animal):
    _init()
    client = db._resolve_client_pg(id_cliente)
    animal = db._resolve_animal_pg(id_animal)
    if not client or not animal:
        return []
    return [_map(r) for r in db._pg_fetchall(
        "select * from public.clinical_requests where client_id=%s and animal_id=%s order by doc_date desc, created_at desc",
        (client["id"], animal["id"]))]


def get(req_id):
    _init()
    if not db._uuid_or_none(req_id):
        return None
    r = db._pg_fetchone("select * from public.clinical_requests where id=%s::uuid", (req_id,))
    return _map(r) if r else None


def modelos():
    _init()
    return [{"id": str(r["id"]), "nome": r["name"], "tipo": r["kind"], "destino": r.get("recipient") or "", "texto": r["body"]}
            for r in db._pg_fetchall("select * from public.clinical_request_templates order by lower(name)")]


def _dados(form):
    tipo = form.get("tipo") if form.get("tipo") in TIPOS else "requisicao"
    texto = (form.get("texto") or "").strip()[:6000]
    if not texto:
        raise ValueError("Escreva o que está sendo pedido.")
    return {"tipo": tipo, "texto": texto, "destino": (form.get("destino") or "").strip()[:200] or None,
            "data": db._parse_date(form.get("data")) or date.today(),
            "vet": (form.get("veterinario") or "").strip()[:160] or None, "crmv": (form.get("crmv") or "").strip()[:40] or None}


def salvar(form, id_cliente, id_animal, req_id=None, usuario=""):
    _init()
    d = _dados(form)
    client = db._resolve_client_pg(id_cliente)
    animal = db._resolve_animal_pg(id_animal)
    if not client or not animal:
        raise ValueError("Cliente ou pet não encontrado.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if req_id:
                cur.execute("""update public.clinical_requests set kind=%s, doc_date=%s, recipient=%s, body=%s,
                                 veterinarian=%s, crmv=%s where id=%s::uuid""",
                            (d["tipo"], d["data"], d["destino"], d["texto"], d["vet"], d["crmv"], req_id))
                novo = req_id
            else:
                cur.execute("""insert into public.clinical_requests (client_id, animal_id, kind, doc_date, recipient, body,
                                 veterinarian, crmv, created_by) values (%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                            (client["id"], animal["id"], d["tipo"], d["data"], d["destino"], d["texto"], d["vet"], d["crmv"],
                             usuario or None))
                novo = str(cur.fetchone()[0])
            if form.get("salvar_modelo") and (form.get("modelo_nome") or "").strip():
                cur.execute("""insert into public.clinical_request_templates (name, kind, recipient, body)
                               values (%s,%s,%s,%s)""", (form.get("modelo_nome").strip()[:120], d["tipo"], d["destino"], d["texto"]))
        conn.commit()
    return novo


def register_requisicoes_routes(app):
    from .pdf_utils import pdf_context, render_pdf_response

    def _contexto(req):
        cliente = db.get_cliente(req["id_cliente"])
        animal = next((a for a in db.get_animais_cliente(req["id_cliente"])
                       if str(a.get("id_animal")) == req["id_animal"]), {})
        from .routes import _data_extenso, _idade_curta
        if animal:
            animal = {**animal, "idade": _idade_curta(animal.get("nascimento"))}
        return pdf_context(req=req, cliente=cliente, animal=animal, clinica=config.CLINICA,
                           data_ext=_data_extenso(req["data"]))

    @app.route("/clientes/<id_cliente>/animais/<id_animal>/requisicao", methods=["GET", "POST"])
    def nova_requisicao(id_cliente, id_animal):
        return _form(id_cliente, id_animal)

    @app.route("/requisicao/<req_id>/editar", methods=["GET", "POST"])
    def requisicao_editar(req_id):
        req = get(req_id)
        if not req:
            flash("Requisição não encontrada.", "warning")
            return redirect(url_for("dashboard"))
        return _form(req["id_cliente"], req["id_animal"], req)

    def _form(id_cliente, id_animal, req=None):
        cliente = db.get_cliente(id_cliente)
        animal = next((a for a in db.get_animais_cliente(id_cliente) if str(a.get("id_animal")) == str(id_animal)), {})
        form = req or {"tipo": request.args.get("tipo") or "requisicao", "data": date.today().strftime("%d/%m/%Y"),
                       "veterinario": "", "crmv": ""}
        if request.method == "POST":
            form = request.form.to_dict()
            try:
                u = (session.get("usuario") or {}).get("nome", "")
                novo = salvar(request.form, id_cliente, id_animal, req["id"] if req else None, u)
                if request.form.get("salvar_modelo") and request.form.get("modelo_nome"):
                    flash(f"Modelo “{request.form.get('modelo_nome')}” salvo.", "success")
                flash("Requisição salva. Abrindo para imprimir…" if form.get("tipo") == "requisicao" else
                      "Encaminhamento salvo. Abrindo para imprimir…", "success")
                return redirect(url_for("requisicao_ver", req_id=novo))
            except ValueError as e:
                flash(str(e), "warning")
        return render_template("requisicao_form.html", cliente=cliente, animal=animal, id_cliente=id_cliente,
                               id_animal=id_animal, form=form, editando=req, tipos=TIPOS, exames=EXAMES_RAPIDOS,
                               modelos=modelos(), anteriores=do_pet(id_cliente, id_animal)[:10] if not req else [])

    @app.route("/requisicao/<req_id>")
    def requisicao_ver(req_id):
        req = get(req_id)
        if not req:
            flash("Requisição não encontrada.", "warning")
            return redirect(url_for("dashboard"))
        return render_template("requisicao_print.html", tela=True, **_contexto(req))

    @app.route("/requisicao/<req_id>/pdf")
    def requisicao_pdf(req_id):
        req = get(req_id)
        if not req:
            return redirect(url_for("dashboard"))
        return render_pdf_response("requisicao_print.html", f"{req['tipo']}-{req_id}.pdf", **_contexto(req))

    @app.route("/requisicao/<req_id>/apagar", methods=["POST"])
    def requisicao_apagar(req_id):
        req = get(req_id)
        if req:
            with db._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("delete from public.clinical_requests where id=%s::uuid", (req_id,))
                conn.commit()
            flash("Apagado.", "success")
            return redirect(url_for("cliente", id_cliente=req["id_cliente"], animal=req["id_animal"], secao="requisicoes") + "#historico")
        return redirect(url_for("dashboard"))
