"""
webapp/internacao_routes.py — Telas do Internamento (menu Atendimento).
"""

import logging
from io import BytesIO

from flask import abort, flash, redirect, send_file, render_template, request, session, url_for

from . import db, internacao_db as idb, petshop_db as pdb

log = logging.getLogger(__name__)


def _usuario():
    u = session.get("usuario") or {}
    return u.get("nome") or u.get("username") or ""


def register_internacao_routes(app):

    def _erro(msg_log):
        log.exception("internamento: %s", msg_log)
        flash("Não foi possível concluir agora. Tente de novo.", "danger")

    def _ver(internacao_id, ancora=""):
        return redirect(url_for("internamento_ver", internacao_id=internacao_id) + (f"#{ancora}" if ancora else ""))

    # ─── Painel dos boxes ─────────────────────────────────────────────────────
    @app.route("/internamento")
    def internamento():
        try:
            lista = idb.internados()
            saidas = idb.saidas_recentes()
        except Exception:
            _erro("falha ao carregar o painel")
            return redirect(url_for("dashboard"))
        return render_template("internamento.html", lista=lista, saidas=saidas,
                               soros_rodando=sum(1 for i in lista for s in i["soros"] if s["status"] == "rodando"))

    # ─── Internar ─────────────────────────────────────────────────────────────
    @app.route("/internamento/novo", methods=["GET", "POST"])
    def internamento_novo():
        id_cliente = request.values.get("id_cliente") or ""
        id_animal = request.values.get("id_animal") or ""
        cliente = db.get_cliente(id_cliente) if id_cliente else None
        animal = None
        if cliente and id_animal:
            animal = next((a for a in db.get_animais_cliente(id_cliente) if a.get("id_animal") == id_animal), None)
        form = {"vet": _usuario(), "entrada": idb.agora().strftime("%Y-%m-%dT%H:%M")}
        if request.method == "POST":
            form = request.form.to_dict()
            try:
                novo = idb.internar(request.form, id_cliente if cliente else "", id_animal if animal else "",
                                    _usuario())
                flash("Animal internado.", "success")
                return _ver(novo)
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                _erro("falha ao internar")
        try:
            vets = idb.vets_usados()
            ocupados = sorted({i["box"] for i in idb.internados() if i["box"]})
        except Exception:
            vets, ocupados = [], []
        return render_template("internamento_novo.html", cliente=cliente, animal=animal, id_cliente=id_cliente,
                               id_animal=id_animal, form=form, vets=vets, ocupados=ocupados)

    # ─── Ficha do animal internado ────────────────────────────────────────────
    @app.route("/internamento/<internacao_id>")
    def internamento_ver(internacao_id):
        i = idb.get_internacao(internacao_id)
        if not i:
            flash("Internação não encontrada.", "warning")
            return redirect(url_for("internamento"))
        try:
            estoque = [p for p in pdb.listar_produtos(setor="clinica") if p["qtd"] > 0]
        except Exception:
            estoque = []
        return render_template("internamento_ver.html", i=i, eventos=idb.eventos(internacao_id),
                               anexos=idb.listar_anexos(internacao_id),
                               tipos=idb.TIPOS_EVENTO, manuais=idb.TIPOS_MANUAIS, vias=idb.VIAS,
                               fluidos=idb.FLUIDOS, saidas=idb.SAIDAS, estoque=estoque,
                               vets=idb.vets_usados(), usuario=_usuario(),
                               agora=idb.agora().strftime("%Y-%m-%dT%H:%M"))

    @app.route("/internamento/<internacao_id>/relatorio")
    def internamento_relatorio(internacao_id):
        """Relatório completo para imprimir. ?ver=1 abre a versão HTML (com botão Imprimir)."""
        import config
        from .pdf_utils import pdf_context, render_pdf_response
        dados = idb.relatorio(internacao_id)
        if not dados:
            flash("Internação não encontrada.", "warning")
            return redirect(url_for("internamento"))
        ctx = pdf_context(clinica=config.CLINICA, tipos=idb.TIPOS_EVENTO, **dados)
        if request.args.get("ver") == "1":
            return render_template("internamento_relatorio.html", tela=True, **ctx)
        nome = "".join(c if c.isalnum() else "-" for c in dados["i"]["pet"].lower()).strip("-") or "animal"
        return render_pdf_response("internamento_relatorio.html", f"internamento-{nome}.pdf", tela=False, **ctx)

    @app.route("/internamento/<internacao_id>/editar", methods=["POST"])
    def internamento_editar(internacao_id):
        try:
            idb.atualizar_internacao(internacao_id, request.form)
            flash("Dados da internação atualizados.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao editar")
        return _ver(internacao_id)

    @app.route("/internamento/<internacao_id>/ocorrencia", methods=["POST"])
    def internamento_evento(internacao_id):
        try:
            idb.registrar_evento(internacao_id, request.form, _usuario(), request.files.getlist("anexos"))
            flash(f"{idb.TIPOS_EVENTO[request.form.get('tipo')][0]} registrada.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao registrar ocorrência")
        return _ver(internacao_id, "ocorrencias")

    # ─── Anexos ───────────────────────────────────────────────────────────────
    @app.route("/internamento/<internacao_id>/anexar", methods=["POST"])
    def internamento_anexar(internacao_id):
        try:
            n = idb.anexar(internacao_id, request.files.getlist("anexos"), request.form.get("legenda"),
                           request.form.get("vet"), _usuario())
            flash(f"{n} arquivo{'s anexados' if n > 1 else ' anexado'}.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao anexar")
        return _ver(internacao_id, "ocorrencias")

    @app.route("/internamento/anexo/<anexo_id>")
    def internamento_anexo(anexo_id):
        a = idb.get_anexo(anexo_id)
        if not a:
            abort(404)
        resp = send_file(BytesIO(bytes(a["data"])), mimetype=a["mime_type"],
                         as_attachment=request.args.get("baixar") == "1", download_name=a["file_name"])
        resp.headers["Cache-Control"] = "private, max-age=3600"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    @app.route("/internamento/ocorrencia/<evento_id>/apagar", methods=["POST"])
    def internamento_evento_apagar(evento_id):
        try:
            internacao_id = idb.apagar_evento(evento_id)
            flash("Ocorrência apagada.", "success")
            return _ver(internacao_id, "ocorrencias")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao apagar ocorrência")
        return redirect(request.referrer or url_for("internamento"))

    # ─── Soro ─────────────────────────────────────────────────────────────────
    @app.route("/internamento/<internacao_id>/soro", methods=["POST"])
    def internamento_soro(internacao_id):
        try:
            idb.iniciar_soro(internacao_id, request.form, _usuario())
            flash("Soro iniciado. O tempo já está contando.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao iniciar soro")
        return _ver(internacao_id)

    @app.route("/internamento/soro/<soro_id>/<acao>", methods=["POST"])
    def internamento_soro_acao(soro_id, acao):
        try:
            internacao_id = idb.soro_acao(soro_id, acao, request.form.get("vet") or "", _usuario())
            flash({"pausar": "Soro pausado.", "retomar": "Soro retomado.",
                   "finalizar": "Soro finalizado."}.get(acao, "Feito."), "success")
            destino = request.form.get("voltar") or ""
            if destino.startswith("/") and not destino.startswith("//"):
                return redirect(destino)
            return _ver(internacao_id)
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha no soro")
        return redirect(request.referrer or url_for("internamento"))

    # ─── Saída ────────────────────────────────────────────────────────────────
    @app.route("/internamento/<internacao_id>/saida", methods=["POST"])
    def internamento_saida(internacao_id):
        try:
            tipo = request.form.get("tipo")
            idb.dar_saida(internacao_id, tipo, request.form.get("obs"), request.form.get("vet"), _usuario())
            flash(f"{idb.SAIDAS[tipo][0]} registrada. O box foi liberado.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao dar saída")
        return _ver(internacao_id)

    @app.route("/internamento/<internacao_id>/reabrir", methods=["POST"])
    def internamento_reabrir(internacao_id):
        try:
            idb.reabrir(internacao_id, _usuario())
            flash("O animal voltou para o internamento.", "success")
        except Exception:
            _erro("falha ao reabrir")
        return _ver(internacao_id)

    @app.route("/internamento/<internacao_id>/apagar", methods=["POST"])
    def internamento_apagar(internacao_id):
        try:
            idb.apagar_internacao(internacao_id)
            flash("Internação apagada.", "success")
        except Exception:
            _erro("falha ao apagar")
        return redirect(url_for("internamento"))
