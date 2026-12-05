"""
webapp/anestesia_routes.py — Telas da Ficha anestésica.

Registro: em webapp/__init__.py, logo depois do bloco cirúrgico,
    from .anestesia_routes import register_anestesia_routes
    register_anestesia_routes(app)

Todos os endpoints começam com "anestesia" (planos.py: ("anestesia", "cirurgia") —
a ficha anestésica faz parte do módulo do bloco cirúrgico).
Segue a flag do bloco cirúrgico: MODULO_CIRURGIA=0 desliga também a ficha.
"""

import logging

from flask import abort, flash, redirect, render_template, request, session, url_for

from . import anestesia_db as adb, cirurgia_db as cdb, db
from .cirurgia_routes import modulo_ligado

log = logging.getLogger(__name__)


def _usuario():
    u = session.get("usuario") or {}
    if not u:
        from .anestesia_link import nome_convidado
        n = nome_convidado()
        return f"{n} (celular)" if n else ""
    return u.get("nome") or u.get("username") or ""


def register_anestesia_routes(app):
    if not modulo_ligado():
        return

    def _erro(msg_log):
        log.exception("ficha anestésica: %s", msg_log)
        flash("Não foi possível concluir agora. Tente de novo.", "danger")

    def _ver(caso_id, ancora=""):
        return redirect(url_for("anestesia_ver", caso_id=caso_id) + (f"#{ancora}" if ancora else ""))

    def _acao(caso_id, ancora, func, ok_msg):
        try:
            func()
            if ok_msg:
                flash(ok_msg, "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro(f"falha em {ancora or 'ação'}")
        return _ver(caso_id, ancora)

    # ─── Painel ───────────────────────────────────────────────────────────────
    @app.route("/anestesia")
    def anestesia_painel():
        try:
            p = adb.painel(request.args.get("q") or "")
        except Exception:
            _erro("falha ao carregar o painel")
            return redirect(url_for("dashboard"))
        return render_template("anestesia.html", p=p)

    # ─── Ficha avulsa (sedação / procedimento sem cirurgia) ───────────────────
    @app.route("/anestesia/nova", methods=["GET", "POST"])
    def anestesia_nova():
        id_cliente = request.values.get("id_cliente") or ""
        id_animal = request.values.get("id_animal") or ""
        cliente = db.get_cliente(id_cliente) if id_cliente else None
        animal = None
        if cliente and id_animal:
            animal = next((a for a in db.get_animais_cliente(id_cliente) if a.get("id_animal") == id_animal), None)
        if not (cliente and animal):
            q = (request.args.get("q") or "").strip()
            achados = db.buscar_clientes_com_animais(q=q, limite=20) if q else []
            return render_template("anestesia_nova.html", escolher=True, q=q, achados=achados)
        usuario = _usuario()
        agora = cdb.agora()
        form = {"dia": agora.date().isoformat(), "hora": f"{agora.hour:02d}:{agora.minute // 15 * 15:02d}",
                "anestesista_nome": usuario}
        try:
            peso = db.get_peso_atual(id_cliente, id_animal)
        except Exception:
            peso = ""
        form["peso"] = "".join(ch for ch in str(peso or "") if ch.isdigit() or ch in ",.")
        if request.method == "POST":
            form = request.form.to_dict()
            try:
                novo = adb.criar_avulsa(request.form, id_cliente, id_animal, usuario)
                flash("Ficha anestésica aberta.", "success")
                return _ver(novo)
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                _erro("falha ao abrir ficha avulsa")
        try:
            vets = cdb.vets_usados()
        except Exception:
            vets = []
        return render_template("anestesia_nova.html", escolher=False, cliente=cliente, animal=animal,
                               id_cliente=id_cliente, id_animal=id_animal, form=form, vets=vets,
                               procedimentos=adb.PROCEDIMENTOS_AVULSOS, asa=cdb.ASA)

    # ─── Ficha ────────────────────────────────────────────────────────────────
    @app.route("/anestesia/<caso_id>")
    def anestesia_ver(caso_id):
        try:
            f = adb.ficha(caso_id, criar=True, usuario=_usuario())
        except Exception:
            _erro("falha ao abrir a ficha")
            return redirect(url_for("anestesia_painel"))
        if not f:
            flash("Ficha não encontrada.", "warning")
            return redirect(url_for("anestesia_painel"))
        try:
            from . import petshop_db as pdb
            estoque = [p for p in pdb.listar_produtos(setor="clinica") if p["qtd"] > 0]
        except Exception:
            estoque = []
        try:
            vets = cdb.vets_usados()
        except Exception:
            vets = []
        f["r"] = f["r"] or {}
        # Link do anestesista (celular sem login): só a equipe logada vê e gera.
        link = link_url = qr = None
        if session.get("usuario"):
            try:
                from .anestesia_link import link_ativo, qr_svg
                link = link_ativo(caso_id)
                if link:
                    link_url = url_for("anestesia_link_entrar", token=link["token"], _external=True)
                    qr = qr_svg(link_url)
            except Exception:
                log.exception("ficha anestésica: falha ao ler o link do celular")
        try:
            from .doses import por_nome
            biblioteca_doses = por_nome()
        except Exception:
            biblioteca_doses = {}
        try:
            from .clinicas_atendidas import dados_ficha
            cobranca = dados_ficha(caso_id)
        except Exception:
            log.exception("ficha anestésica: falha ao ler a clínica atendida")
            cobranca = None
        return render_template(
            "anestesia_ver.html", link=link, link_url=link_url, qr=qr, biblioteca_doses=biblioteca_doses,
            cobranca=cobranca,
            estoque=estoque, vets=vets, usuario=_usuario(),
            status_avulsa=adb.STATUS_AVULSA, fluxo=cdb.FLUXO,
            asa=cdb.ASA, vias=cdb.VIAS, planos=cdb.PLANOS, manutencao=cdb.MANUTENCAO, tipos_itens=cdb.ITENS,
            tipos_trans=adb.TIPOS_TRANS, estados=adb.ESTADOS, dores=adb.DORES, sedacoes=adb.SEDACOES,
            qualidades=adb.QUALIDADES, inter_rapidas=adb.INTERCORRENCIAS_RAPIDAS, tecnicas=adb.TECNICAS_LOCAIS,
            unidades=adb.UNIDADES_DOSE, farmacos_lista=adb.FARMACOS, papeis=adb.PAPEIS_FICHA,
            procedimentos=adb.PROCEDIMENTOS_AVULSOS, **f)

    @app.route("/anestesia/<caso_id>/salvar/<secao>", methods=["POST"])
    def anestesia_salvar(caso_id, secao):
        if secao not in adb.SECOES:
            abort(404)
        ancora = {"cabecalho": "cabecalho", "manutencao": "trans"}.get(secao, secao)
        return _acao(caso_id, ancora, lambda: adb.salvar_secao(caso_id, secao, request.form, _usuario()), "Salvo.")

    @app.route("/anestesia/<caso_id>/assinar/<quem>", methods=["POST"])
    def anestesia_assinar(caso_id, quem):
        desfazer = request.form.get("desfazer") == "1"
        return _acao(caso_id, "assinaturas", lambda: adb.assinar(caso_id, quem, _usuario(), desfazer),
                     "Conferência desfeita." if desfazer else "Ficha conferida.")

    # ─── Fármacos ─────────────────────────────────────────────────────────────
    @app.route("/anestesia/<caso_id>/farmaco/<etapa>", methods=["POST"])
    def anestesia_farmaco(caso_id, etapa):
        if etapa not in adb.ETAPAS:
            abort(404)
        return _acao(caso_id, etapa, lambda: adb.adicionar_farmaco(caso_id, etapa, request.form, _usuario()),
                     "Fármaco lançado" + (" e baixado do estoque." if request.form.get("produto_id") else "."))

    @app.route("/anestesia/farmaco/<item_id>/apagar", methods=["POST"])
    def anestesia_farmaco_apagar(item_id):
        try:
            caso_id = adb.remover_farmaco(item_id, _usuario())
            flash("Lançamento apagado. Se tinha baixa de estoque, ela foi devolvida.", "success")
            return _ver(caso_id, request.form.get("ancora") or "")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao apagar fármaco")
        return redirect(request.referrer or url_for("anestesia_painel"))

    # ─── Monitoração ──────────────────────────────────────────────────────────
    @app.route("/anestesia/<caso_id>/sinais", methods=["POST"])
    def anestesia_sinais(caso_id):
        return _acao(caso_id, "monitoracao", lambda: adb.adicionar_sinais(caso_id, request.form, _usuario()),
                     "Parâmetros registrados.")

    @app.route("/anestesia/sinais/<sinal_id>/apagar", methods=["POST"])
    def anestesia_sinais_apagar(sinal_id):
        try:
            caso_id = cdb.remover_sinais(sinal_id)
            flash("Registro apagado.", "success")
            return _ver(caso_id, "monitoracao")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao apagar sinais")
        return redirect(request.referrer or url_for("anestesia_painel"))

    # ─── Fotos e anexos ───────────────────────────────────────────────────────
    @app.route("/anestesia/<caso_id>/anexar", methods=["POST"])
    def anestesia_anexar(caso_id):
        return _acao(caso_id, "fotos", lambda: adb.anexar(caso_id, request.files.getlist("anexos"),
                                                          request.form.get("legenda"), _usuario()), "Foto anexada.")

    @app.route("/anestesia/anexo/<anexo_id>/apagar", methods=["POST"])
    def anestesia_anexo_apagar(anexo_id):
        try:
            caso_id = adb.apagar_anexo(anexo_id, _usuario())
            flash("Anexo apagado.", "success")
            return _ver(caso_id, "fotos")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao apagar anexo")
        return redirect(request.referrer or url_for("anestesia_painel"))

    # ─── Etapas da ficha avulsa ───────────────────────────────────────────────
    @app.route("/anestesia/<caso_id>/etapa", methods=["POST"])
    def anestesia_etapa(caso_id):
        acao = request.form.get("acao") or ""
        msgs = {"iniciar": "Pré-anestésico iniciado.", "induzir": "Indução marcada agora.",
                "recuperar": "Paciente em recuperação.", "finalizar": "Ficha finalizada.", "reabrir": "Ficha reaberta.",
                "cancelar": "Ficha cancelada.", "reativar": "Ficha reativada."}
        return _acao(caso_id, "", lambda: adb.etapa_avulsa(caso_id, acao, _usuario(), request.form.get("motivo")),
                     msgs.get(acao, ""))

    @app.route("/anestesia/<caso_id>/apagar", methods=["POST"])
    def anestesia_apagar(caso_id):
        try:
            adb.apagar_avulsa(caso_id, _usuario())
            flash("Ficha anestésica apagada. O estoque usado foi devolvido.", "success")
        except ValueError as e:
            flash(str(e), "warning")
            return _ver(caso_id)
        except Exception:
            _erro("falha ao apagar")
        return redirect(url_for("anestesia_painel"))

    # ─── PDF / impressão ──────────────────────────────────────────────────────
    def _nome_arquivo(f):
        nome = "".join(ch if ch.isalnum() else "-" for ch in (f["c"]["pet"] or "").lower()).strip("-") or "animal"
        num = f"-{f['r']['numero']}" if f.get("r") else ""
        return f"ficha-anestesica{num}-{nome}.pdf"

    @app.route("/anestesia/<caso_id>/pdf")
    def anestesia_pdf(caso_id):
        """Ficha anestésica A4. ?ver=1 abre a versão HTML (com Imprimir / Baixar PDF)."""
        import config
        from .pdf_utils import pdf_context, render_pdf_response
        dados = adb.relatorio(caso_id)
        if not dados:
            flash("Ficha não encontrada.", "warning")
            return redirect(url_for("anestesia_painel"))
        dados["r"] = dados["r"] or {}
        ctx = pdf_context(clinica=config.CLINICA, asa_lista=list(cdb.ASA), estados=adb.ESTADOS, dores=adb.DORES,
                          sedacoes=adb.SEDACOES, qualidades=adb.QUALIDADES, **dados)
        if request.args.get("ver") == "1":
            return render_template("anestesia_pdf.html", tela=True, **ctx)
        resp = render_pdf_response("anestesia_pdf.html", _nome_arquivo(dados), tela=False, **ctx)
        if request.args.get("baixar") == "1" and resp.mimetype == "application/pdf":
            resp.headers["Content-Disposition"] = f'attachment; filename="{_nome_arquivo(dados)}"'
        return resp

    @app.route("/anestesia/em-branco")
    def anestesia_branco():
        """Ficha em branco para preencher à mão (mesmo layout)."""
        import config
        from .pdf_utils import pdf_context, render_pdf_response
        ctx = pdf_context(clinica=config.CLINICA, asa_lista=list(cdb.ASA), estados=adb.ESTADOS, dores=adb.DORES,
                          sedacoes=adb.SEDACOES, qualidades=adb.QUALIDADES, **adb.ficha_em_branco())
        if request.args.get("ver") == "1":
            return render_template("anestesia_pdf.html", tela=True, **ctx)
        return render_pdf_response("anestesia_pdf.html", "ficha-anestesica-em-branco.pdf", tela=False, **ctx)
