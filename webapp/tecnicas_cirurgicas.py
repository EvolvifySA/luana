"""
webapp/tecnicas_cirurgicas.py — Biblioteca de técnicas cirúrgicas.

O cirurgião salva a técnica com um nome (ex.: "OSH eletiva — cadela") e reaproveita em outras
cirurgias: ao agendar ou na descrição cirúrgica, escolhe a técnica salva e o texto vem pronto
para ajustar. Se o procedimento digitado tiver uma técnica com o mesmo nome, ela já é sugerida.
A técnica da cirurgia sai no relatório em PDF.

Tabela public.surgical_technique_templates. Endpoints cirurgia_tecnica* (módulo/área do bloco cirúrgico).
"""

import logging

from flask import flash, redirect, render_template, request, url_for

from . import db

log = logging.getLogger(__name__)
_pronto = {"ok": False}


def _init():
    if _pronto["ok"]:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""create table if not exists public.surgical_technique_templates (
                id uuid primary key default gen_random_uuid(), name text not null, body text not null,
                uses int not null default 0, created_by text,
                created_at timestamptz not null default now(), updated_at timestamptz not null default now())""")
            cur.execute("create unique index if not exists surgical_technique_templates_nome "
                        "on public.surgical_technique_templates (lower(name))")
            cur.execute("alter table public.surgical_technique_templates enable row level security")
        conn.commit()
    _pronto["ok"] = True


def listar():
    try:
        _init()
        rows = db._pg_fetchall("select * from public.surgical_technique_templates order by uses desc, lower(name)")
    except Exception:
        log.exception("técnicas: biblioteca indisponível")
        return []
    return [{"id": str(r["id"]), "nome": r["name"], "texto": r["body"], "usos": r["uses"],
             "atualizado": r["updated_at"].strftime("%d/%m/%Y")} for r in rows]


def salvar(nome, texto, usuario="", tecnica_id=None):
    """Cria ou atualiza (mesmo nome = atualiza o texto)."""
    _init()
    nome = (nome or "").strip()[:160]
    texto = (texto or "").strip()[:6000]
    if not nome or not texto:
        raise ValueError("Para salvar a técnica, dê um nome e escreva o texto.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if tecnica_id:
                cur.execute("""update public.surgical_technique_templates set name=%s, body=%s, updated_at=now()
                                where id=%s::uuid""", (nome, texto, tecnica_id))
            else:
                cur.execute("""insert into public.surgical_technique_templates (name, body, created_by) values (%s,%s,%s)
                               on conflict (lower(name)) do update set body = excluded.body, updated_at = now()""",
                            (nome, texto, usuario or None))
        conn.commit()


def contar_uso(nome):
    try:
        _init()
        with db._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("update public.surgical_technique_templates set uses = uses + 1 where lower(name) = lower(%s)",
                            ((nome or "").strip(),))
            conn.commit()
    except Exception:
        log.exception("técnicas: falha ao contar uso")


def depois_de_salvar(dados, usuario=""):
    """Chamado ao agendar / salvar a descrição: guarda como modelo se pediram, e conta o uso do modelo escolhido."""
    if dados.get("tecnica_modelo_usado"):
        contar_uso(dados.get("tecnica_modelo_usado"))
    if dados.get("salvar_tecnica") == "1":
        nome = (dados.get("tecnica_nome") or dados.get("procedimento") or "").strip()
        salvar(nome, dados.get("tecnica"), usuario)
        return nome
    return None


def register_tecnicas_routes(app):

    @app.route("/cirurgia/tecnicas", methods=["GET", "POST"])
    def cirurgia_tecnicas():
        if request.method == "POST":
            try:
                if request.form.get("apagar"):
                    _init()
                    with db._pg_conn() as conn:
                        with conn.cursor() as cur:
                            cur.execute("delete from public.surgical_technique_templates where id=%s::uuid",
                                        (request.form.get("apagar"),))
                        conn.commit()
                    flash("Técnica apagada da biblioteca.", "success")
                else:
                    salvar(request.form.get("nome"), request.form.get("texto"), "", request.form.get("id") or None)
                    flash("Técnica salva na biblioteca.", "success")
            except ValueError as e:
                flash(str(e), "warning")
            return redirect(url_for("cirurgia_tecnicas"))
        lista = listar()
        return render_template("cirurgia_tecnicas.html", lista=lista,
                               editar=next((t for t in lista if t["id"] == request.args.get("editar")), None))
