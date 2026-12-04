"""
webapp/pacotes_routes.py — Telas dos pacotes de banho e tosa (Acesso Pet).

Endpoints começam com "petshop_" (travados pelo plano em petshop_routes.travar_petshop
e pela área "petshop" em webapp/permissoes.py). Regras em webapp/pacotes_db.py.
"""

import logging
import uuid
from datetime import date

from flask import flash, g, redirect, render_template, request, session, url_for

from . import db, planos
from . import pacotes_db as kdb
from . import petshop_db as pdb

log = logging.getLogger(__name__)


def _usuario():
    u = session.get("usuario") or {}
    return u.get("nome") or u.get("username") or ""


def _voltar(padrao):
    destino = request.form.get("voltar") or ""
    return redirect(destino if destino.startswith("/") and not destino.startswith("//") else padrao)


def register_pacotes_routes(app):

    # ─── Ajudantes para os templates (ficha do cliente, banho e tosa) ─────────
    def _cache():
        if not hasattr(g, "_pacotes_cache"):
            g._pacotes_cache = {}
        return g._pacotes_cache

    def pacotes_cliente(id_cliente):
        """{id do pet: [pacotes]} para a ficha do cliente (vazio sem o Acesso Pet)."""
        if not planos.liberado("petshop"):
            return {}
        try:
            return kdb.pacotes_do_cliente(id_cliente)
        except Exception:
            log.exception("pacotes: falha na ficha do cliente")
            return {}

    def pacotes_utilizaveis(id_animal):
        if not id_animal or not planos.liberado("petshop"):
            return []
        try:
            return kdb.pacotes_do_animal(id_animal, so_utilizaveis=True)
        except Exception:
            log.exception("pacotes: falha ao listar pacotes do pet")
            return []

    def pacote_disponivel(s):
        c = _cache()
        chave = ("disp", s.get("id"))
        if chave not in c:
            c[chave] = kdb.disponivel_para_servico(s)
        return c[chave]

    def pacote_resumo(pacote_id):
        c = _cache()
        chave = ("res", pacote_id)
        if chave not in c:
            try:
                c[chave] = kdb.get_pacote(pacote_id)
            except Exception:
                c[chave] = None
        return c[chave]

    app.jinja_env.globals.update(pacotes_cliente=pacotes_cliente, pacotes_utilizaveis=pacotes_utilizaveis,
                                 pacote_disponivel=pacote_disponivel, pacote_resumo=pacote_resumo)

    # ─── Painel de pacotes ────────────────────────────────────────────────────
    @app.route("/acesso-pet/pacotes")
    def petshop_pacotes():
        filtro = request.args.get("filtro") or "ativos"
        if filtro not in dict(kdb.FILTROS):
            filtro = "ativos"
        q = (request.args.get("q") or "").strip()[:80]
        try:
            d = kdb.listar(filtro, q)
            modelos = kdb.listar_modelos(so_ativos=True)
        except Exception:
            log.exception("pacotes: falha ao listar")
            flash("Não foi possível carregar os pacotes agora.", "danger")
            return redirect(url_for("petshop_painel"))
        return render_template("petshop_pacotes.html", d=d, filtro=filtro, q=q, filtros=kdb.FILTROS,
                               modelos=modelos, dias_vencendo=kdb.DIAS_VENCENDO)

    # ─── Modelos ──────────────────────────────────────────────────────────────
    @app.route("/acesso-pet/pacotes/modelos", methods=["GET", "POST"])
    def petshop_pacote_modelos():
        editar = request.values.get("editar") or ""
        modelo = kdb.get_modelo(editar) if editar else None
        form = ({"nome": modelo["nome"], "servicos": modelo["servicos"], "sessoes": modelo["sessoes"],
                 "validade": modelo["validade"], "preco": modelo["preco_txt"], "porte": modelo["porte"],
                 "ativo": modelo["ativo"], "obs": modelo["obs"]} if modelo
                else {"servicos": ["Banho"], "sessoes": 4, "validade": 30, "ativo": True})
        if request.method == "POST":
            form = request.form.to_dict()
            form["servicos"] = request.form.getlist("servicos")
            form["ativo"] = request.form.get("ativo") == "1"
            try:
                kdb.salvar_modelo(request.form, modelo["id"] if modelo else None, _usuario())
                flash("Pacote salvo." if modelo else f"Pacote “{form.get('nome', '').strip()}” criado.", "success")
                return redirect(url_for("petshop_pacote_modelos"))
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                log.exception("pacotes: falha ao salvar modelo")
                flash("Não foi possível salvar o pacote.", "danger")
        try:
            modelos = kdb.listar_modelos()
        except Exception:
            log.exception("pacotes: falha ao listar modelos")
            flash("Não foi possível carregar os pacotes agora.", "danger")
            return redirect(url_for("petshop_painel"))
        return render_template("petshop_pacote_modelos.html", modelos=modelos, modelo=modelo, form=form,
                               servicos=kdb.SERVICOS, portes=kdb.PORTES, validades=kdb.VALIDADES)

    @app.route("/acesso-pet/pacotes/modelos/<modelo_id>/alternar", methods=["POST"])
    def petshop_pacote_modelo_alternar(modelo_id):
        try:
            kdb.alternar_modelo(modelo_id)
        except Exception:
            log.exception("pacotes: falha ao ativar/desativar modelo")
            flash("Não foi possível mudar o pacote.", "danger")
        return redirect(url_for("petshop_pacote_modelos"))

    # ─── Vender ───────────────────────────────────────────────────────────────
    @app.route("/acesso-pet/pacotes/vender", methods=["GET", "POST"])
    def petshop_pacote_vender():
        id_cliente = request.values.get("id_cliente") or ""
        id_animal = request.values.get("id_animal") or ""
        cliente = db.get_cliente(id_cliente) if id_cliente else None
        animal = None
        if cliente and id_animal:
            animal = next((a for a in db.get_animais_cliente(id_cliente) if a.get("id_animal") == id_animal), None)
        form = {"modelo_id": request.args.get("modelo") or "", "inicio": date.today().isoformat(),
                "pago": "1", "forma": "Pix", "token": str(uuid.uuid4())}
        if request.method == "POST":
            form = request.form.to_dict()
            try:
                pacote_id = kdb.vender(request.form, _usuario())
                p = kdb.get_pacote(pacote_id)
                flash(f"Pacote vendido para {p['pet'].title()}: {p['sessoes']} sessões até {p['validade']}. "
                      + ("Pagamento registrado." if p["pago"] else "A cobrança ficou pendente no Financeiro."),
                      "success")
                return redirect(url_for("petshop_pacote", pacote_id=pacote_id, novo=1))
            except ValueError as e:
                flash(str(e), "warning")
                form["token"] = form.get("token") or str(uuid.uuid4())
            except Exception:
                log.exception("pacotes: falha ao vender")
                flash("Não foi possível registrar a venda do pacote.", "danger")
        q = (request.args.get("q") or "").strip()[:80]
        try:
            modelos = kdb.listar_modelos(so_ativos=True)
            achados = kdb.buscar_pets(q) if q and not animal else []
            atuais = kdb.pacotes_do_animal(id_animal) if animal else []
        except Exception:
            log.exception("pacotes: falha ao abrir a venda")
            flash("Não foi possível abrir a venda de pacote agora.", "danger")
            return redirect(url_for("petshop_pacotes"))
        atuais = [p for p in atuais if p["situacao"] not in ("cancelado", "esgotado")]
        return render_template("petshop_pacote_vender.html", cliente=cliente, animal=animal,
                               id_cliente=id_cliente, id_animal=id_animal, modelos=modelos, form=form,
                               q=q, achados=achados, atuais=atuais, formas=pdb.FORMAS_PAGAMENTO)

    # ─── Um pacote ────────────────────────────────────────────────────────────
    @app.route("/acesso-pet/pacotes/<pacote_id>")
    def petshop_pacote(pacote_id):
        p = kdb.get_pacote(pacote_id)
        if not p:
            flash("Pacote não encontrado.", "warning")
            return redirect(url_for("petshop_pacotes"))
        return render_template("petshop_pacote.html", p=p, usos=kdb.usos(pacote_id),
                               novo=request.args.get("novo") == "1")

    @app.route("/acesso-pet/pacotes/<pacote_id>/cancelar", methods=["POST"])
    def petshop_pacote_cancelar(pacote_id):
        try:
            r = kdb.cancelar(pacote_id, _usuario())
            if r == "pago":
                flash("Pacote cancelado. Ele já estava pago: faça a devolução do valor no Financeiro (ticket do pacote).",
                      "warning")
            else:
                flash("Pacote cancelado" + (" e a cobrança pendente também." if r == "pendente_cancelada" else "."),
                      "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("pacotes: falha ao cancelar")
            flash("Não foi possível cancelar o pacote.", "danger")
        return redirect(url_for("petshop_pacote", pacote_id=pacote_id))

    # ─── Usar / devolver sessão num serviço do banho e tosa ───────────────────
    @app.route("/acesso-pet/banho-e-tosa/<servico_id>/usar-pacote", methods=["POST"])
    def petshop_servico_usar_pacote(servico_id):
        try:
            pac = kdb.usar_pacote(servico_id, request.form.get("pacote_id") or None, _usuario())
            flash(f"Sessão descontada do pacote “{pac['name']}”. Restam {pac['restantes']} de {pac['sessions']}.",
                  "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("pacotes: falha ao usar pacote")
            flash("Não foi possível usar o pacote.", "danger")
        return _voltar(url_for("petshop_servicos"))

    @app.route("/acesso-pet/banho-e-tosa/<servico_id>/devolver-pacote", methods=["POST"])
    def petshop_servico_devolver_pacote(servico_id):
        try:
            if kdb.devolver_sessao(servico_id, "Desfeito pela equipe", _usuario()):
                flash("Sessão devolvida ao pacote. Este serviço volta a ser cobrado à parte.", "success")
            else:
                flash("Este serviço não estava usando pacote.", "info")
        except Exception:
            log.exception("pacotes: falha ao devolver sessão")
            flash("Não foi possível devolver a sessão.", "danger")
        return _voltar(url_for("petshop_servicos"))
