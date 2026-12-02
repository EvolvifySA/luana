"""
webapp/gestao_routes.py — Agendamentos (dashboard/agenda) e contas a pagar.
"""

import logging
from datetime import date

from flask import flash, redirect, render_template, request, url_for

from . import db, gestao_db

log = logging.getLogger(__name__)


def _voltar(padrao):
    destino = request.form.get("voltar") or ""
    return redirect(destino if destino.startswith("/") and not destino.startswith("//") else padrao)


def register_gestao_routes(app, periodo_request):

    # ─── Agendamentos ─────────────────────────────────────────────────────────
    @app.route("/agendamentos")
    def agendamentos():
        inicio, fim, filtro = periodo_request()
        try:
            dados = gestao_db.dashboard_agendamentos(inicio, fim)
        except Exception:
            log.exception("agendamentos: falha ao carregar")
            flash("Não foi possível carregar os agendamentos.", "danger")
            return redirect(url_for("dashboard"))
        return render_template("agendamentos.html", d=dados, filtro=filtro,
                               status_editaveis=gestao_db.STATUS_EDITAVEIS,
                               status_agenda=gestao_db.STATUS_AGENDA)

    @app.route("/clientes/<id_cliente>/animais/<id_animal>/agendar", methods=["GET", "POST"])
    def novo_agendamento(id_cliente, id_animal):
        cliente = db.get_cliente(id_cliente)
        animal = next((a for a in db.get_animais_cliente(id_cliente)
                       if a.get("id_animal") == id_animal), None)
        if not cliente:
            flash("Cliente não encontrado.", "warning")
            return redirect(url_for("agendamentos"))
        form = {"data": request.args.get("data") or date.today().isoformat(), "tipo": "Visita domiciliar"}
        if request.method == "POST":
            form = request.form.to_dict()
            try:
                gestao_db.criar_agendamento(id_cliente, id_animal, form)
                flash("Agendamento criado.", "success")
                return redirect(url_for("agendamentos"))
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                log.exception("agendamentos: falha ao criar")
                flash("Não foi possível salvar o agendamento.", "danger")
        return render_template("novo_agendamento.html", cliente=cliente, animal=animal or {},
                               id_cliente=id_cliente, id_animal=id_animal, form=form,
                               tipos=gestao_db.TIPOS_AGENDA)

    @app.route("/agendamentos/<ag_id>/status", methods=["POST"])
    def agendamento_status(ag_id):
        try:
            gestao_db.mudar_status_agendamento(ag_id, request.form.get("status"))
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("agendamentos: falha ao mudar status")
            flash("Não foi possível atualizar o agendamento.", "danger")
        return _voltar(url_for("agendamentos"))

    @app.route("/agendamentos/<ag_id>/apagar", methods=["POST"])
    def agendamento_apagar(ag_id):
        try:
            gestao_db.apagar_agendamento(ag_id)
            flash("Agendamento apagado.", "success")
        except Exception:
            log.exception("agendamentos: falha ao apagar")
            flash("Não foi possível apagar o agendamento.", "danger")
        return _voltar(url_for("agendamentos"))

    # ─── Contas a pagar ───────────────────────────────────────────────────────
    @app.route("/financeiro/contas", methods=["POST"])
    def conta_nova():
        try:
            n = gestao_db.criar_conta(request.form)
            flash("Conta adicionada." if n == 1 else f"{n} contas adicionadas (uma por mês).", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("contas: falha ao criar")
            flash("Não foi possível salvar a conta.", "danger")
        return _voltar(url_for("financeiro") + "#contas")

    @app.route("/financeiro/contas/<conta_id>/pagar", methods=["POST"])
    def conta_pagar(conta_id):
        try:
            gestao_db.pagar_conta(conta_id, request.form.get("forma"), request.form.get("data"))
        except Exception:
            log.exception("contas: falha ao pagar")
            flash("Não foi possível marcar como paga.", "danger")
        return _voltar(url_for("financeiro") + "#contas")

    @app.route("/financeiro/contas/<conta_id>/reabrir", methods=["POST"])
    def conta_reabrir(conta_id):
        try:
            gestao_db.reabrir_conta(conta_id)
        except Exception:
            log.exception("contas: falha ao reabrir")
            flash("Não foi possível reabrir a conta.", "danger")
        return _voltar(url_for("financeiro") + "#contas")

    @app.route("/financeiro/contas/<conta_id>/apagar", methods=["POST"])
    def conta_apagar(conta_id):
        try:
            gestao_db.apagar_conta(conta_id)
            flash("Conta apagada.", "success")
        except Exception:
            log.exception("contas: falha ao apagar")
            flash("Não foi possível apagar a conta.", "danger")
        return _voltar(url_for("financeiro") + "#contas")
