"""
webapp/laudos_routes.py — Telas do laudo de exame.

Registro (webapp/__init__.py):
    from .laudos_routes import register_laudos_routes
    register_laudos_routes(app)

Endpoints da equipe começam com "laudo" (permissoes.py: área "atendimento").
O do portal do tutor começa com "portal_" (login próprio do tutor).
"""

import logging
from datetime import date, datetime
from io import BytesIO

from flask import abort, flash, redirect, render_template, request, send_file, session, url_for

import config
from . import db, laudos as L

log = logging.getLogger(__name__)


def _usuario():
    u = session.get("usuario") or {}
    return u.get("nome") or u.get("username") or ""


def _nome_arquivo(dados):
    pet = "".join(ch if ch.isalnum() else "-" for ch in (dados["exame"]["pet"] or "animal").lower()).strip("-")
    num = f"-{dados['laudo']['numero']}" if dados.get("laudo") else ""
    return f"laudo{num}-{dados['laudo']['modelo'] if dados.get('laudo') else 'exame'}-{pet}.pdf"


def _form_inicial(modelo, exame=None, laudo=None, modelo_clinica=None):
    """Valores para preencher o formulário."""
    m = L.MODELOS[modelo]
    if laudo and laudo["modelo"] == modelo:
        return {"material": laudo["material"], "metodo": laudo["metodo"], "coleta": laudo["coleta_iso"],
                "vet_nome": laudo["vet_nome"], "vet_crmv": laudo["vet_crmv"], "valores": dict(laudo["valores"]),
                "textos": dict(laudo["textos"]), "conclusao": laudo["conclusao"], "obs": laudo["obs"],
                "especie": laudo["especie"]}
    f = {"material": m["material"], "metodo": m["metodo"],
         "coleta": (exame or {}).get("data_iso") or date.today().isoformat(),
         "vet_nome": (laudo or {}).get("vet_nome") or (exame or {}).get("solicitante") or _usuario(),
         "vet_crmv": (laudo or {}).get("vet_crmv") or "",
         "valores": dict((laudo or {}).get("valores") or {}),
         "textos": {s["chave"]: s["padrao"] for s in m.get("secoes", [])},
         "conclusao": m.get("conclusao", ""), "obs": (laudo or {}).get("obs") or "",
         "especie": L.especie_chave(((exame or {}).get("animal") or {}).get("especie"))}
    if modelo_clinica and modelo_clinica["base"] == modelo:
        f["material"] = modelo_clinica["material"] or f["material"]
        f["metodo"] = modelo_clinica["metodo"] or f["metodo"]
        f["textos"].update(modelo_clinica["textos"])
        f["conclusao"] = modelo_clinica["conclusao"] or f["conclusao"]
    return f


def _form_do_post(modelo):
    m = L.MODELOS.get(modelo) or L.MODELOS["livre"]
    fr = request.form
    return {"material": fr.get("material", ""), "metodo": fr.get("metodo", ""), "coleta": fr.get("coleta", ""),
            "vet_nome": fr.get("vet_nome", ""), "vet_crmv": fr.get("vet_crmv", ""),
            "valores": {p["chave"]: fr.get(f"v_{p['chave']}", "") for p in L.params_do_modelo(modelo)},
            "textos": {s["chave"]: fr.get(f"t_{s['chave']}", "") for s in m.get("secoes", [])},
            "conclusao": fr.get("conclusao", ""), "obs": fr.get("obs", ""),
            "especie": fr.get("especie", "cao"), "tipo_exame": fr.get("tipo_exame", "")}


def register_laudos_routes(app):

    def _erro(msg):
        log.exception("laudo: %s", msg)
        flash("Não foi possível concluir agora. Tente de novo.", "danger")

    @app.template_global()
    def laudos_exames_pet(id_cliente, id_animal):
        """Usado no histórico do cliente (aba Exames)."""
        try:
            return L.exames_do_animal(id_cliente, id_animal)
        except Exception:
            log.exception("laudo: falha ao listar exames do pet")
            return None

    @app.template_global()
    def laudos_liberados(exam_ids):
        """Usado no portal do tutor: {exam_id: número} dos laudos liberados."""
        return L.liberados(exam_ids)

    def _tela_form(modelo, exame, animal, cliente_nome, id_cliente, id_animal, form, laudo=None):
        mc = []
        try:
            mc = L.modelos_clinica(modelo)
        except Exception:
            log.exception("laudo: modelos da clínica indisponíveis")
        return render_template("laudo_form.html", modelo=modelo, m=L.MODELOS[modelo], modelos=L.MODELOS,
                               exame=exame, laudo=laudo, animal=animal, cliente_nome=cliente_nome,
                               id_cliente=id_cliente, id_animal=id_animal, form=form, especies=L.ESPECIES,
                               modelos_clinica=mc, ref_texto=L.ref_texto)

    # ─── Novo exame com laudo ─────────────────────────────────────────────────
    @app.route("/laudos/novo", methods=["GET", "POST"])
    def laudo_novo():
        id_cliente = request.values.get("id_cliente") or ""
        id_animal = request.values.get("id_animal") or ""
        animal_row = db._resolve_animal_pg(id_animal) if id_animal else None
        client_row = db._resolve_client_pg(id_cliente) if id_cliente else None
        if not animal_row or not client_row or str(animal_row["client_id"]) != str(client_row["id"]):
            flash("Abra o laudo a partir do pet, na ficha do cliente.", "warning")
            return redirect(url_for("clientes"))
        animal = db._map_animal_row(animal_row)
        modelo = request.values.get("modelo") or ""
        if modelo not in L.MODELOS:
            return render_template("laudo_escolher.html", modelos=L.MODELOS, animal=animal,
                                   cliente_nome=client_row.get("name") or "", id_cliente=id_cliente,
                                   id_animal=id_animal, modelos_clinica=_seguro(L.modelos_clinica, []))
        if request.method == "POST":
            form = _form_do_post(modelo)
            try:
                exam_id = L.criar_exame(id_cliente, id_animal, modelo, request.form, _usuario())
                if request.form.get("acao") == "liberar":
                    L.mudar_status(exam_id, "liberado", _usuario())
                    flash("Laudo salvo e finalizado.", "success")
                    return redirect(url_for("laudo_ver", exam_id=exam_id, perguntar=1))
                flash("Laudo salvo como rascunho.", "success")
                return redirect(url_for("laudo_ver", exam_id=exam_id))
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                _erro("falha ao criar exame com laudo")
        else:
            mc = L.get_modelo_clinica(request.args.get("mc") or "")
            form = _form_inicial(modelo, {"animal": animal}, modelo_clinica=mc)
            form["tipo_exame"] = L.MODELOS[modelo]["nome"]
        return _tela_form(modelo, None, animal, client_row.get("name") or "", id_cliente, id_animal, form)

    # ─── Laudar um exame que já existe ────────────────────────────────────────
    @app.route("/laudos/exame/<exam_id>/editar", methods=["GET", "POST"])
    def laudo_editar(exam_id):
        exame = L.get_exame(exam_id)
        if not exame:
            flash("Exame não encontrado.", "warning")
            return redirect(url_for("clientes"))
        laudo = L.get_laudo(exam_id)
        if laudo and laudo["liberado"]:
            flash("Este laudo está liberado. Volte para rascunho para editar.", "info")
            return redirect(url_for("laudo_ver", exam_id=exam_id))
        modelo = request.values.get("modelo") or (laudo or {}).get("modelo") or L.modelo_sugerido(exame["tipo"])
        if modelo not in L.MODELOS:
            modelo = "livre"
        if request.method == "POST":
            form = _form_do_post(modelo)
            acao = request.form.get("acao") or "salvar"
            try:
                if acao == "salvar_modelo":
                    L.salvar_modelo_clinica(request.form.get("nome_modelo"), request.form, modelo, _usuario())
                    flash("Modelo da clínica salvo. Ele aparece na hora de escolher o modelo.", "success")
                else:
                    L.salvar(exam_id, request.form, _usuario(), liberar=(acao == "liberar"))
                    flash("Laudo salvo e finalizado." if acao == "liberar" else "Laudo salvo como rascunho.", "success")
                    if acao == "liberar" and not (L.get_laudo(exam_id) or {}).get("no_portal"):
                        return redirect(url_for("laudo_ver", exam_id=exam_id, perguntar=1))
                    return redirect(url_for("laudo_ver", exam_id=exam_id))
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                _erro("falha ao salvar o laudo")
        else:
            mc = L.get_modelo_clinica(request.args.get("mc") or "")
            form = _form_inicial(modelo, exame, laudo, modelo_clinica=mc)
        return _tela_form(modelo, exame, exame["animal"], exame["tutor"], exame["id_cliente"], exame["id_animal"],
                          form, laudo)

    # ─── Ver laudo ────────────────────────────────────────────────────────────
    @app.route("/laudos/exame/<exam_id>")
    def laudo_ver(exam_id):
        try:
            dados = L.montar(exam_id)
        except Exception:
            _erro("falha ao abrir o laudo")
            return redirect(url_for("clientes"))
        if not dados:
            flash("Exame não encontrado.", "warning")
            return redirect(url_for("clientes"))
        if not dados["laudo"]:
            return redirect(url_for("laudo_editar", exam_id=exam_id))
        laudo, exame = dados["laudo"], dados["exame"]
        # Evolução de um parâmetro entre os laudos do pet.
        opcoes, graf, pontos, p_sel = [], None, [], None
        try:
            opcoes = L.parametros_com_historico(exame["id_animal"])
            chaves = [o[0] for o in opcoes]
            escolha = request.args.get("param") or ""
            if escolha not in chaves:
                alt = [a["chave"] for a in dados["alterados"] if a["chave"] in chaves]
                escolha = alt[0] if alt else (chaves[0] if chaves else "")
            if escolha:
                p_sel = _param_qualquer(escolha)
                pontos = L.evolucao(exame["id_animal"], escolha)
                graf = L.grafico(pontos, p_sel, laudo["especie"])
        except Exception:
            log.exception("laudo: falha no gráfico de evolução")
        return render_template("laudo_ver.html", **dados, opcoes=opcoes, graf=graf, pontos=pontos, p_sel=p_sel,
                               param_sel=(p_sel or {}).get("chave", ""))

    @app.route("/laudos/exame/<exam_id>/status", methods=["POST"])
    def laudo_status(exam_id):
        novo = request.form.get("status")
        if novo not in L.STATUS:
            abort(400)
        try:
            L.mudar_status(exam_id, novo, _usuario())
            flash("Laudo finalizado." if novo == "liberado" else "Laudo voltou para rascunho (saiu do portal do tutor).",
                  "success")
        except ValueError as e:
            flash(str(e), "warning")
            return redirect(url_for("laudo_ver", exam_id=exam_id))
        except Exception:
            _erro("falha ao mudar status")
            return redirect(url_for("laudo_ver", exam_id=exam_id))
        return redirect(url_for("laudo_ver", exam_id=exam_id, perguntar=1 if novo == "liberado" else None))

    @app.route("/laudos/exame/<exam_id>/portal", methods=["POST"])
    def laudo_no_portal(exam_id):
        mostrar = request.form.get("mostrar") == "1"
        try:
            L.no_portal(exam_id, mostrar)
            flash("Laudo liberado para o tutor ver no portal (se a seção Exames estiver ligada)." if mostrar
                  else "O laudo não aparece mais no portal do tutor.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        return redirect(url_for("laudo_ver", exam_id=exam_id))

    @app.route("/laudos/exame/<exam_id>/apagar", methods=["POST"])
    def laudo_apagar(exam_id):
        exame = L.get_exame(exam_id)
        try:
            L.apagar(exam_id)
            flash("Laudo apagado. O exame continua no histórico do pet.", "success")
        except Exception:
            _erro("falha ao apagar")
        if exame:
            return redirect(url_for("cliente", id_cliente=exame["id_cliente"], animal=exame["id_animal"],
                                    secao="exames") + "#historico")
        return redirect(url_for("clientes"))

    # ─── Anexos ───────────────────────────────────────────────────────────────
    @app.route("/laudos/exame/<exam_id>/anexar", methods=["POST"])
    def laudo_anexar(exam_id):
        try:
            n = L.anexar(exam_id, request.files.getlist("anexos"), request.form.get("legenda"), _usuario())
            flash(f"{n} arquivo{'s anexados' if n > 1 else ' anexado'}.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao anexar")
        return redirect(url_for("laudo_ver", exam_id=exam_id) + "#anexos")

    @app.route("/laudos/anexo/<anexo_id>")
    def laudo_anexo(anexo_id):
        a = L.get_anexo(anexo_id)
        if not a:
            abort(404)
        return send_file(BytesIO(bytes(a["data"])), mimetype=a["mime_type"], download_name=a["file_name"],
                         as_attachment=request.args.get("baixar") == "1")

    @app.route("/laudos/anexo/<anexo_id>/apagar", methods=["POST"])
    def laudo_anexo_apagar(anexo_id):
        try:
            exam_id = L.apagar_anexo(anexo_id)
            flash("Anexo apagado.", "success")
            return redirect(url_for("laudo_ver", exam_id=exam_id) + "#anexos")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao apagar anexo")
        return redirect(request.referrer or url_for("clientes"))

    # ─── Modelos próprios ─────────────────────────────────────────────────────
    @app.route("/laudos/cabecalho", methods=["POST"])
    def laudo_cabecalho():
        from .extras_comum import salvar_ajustes
        salvar_ajustes("laudo_cabecalho", {"titulo": (request.form.get("titulo") or "").strip()[:120],
                                           "linha": (request.form.get("linha") or "").strip()[:160]})
        flash("Cabeçalho dos laudos salvo.", "success")
        return redirect(url_for("laudo_modelos"))

    @app.route("/laudos/modelos")
    def laudo_modelos():
        from .extras_comum import ajustes
        return render_template("laudo_modelos.html", lista=_seguro(L.modelos_clinica, []), modelos=L.MODELOS,
                               cab=ajustes("laudo_cabecalho", {"titulo": "", "linha": ""}), clinica=config.CLINICA)

    @app.route("/laudos/modelos/<modelo_id>/apagar", methods=["POST"])
    def laudo_modelo_apagar(modelo_id):
        try:
            L.apagar_modelo_clinica(modelo_id)
            flash("Modelo apagado.", "success")
        except Exception:
            _erro("falha ao apagar modelo")
        return redirect(url_for("laudo_modelos"))

    # ─── PDF ──────────────────────────────────────────────────────────────────
    def _pdf(exam_id, tela, baixar=False, portal=False):
        from .pdf_utils import pdf_context, render_pdf_response
        dados = L.montar(exam_id, com_imagens=True)
        if not dados or not dados["laudo"]:
            return None
        from .extras_comum import ajustes
        cab = ajustes("laudo_cabecalho", {"titulo": "", "linha": ""})
        hoje = datetime.now(L.BRT)
        meses = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro",
                 "novembro", "dezembro"]
        ctx = pdf_context(clinica=config.CLINICA, emitido=hoje.strftime("%d/%m/%Y %H:%M"), portal=portal,
                          cab_titulo=cab["titulo"] or config.CLINICA.get("nome") or "",
                          cab_linha=cab["linha"] or config.CLINICA.get("email") or "",
                          data_extenso=f"{hoje.day:02d} de {meses[hoje.month - 1].capitalize()} de {hoje.year}",
                          curtos=(L.MODELOS.get((dados.get("laudo") or {}).get("modelo") or "", {}) or {}).get("curtos", []),
                          **dados)
        if tela:
            return render_template("laudo_pdf.html", tela=True, **ctx)
        resp = render_pdf_response("laudo_pdf.html", _nome_arquivo(dados), tela=False, **ctx)
        if baixar and resp.mimetype == "application/pdf":
            resp.headers["Content-Disposition"] = f'attachment; filename="{_nome_arquivo(dados)}"'
        return resp

    @app.route("/laudos/exame/<exam_id>/pdf")
    def laudo_pdf(exam_id):
        """PDF A4 do laudo. ?ver=1 abre a versão HTML (Imprimir / Baixar PDF)."""
        resp = _pdf(exam_id, request.args.get("ver") == "1", request.args.get("baixar") == "1")
        if resp is None:
            flash("Laudo não encontrado.", "warning")
            return redirect(url_for("clientes"))
        return resp

    # ─── Portal do tutor ──────────────────────────────────────────────────────
    from .portal_routes import tutor_obrigatorio

    @app.route("/portal/laudo/<exam_id>")
    @tutor_obrigatorio
    def portal_laudo_pdf(clientes, exam_id):
        from . import portal_db
        laudo = L.get_laudo(exam_id) if db._uuid_or_none(exam_id) else None
        if (not laudo or not laudo["no_portal"]
                or laudo["client_id"] not in {str(c["id"]) for c in clientes}
                or "exames" not in portal_db.secoes_visiveis_cliente(laudo["client_id"])):
            return redirect(url_for("portal_inicio"))
        return _pdf(exam_id, tela=False, baixar=request.args.get("baixar") == "1", portal=True)


def _seguro(func, padrao):
    try:
        return func()
    except Exception:
        log.exception("laudo: falha em %s", getattr(func, "__name__", "?"))
        return padrao


def _param_qualquer(chave):
    for k in L.MODELOS:
        p = L.param(k, chave)
        if p:
            return p
    return None
