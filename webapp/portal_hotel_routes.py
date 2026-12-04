"""
webapp/portal_hotel_routes.py — Hotelzinho no Portal do Tutor.

O tutor escolhe o pet e o período, vê se há vaga e pede a reserva. O pedido
entra no hotel como 'solicitado' (a equipe aprova e escolhe a acomodação) ou
já 'reservado' se o gestor ligou a aprovação automática (tela /hotel/config).

Só é registrado quando planos.liberado("hotel") está ligado (ver webapp/__init__.py).
Endpoints começam com "portal_" (ficam fora do login da equipe).
"""

import logging
from datetime import date, timedelta

from flask import flash, jsonify, redirect, render_template, request, url_for

import config

from . import planos
from . import atividades, hotel_db, portal_db
from .portal_routes import tutor_obrigatorio

log = logging.getLogger(__name__)

CAMPOS = ("id_animal", "entrada", "saida", "diarias", "entrada_hora", "saida_hora",
          "alimentacao", "medicacao", "comportamento", "pertences", "obs")


def _cfg():
    try:
        return hotel_db.get_config_portal()
    except Exception:
        log.exception("portal hotel: configuração indisponível")
        return None


def register_portal_hotel_routes(app):

    @app.context_processor
    def _ctx_hotel_portal():
        # Função (e não valor) para só consultar o banco nas telas que usam.
        return {"hotel_portal_ativo": hotel_db.portal_ativo}

    @app.route("/portal/hotel", methods=["GET", "POST"])
    @tutor_obrigatorio
    def portal_hotel(clientes):
        if not planos.liberado("hotel"):
            return redirect(url_for("portal_inicio"))
        cfg = _cfg()
        animais = portal_db.animais_do_tutor(clientes)
        ativo = bool(cfg and cfg["ativo"])
        hoje = date.today()
        erro = ""

        minimo = hoje + timedelta(days=cfg["antecedencia_min"]) if cfg else hoje
        maximo = hoje + timedelta(days=cfg["antecedencia_max"]) if cfg else hoje
        form = {k: "" for k in CAMPOS}
        form.update({"id_animal": request.args.get("pet") or (animais[0]["id_animal"] if animais else ""),
                     "entrada": minimo.isoformat(), "diarias": "1",
                     "saida": (minimo + timedelta(days=1)).isoformat(),
                     "entrada_hora": "08:00", "saida_hora": "18:00"})

        if request.method == "POST" and ativo:
            form = {k: (request.form.get(k) or "").strip() for k in CAMPOS}
            row = portal_db.animal_do_tutor(form["id_animal"], clientes)
            if not row:
                erro = "Escolha o pet."
            else:
                try:
                    eid, status = hotel_db.criar_pedido_portal(row, form, cfg)
                except ValueError as e:
                    erro = str(e)
                except Exception:
                    log.exception("portal hotel: falha ao registrar pedido")
                    erro = "Não conseguimos registrar agora. Tente novamente em instantes."
                else:
                    _registrar_atividade(clientes, row, eid, status)
                    if status == "reservado":
                        flash("Reserva confirmada! A clínica já está esperando por "
                              f"{(row.get('name') or 'seu pet').title()}.", "ok")
                    else:
                        flash("Pedido enviado! A clínica confere a vaga e confirma por aqui.", "ok")
                    return redirect(url_for("portal_hotel") + "#pedidos")

        # Vacinas atrasadas de cada pet (só importa se o gestor exigir vacinas em dia).
        vacinas = {}
        if ativo and cfg["exigir_vacinas"]:
            for a in animais:
                try:
                    atrasadas = hotel_db.vacinas_pendentes(a["id_animal"])
                except Exception:
                    log.exception("portal hotel: falha ao ver vacinas")
                    atrasadas = []
                if atrasadas:
                    vacinas[a["id_animal"]] = [f"{v['vacina']} (venceu {v['data']})" for v in atrasadas]

        disp = None
        if ativo:
            try:
                ini, fim = hotel_db.datas_pedido_portal(form, cfg)
                disp = hotel_db.disponibilidade_portal(ini, fim, cfg)
            except ValueError as e:
                disp = {"ok": False, "texto": str(e)}
            except Exception:
                log.exception("portal hotel: falha ao consultar vagas")

        try:
            pedidos = hotel_db.pedidos_do_tutor([a["id_animal"] for a in animais])
        except Exception:
            log.exception("portal hotel: falha ao listar pedidos")
            pedidos = []
        return render_template("portal_hotel.html", animais=animais, cfg=cfg, ativo=ativo, form=form,
                               erro=erro, disp=disp, vacinas=vacinas, pedidos=pedidos,
                               minimo=minimo.isoformat(), maximo=maximo.isoformat(),
                               max_diarias=hotel_db.MAX_DIARIAS_PORTAL)

    @app.route("/portal/hotel/vagas")
    @tutor_obrigatorio
    def portal_hotel_vagas(clientes):
        """Consulta rápida (JSON) enquanto o tutor muda as datas."""
        cfg = _cfg() if planos.liberado("hotel") else None
        if not cfg or not cfg["ativo"]:
            return jsonify({"ok": False, "texto": "As reservas pelo portal estão desligadas no momento."})
        try:
            ini, fim = hotel_db.datas_pedido_portal(request.args, cfg)
            return jsonify(hotel_db.disponibilidade_portal(ini, fim, cfg))
        except ValueError as e:
            return jsonify({"ok": False, "texto": str(e)})
        except Exception:
            log.exception("portal hotel: falha ao consultar vagas")
            return jsonify({"ok": False, "texto": "Não conseguimos consultar as vagas agora."})


def _registrar_atividade(clientes, row, estadia_id, status):
    """Avisa a equipe no feed de atividades (nunca quebra o pedido do tutor)."""
    try:
        e = hotel_db.get_estadia(estadia_id) or {}
        cliente = next((c for c in clientes if str(c["id"]) == str(row["client_id"])), clientes[0])
        nome = (cliente.get("name") or "Tutor").split()[0].title()
        pet = (row.get("name") or "o pet").title()
        if status == "reservado":
            titulo = f"{nome} reservou o hotel para {pet} (aprovação automática)"
        else:
            titulo = f"{nome} pediu hotel para {pet} · aguardando aprovação"
        partes = [f"{e.get('entrada', '')}{' ' + e['entrada_hora'] if e.get('entrada_hora') else ''}"
                  f" a {e.get('saida', '')}{' ' + e['saida_hora'] if e.get('saida_hora') else ''}",
                  f"{e.get('diarias', 1)} diária(s)"]
        for rotulo, chave in (("Alimentação", "feeding"), ("Medicação", "medication"),
                              ("Comportamento", "behavior"), ("Obs.", "notes")):
            if e.get(chave):
                partes.append(f"{rotulo}: {e[chave]}")
        atividades.registrar("hotel_pedido", titulo, detalhe=" · ".join(partes),
                             id_cliente=str(row["client_id"]), id_animal=str(row["id"]),
                             link=("hotel_estadia", {"estadia_id": estadia_id}))
        from . import whatsapp
        whatsapp.avisar_clinica("🏨 *Hotel pelo portal*\n" + titulo + "\n" + "\n".join(partes),
                                assunto=f"Hotel pelo portal: {pet} ({e.get('entrada', '')})")
    except Exception:
        log.exception("portal hotel: falha ao registrar atividade")
