"""
webapp/hotel_routes.py — Telas do módulo Hotelzinho (equipe) e diário no portal.
Só é registrado quando config.MODULO_HOTEL está ligado.
"""

import logging
from datetime import date, timedelta
from io import BytesIO

from flask import abort, flash, redirect, render_template, request, send_file, session, url_for

from . import db, hotel_db

log = logging.getLogger(__name__)


def register_hotel_routes(app):

    @app.context_processor
    def modulo_hotel():
        from . import planos
        return {"MODULO_HOTEL": planos.liberado("hotel")}

    @app.route("/hotel")
    def hotel():
        try:
            p = hotel_db.painel()
        except Exception:
            log.exception("hotel: painel indisponível")
            flash("Não foi possível carregar o hotel.", "danger")
            return redirect(url_for("dashboard"))
        from .portal_db import versoes_fotos
        ids = [e["id_animal"] for e in p["hospedados"] + p["chegadas"] + p["proximas"] + p["pendentes"]]
        return render_template("hotel.html", p=p, fotos=versoes_fotos(ids), hoje=date.today(),
                               tarefas=hotel_db.tarefas_do_dia(), brl=hotel_db.brl)

    # ─── Configuração: o que o tutor vê/faz pelo portal ──────────────────────
    @app.route("/hotel/config", methods=["GET", "POST"])
    def hotel_config():
        if request.method == "POST":
            try:
                hotel_db.salvar_config_portal(request.form)
                flash("Configuração do hotel no portal salva.", "success")
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                log.exception("hotel: falha ao salvar configuração do portal")
                flash("Não foi possível salvar agora.", "danger")
            return redirect(url_for("hotel_config"))
        return render_template("hotel_config.html", cfg=hotel_db.get_config_portal(),
                               max_diarias=hotel_db.MAX_DIARIAS_PORTAL,
                               link_portal=url_for("portal_hotel", _external=True)
                               if "portal_hotel" in app.view_functions else "")

    @app.route("/hotel/tickets")
    def hotel_tickets():
        from .routes import _periodo_request
        inicio, fim, filtro = _periodo_request()
        lista, tot = hotel_db.tickets_hotel(inicio, fim)
        return render_template("hotel_tickets.html", lista=lista, tot=tot, filtro=filtro, brl=hotel_db.brl)

    # ─── Acomodações ──────────────────────────────────────────────────────────
    @app.route("/hotel/acomodacoes", methods=["GET", "POST"])
    def hotel_acomodacoes():
        if request.method == "POST":
            try:
                hotel_db.salvar_acomodacao(request.form, request.form.get("room_id") or None)
                flash("Acomodação salva.", "success")
            except ValueError as e:
                flash(str(e), "warning")
            return redirect(url_for("hotel_acomodacoes"))
        return render_template("hotel_acomodacoes.html", quartos=hotel_db.listar_acomodacoes(),
                               tipos=hotel_db.TIPOS_ACOMODACAO, portes=hotel_db.PORTES, brl=hotel_db.brl)

    @app.route("/hotel/acomodacoes/<room_id>/alternar", methods=["POST"])
    def hotel_acomodacao_alternar(room_id):
        hotel_db.alternar_acomodacao(room_id)
        return redirect(url_for("hotel_acomodacoes"))

    # ─── Reserva (nova / editar) ──────────────────────────────────────────────
    def _form_reserva(id_cliente, id_animal, estadia=None):
        cliente = db.get_cliente(id_cliente)
        animal = next((a for a in db.get_animais_cliente(id_cliente) if a.get("id_animal") == id_animal), None)
        if not cliente or not animal:
            flash("Pet não encontrado.", "warning")
            return redirect(url_for("hotel"))
        hoje = date.today()
        if request.method == "POST":
            form = request.form.to_dict()
            try:
                eid = hotel_db.criar_reserva(id_cliente, id_animal, form, estadia["id"] if estadia else None)
                flash("Reserva salva." if not estadia else "Hospedagem atualizada.", "success")
                return redirect(url_for("hotel_estadia", estadia_id=eid))
            except ValueError as e:
                flash(str(e), "warning")
        elif estadia:
            form = {"entrada": estadia["entrada_iso"], "entrada_hora": estadia["entrada_hora"],
                    "saida": estadia["saida_iso"], "saida_hora": estadia["saida_hora"],
                    "acomodacao": estadia["room_id"], "diaria": hotel_db.brl(estadia["diaria"]),
                    "extras": hotel_db.brl(estadia["extras"]) if estadia["extras"] else "",
                    "extras_desc": estadia.get("extras_desc") or "",
                    "alimentacao": estadia.get("feeding") or "", "medicacao": estadia.get("medication") or "",
                    "pertences": estadia.get("belongings") or "", "comportamento": estadia.get("behavior") or "",
                    "obs": estadia.get("notes") or ""}
        else:
            form = {"entrada": request.args.get("entrada") or hoje.isoformat(), "entrada_hora": "08:00",
                    "saida": (hoje + timedelta(days=1)).isoformat(), "saida_hora": "18:00"}
            ultima = next(iter(hotel_db.historico_pet(db._resolve_animal_pg(id_animal)["id"], 1)), None)
            if ultima:  # reaproveita o checklist da última estadia
                form.update({"alimentacao": ultima.get("feeding") or "", "medicacao": ultima.get("medication") or "",
                             "comportamento": ultima.get("behavior") or ""})
        try:
            ini = date.fromisoformat(form.get("entrada") or hoje.isoformat())
            fim = date.fromisoformat(form.get("saida") or (hoje + timedelta(days=1)).isoformat())
        except ValueError:
            ini, fim = hoje, hoje + timedelta(days=1)
        livres = hotel_db.acomodacoes_livres(ini, max(fim, ini + timedelta(days=1)), estadia["id"] if estadia else None)
        return render_template("hotel_reserva.html", cliente=cliente, animal=animal, form=form, estadia=estadia,
                               livres=livres, todas=hotel_db.listar_acomodacoes(so_ativas=True),
                               horarios=hotel_db.HORARIOS,
                               vacinas_atrasadas=hotel_db.vacinas_pendentes(db._resolve_animal_pg(id_animal)["id"]),
                               id_cliente=id_cliente, id_animal=id_animal, brl=hotel_db.brl)

    @app.route("/clientes/<id_cliente>/animais/<id_animal>/hotel", methods=["GET", "POST"])
    def hotel_nova_reserva(id_cliente, id_animal):
        return _form_reserva(id_cliente, id_animal)

    @app.route("/hotel/<estadia_id>/editar", methods=["GET", "POST"])
    def hotel_editar(estadia_id):
        e = hotel_db.get_estadia(estadia_id)
        if not e or e["status"] not in ("reservado", "hospedado"):
            flash("Essa hospedagem não pode mais ser editada.", "warning")
            return redirect(url_for("hotel"))
        return _form_reserva(e["id_cliente"], e["id_animal"], e)

    # ─── Hospedagem ───────────────────────────────────────────────────────────
    @app.route("/hotel/<estadia_id>")
    def hotel_estadia(estadia_id):
        e = hotel_db.get_estadia(estadia_id)
        if not e:
            flash("Hospedagem não encontrada.", "warning")
            return redirect(url_for("hotel"))
        from .portal_db import versoes_fotos
        return render_template("hotel_estadia.html", e=e, diario=hotel_db.diario(estadia_id),
                               cuidados=hotel_db.listar_cuidados(estadia_id),
                               tarefas=hotel_db.tarefas_do_dia(estadia_id=estadia_id),
                               tipos_cuidado=hotel_db.TIPOS_CUIDADO, horarios=hotel_db.HORARIOS,
                               tipos=hotel_db.TIPOS_DIARIO, brl=hotel_db.brl,
                               foto_v=versoes_fotos([e["id_animal"]]).get(e["id_animal"]),
                               vacinas_atrasadas=hotel_db.vacinas_pendentes(e["id_animal"]),
                               livres_pedido=_livres_pedido(e))

    def _livres_pedido(e):
        """Acomodações livres no período de um pedido do portal (para aprovar)."""
        if e["status"] != "solicitado":
            return []
        ini, fim = date.fromisoformat(e["entrada_iso"]), date.fromisoformat(e["saida_iso"])
        return hotel_db.acomodacoes_livres(ini, max(fim, ini + timedelta(days=1)))

    @app.route("/hotel/<estadia_id>/<acao>", methods=["POST"])
    def hotel_acao(estadia_id, acao):
        try:
            if acao == "checkin":
                hotel_db.check_in(estadia_id)
                flash("Check-in feito. Bem-vindo ao hotel!", "success")
            elif acao == "checkout":
                u = session.get("usuario") or {}
                tid = hotel_db.check_out(estadia_id, u.get("nome") or "")
                flash("Check-out feito e ticket gerado. Confira o valor e marque o pagamento.", "success")
                return redirect(url_for("editar_ticket", ticket_id=tid))
            elif acao == "cancelar":
                hotel_db.cancelar(estadia_id)
                flash("Reserva cancelada.", "success")
            elif acao == "aprovar":
                u = session.get("usuario") or {}
                hotel_db.aprovar_pedido(estadia_id, request.form.get("acomodacao") or None,
                                        request.form.get("diaria") or "", u.get("nome") or u.get("username") or "")
                flash("Pedido aprovado: a reserva está confirmada e o tutor já vê no portal.", "success")
                return _voltar(url_for("hotel_estadia", estadia_id=estadia_id))
            elif acao == "recusar":
                u = session.get("usuario") or {}
                hotel_db.recusar_pedido(estadia_id, request.form.get("motivo") or "",
                                        u.get("nome") or u.get("username") or "")
                flash("Pedido recusado. O tutor vê o aviso no portal.", "success")
                return _voltar(url_for("hotel_estadia", estadia_id=estadia_id))
            elif acao == "cuidados":
                hotel_db.salvar_cuidado(estadia_id, request.form, request.form.getlist("horarios"))
                flash("Cuidado programado. Ele aparece na lista do dia para toda a equipe.", "success")
                return redirect(url_for("hotel_estadia", estadia_id=estadia_id) + "#cuidados")
            elif acao == "diario":
                u = session.get("usuario") or {}
                hotel_db.adicionar_diario(estadia_id, request.form, request.files.get("foto"),
                                          u.get("nome") or u.get("username") or "")
                flash("Registro adicionado ao diário.", "success")
            else:
                abort(404)
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("hotel: falha na ação %s", acao)
            flash("Não foi possível concluir agora.", "danger")
        return _voltar(url_for("hotel_estadia", estadia_id=estadia_id))

    def _voltar(padrao):
        destino = request.form.get("voltar") or ""
        return redirect(destino if destino.startswith("/") and not destino.startswith("//") else padrao)

    @app.route("/hotel/tarefa/<item_id>/<acao>", methods=["POST"])
    def hotel_tarefa(item_id, acao):
        horario = request.form.get("horario") or ""
        try:
            if acao == "feito":
                u = session.get("usuario") or {}
                hotel_db.marcar_tarefa(item_id, horario, u.get("nome") or u.get("username") or "",
                                       avisar_tutor=request.form.get("avisar") == "1")
            elif acao == "desfazer":
                hotel_db.desmarcar_tarefa(item_id, horario)
            else:
                abort(404)
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("hotel: falha ao marcar tarefa")
            flash("Não foi possível marcar agora.", "danger")
        return _voltar(url_for("hotel"))

    @app.route("/hotel/cuidado/<item_id>/remover", methods=["POST"])
    def hotel_cuidado_remover(item_id):
        estadia_id = hotel_db.remover_cuidado(item_id)
        flash("Cuidado removido da programação.", "success")
        return redirect(url_for("hotel_estadia", estadia_id=estadia_id) + "#cuidados" if estadia_id else url_for("hotel"))

    @app.route("/hotel/diario/<log_id>/apagar", methods=["POST"])
    def hotel_diario_apagar(log_id):
        estadia_id = hotel_db.apagar_diario(log_id)
        return redirect(url_for("hotel_estadia", estadia_id=estadia_id) if estadia_id else url_for("hotel"))

    @app.route("/portal/hotel/foto/<log_id>")
    def portal_hotel_foto(log_id):
        """Foto do diário: equipe sempre; tutor só se o pet for dele e o registro estiver visível."""
        f = hotel_db.foto_diario(log_id)
        if not f:
            abort(404)
        if not session.get("usuario"):
            from .portal_db import animal_do_tutor
            from .portal_routes import _clientes_logados
            if not f["visible_to_tutor"] or not animal_do_tutor(str(f["animal_id"]), _clientes_logados()):
                abort(404)
        resp = send_file(BytesIO(bytes(f["photo"])), mimetype=f["photo_mime"], max_age=86400)
        resp.headers["Cache-Control"] = resp.headers["Cache-Control"].replace("public", "private")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp
