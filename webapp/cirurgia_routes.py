"""
webapp/cirurgia_routes.py — Telas do Bloco cirúrgico.

Registro: em webapp/__init__.py,
    from .cirurgia_routes import register_cirurgia_routes
    register_cirurgia_routes(app)

Flag opcional: MODULO_CIRURGIA=0 no .env desliga o módulo (as rotas não são
registradas). Sem a variável, fica ligado.
"""

import logging
import os
from io import BytesIO

from flask import abort, flash, redirect, render_template, request, send_file, session, url_for

from . import cirurgia_db as cdb, db

log = logging.getLogger(__name__)


def modulo_ligado():
    return (os.environ.get("MODULO_CIRURGIA", "1") or "1").strip().lower() not in ("0", "false", "nao", "não", "off")


def _usuario():
    u = session.get("usuario") or {}
    return u.get("nome") or u.get("username") or ""


def register_cirurgia_routes(app):
    if not modulo_ligado():
        return

    def _erro(msg_log):
        log.exception("bloco cirúrgico: %s", msg_log)
        flash("Não foi possível concluir agora. Tente de novo.", "danger")

    def _ver(caso_id, ancora=""):
        return redirect(url_for("cirurgia_ver", caso_id=caso_id) + (f"#{ancora}" if ancora else ""))

    def _acao(caso_id, ancora, func, ok_msg):
        """Executa uma ação POST padrão: mensagem de sucesso, aviso (ValueError) ou erro."""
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
    @app.route("/cirurgia")
    def cirurgia_painel():
        try:
            p = cdb.painel()
        except Exception:
            _erro("falha ao carregar o painel")
            return redirect(url_for("dashboard"))
        return render_template("cirurgia.html", p=p, status=cdb.STATUS)

    # ─── Nova cirurgia (busca do cliente + formulário) ────────────────────────
    @app.route("/cirurgia/nova", methods=["GET", "POST"])
    def cirurgia_nova():
        id_cliente = request.values.get("id_cliente") or ""
        id_animal = request.values.get("id_animal") or ""
        cliente = db.get_cliente(id_cliente) if id_cliente else None
        animal = None
        if cliente and id_animal:
            animal = next((a for a in db.get_animais_cliente(id_cliente) if a.get("id_animal") == id_animal), None)
        if not (cliente and animal):
            q = (request.args.get("q") or "").strip()
            achados = db.buscar_clientes_com_animais(q=q, limite=20) if q else []
            return render_template("cirurgia_nova.html", escolher=True, q=q, achados=achados)
        usuario = _usuario()
        amanha = cdb.agora().replace(hour=8, minute=0) + cdb.timedelta(days=1)
        form = {"quando": amanha.strftime("%Y-%m-%dT%H:%M"), "cirurgiao_nome": usuario}
        if request.method == "POST":
            form = request.form.to_dict()
            try:
                novo = cdb.criar_caso(request.form, id_cliente, id_animal, usuario)
                flash("Cirurgia agendada.", "success")
                try:
                    from .tecnicas_cirurgicas import depois_de_salvar
                    salva = depois_de_salvar(request.form, usuario)
                    if salva:
                        flash(f"Técnica “{salva}” salva na biblioteca.", "info")
                except ValueError as e:
                    flash(str(e), "warning")
                except Exception:
                    log.exception("cirurgia: falha ao salvar a técnica na biblioteca")
                return _ver(novo)
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                _erro("falha ao agendar")
        try:
            vets = cdb.vets_usados()
        except Exception:
            vets = []
        from .tecnicas_cirurgicas import listar as listar_tecnicas
        return render_template("cirurgia_nova.html", escolher=False, cliente=cliente, animal=animal,
                               id_cliente=id_cliente, id_animal=id_animal, form=form, vets=vets,
                               tecnicas=listar_tecnicas(),
                               procedimentos=cdb.PROCEDIMENTOS)

    # ─── Ficha da cirurgia ────────────────────────────────────────────────────
    @app.route("/cirurgia/<caso_id>")
    def cirurgia_ver(caso_id):
        c = cdb.get_caso(caso_id)
        if not c:
            flash("Cirurgia não encontrada.", "warning")
            return redirect(url_for("cirurgia_painel"))
        tem_ficha = "anestesia_ver" in app.view_functions
        if c["so_anestesia"] and tem_ficha:      # ficha anestésica avulsa (sem cirurgia)
            return redirect(url_for("anestesia_ver", caso_id=caso_id))
        ficha_anest = None
        if tem_ficha:
            try:
                from . import anestesia_db as adb
                ficha_anest = adb.resumo(caso_id)
            except Exception:
                log.exception("bloco cirúrgico: falha ao ler a ficha anestésica")
        try:
            from . import petshop_db as pdb
            estoque = [p for p in pdb.listar_produtos(setor="clinica") if p["qtd"] > 0]
        except Exception:
            estoque = []
        lista_sinais = cdb.sinais(caso_id)
        its = cdb.itens(caso_id)
        try:
            vets = cdb.vets_usados()
        except Exception:
            vets = []
        peso_ultimo = ""
        if c["id_cliente"] and c["id_animal"] and not c["peso"]:
            try:
                peso_ultimo = db.get_peso_atual(c["id_cliente"], c["id_animal"])
            except Exception:
                peso_ultimo = ""
        internacao = None
        if c["internacao_id"]:
            try:
                from . import internacao_db as idb
                internacao = idb.get_internacao(c["internacao_id"])
            except Exception:
                internacao = None
        eq = cdb.equipe(caso_id)
        from .tecnicas_cirurgicas import listar as listar_tecnicas
        return render_template(
            "cirurgia_ver.html", c=c, equipe=eq, tecnicas=listar_tecnicas(), exames=cdb.exames(caso_id), sinais=lista_sinais,
            graficos=cdb.graficos(lista_sinais),
            anestesia_itens=[i for i in its if i["grupo"] == "anestesia"],
            materiais=[i for i in its if i["grupo"] == "material"],
            anexos=[a for a in cdb.anexos(caso_id) if not a["exame_id"]], eventos=cdb.eventos(caso_id),
            estoque=estoque, vets=vets, usuario=_usuario(), peso_ultimo=peso_ultimo, internacao=internacao,
            agora=cdb.agora().strftime("%Y-%m-%dT%H:%M"),
            status=cdb.STATUS, fluxo=cdb.FLUXO, funcoes=cdb.FUNCOES, asa=cdb.ASA, exames_padrao=cdb.EXAMES_PADRAO,
            exame_status=cdb.EXAME_STATUS, tipos_itens=cdb.ITENS, tipos_anestesia=cdb.TIPOS_ANESTESIA,
            tipos_material=cdb.TIPOS_MATERIAL, vias=cdb.VIAS, manutencao=cdb.MANUTENCAO, via_aerea=cdb.VIA_AEREA,
            planos=cdb.PLANOS, fios=cdb.FIOS, destinos=cdb.DESTINOS, procedimentos=cdb.PROCEDIMENTOS,
            sinais_def=cdb.SINAIS, nomes_equipe=sorted({m["nome"] for m in eq} | {_usuario()} - {""}),
            ficha_anest=ficha_anest)

    # ─── PDFs ─────────────────────────────────────────────────────────────────
    def _nome_arquivo(c, prefixo):
        nome = "".join(ch if ch.isalnum() else "-" for ch in c["pet"].lower()).strip("-") or "animal"
        return f"{prefixo}-{nome}.pdf"

    @app.route("/cirurgia/<caso_id>/relatorio")
    def cirurgia_relatorio(caso_id):
        """Relatório cirúrgico. ?ver=1 abre a versão HTML (com botão Imprimir)."""
        import config
        from .pdf_utils import pdf_context, render_pdf_response
        dados = cdb.relatorio(caso_id)
        if not dados:
            flash("Cirurgia não encontrada.", "warning")
            return redirect(url_for("cirurgia_painel"))
        if "anestesia_ver" in app.view_functions:
            try:
                from . import anestesia_db as adb
                dados["ficha_anest"] = adb.resumo(caso_id)
            except Exception:
                log.exception("bloco cirúrgico: falha ao ler a ficha anestésica")
        ctx = pdf_context(clinica=config.CLINICA, **dados)
        if request.args.get("ver") == "1":
            return render_template("cirurgia_relatorio.html", tela=True, **ctx)
        return render_pdf_response("cirurgia_relatorio.html", _nome_arquivo(dados["c"], "cirurgia"), tela=False, **ctx)

    @app.route("/cirurgia/<caso_id>/termo")
    def cirurgia_termo(caso_id):
        """Termo de autorização para imprimir e assinar. ?ver=1 abre em HTML."""
        import config
        from .pdf_utils import pdf_context, render_pdf_response
        dados = cdb.termo(caso_id)
        if not dados:
            flash("Cirurgia não encontrada.", "warning")
            return redirect(url_for("cirurgia_painel"))
        ctx = pdf_context(clinica=config.CLINICA, asa=cdb.ASA, **dados)
        if request.args.get("ver") == "1":
            return render_template("cirurgia_termo.html", tela=True, **ctx)
        return render_pdf_response("cirurgia_termo.html", _nome_arquivo(dados["c"], "termo-cirurgia"), tela=False, **ctx)

    # ─── Agenda e etapas ──────────────────────────────────────────────────────
    @app.route("/cirurgia/<caso_id>/agenda", methods=["POST"])
    def cirurgia_agenda(caso_id):
        return _acao(caso_id, "", lambda: cdb.atualizar_agenda(caso_id, request.form, _usuario()), "Agenda atualizada.")

    @app.route("/cirurgia/<caso_id>/etapa", methods=["POST"])
    def cirurgia_etapa(caso_id):
        novo = request.form.get("status") or ""
        msg = {"cancelada": "Cirurgia cancelada.", "agendada": "Cirurgia de volta para a agenda."}.get(
            novo, f"Etapa: {cdb.STATUS.get(novo, ('',))[0]}.")
        return _acao(caso_id, "", lambda: cdb.mudar_status(caso_id, novo, _usuario(), request.form.get("motivo")), msg)

    @app.route("/cirurgia/<caso_id>/tempo", methods=["POST"])
    def cirurgia_tempo(caso_id):
        col = request.form.get("col") or ""
        limpar = request.form.get("limpar") == "1"
        return _acao(caso_id, "tempos", lambda: cdb.marcar_tempo(caso_id, col, request.form.get("quando"), _usuario(),
                                                                 limpar),
                     "Horário apagado." if limpar else "Horário marcado.")

    # ─── Equipe ───────────────────────────────────────────────────────────────
    @app.route("/cirurgia/<caso_id>/equipe", methods=["POST"])
    def cirurgia_equipe(caso_id):
        return _acao(caso_id, "equipe", lambda: cdb.adicionar_membro(caso_id, request.form, _usuario()),
                     "Equipe atualizada.")

    @app.route("/cirurgia/equipe/<membro_id>/remover", methods=["POST"])
    def cirurgia_equipe_remover(membro_id):
        try:
            caso_id = cdb.remover_membro(membro_id, _usuario())
            flash("Removido(a) da equipe.", "success")
            return _ver(caso_id, "equipe")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao remover membro")
        return redirect(request.referrer or url_for("cirurgia_painel"))

    # ─── Pré-operatório ───────────────────────────────────────────────────────
    @app.route("/cirurgia/<caso_id>/preop", methods=["POST"])
    def cirurgia_preop(caso_id):
        return _acao(caso_id, "preop", lambda: cdb.salvar_preop(caso_id, request.form, _usuario()),
                     "Avaliação pré-operatória salva.")

    @app.route("/cirurgia/<caso_id>/exame", methods=["POST"])
    def cirurgia_exame(caso_id):
        return _acao(caso_id, "preop", lambda: cdb.adicionar_exame(caso_id, request.form, request.files.getlist("anexos"),
                                                                   _usuario()), "Exame adicionado.")

    @app.route("/cirurgia/exame/<exame_id>/<acao>", methods=["POST"])
    def cirurgia_exame_acao(exame_id, acao):
        try:
            if acao == "salvar":
                caso_id = cdb.atualizar_exame(exame_id, request.form, request.files.getlist("anexos"), _usuario())
                flash("Exame atualizado.", "success")
            elif acao == "remover":
                caso_id = cdb.remover_exame(exame_id, _usuario())
                flash("Exame removido.", "success")
            else:
                abort(404)
            return _ver(caso_id, "preop")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro(f"falha no exame ({acao})")
        return redirect(request.referrer or url_for("cirurgia_painel"))

    @app.route("/cirurgia/<caso_id>/termo-assinado", methods=["POST"])
    def cirurgia_termo_assinado(caso_id):
        assinado = request.form.get("assinado") == "1"
        return _acao(caso_id, "preop", lambda: cdb.marcar_termo(caso_id, assinado, request.files.getlist("anexos"),
                                                                _usuario()),
                     "Termo marcado como assinado." if assinado else "Marcação do termo desfeita.")

    # ─── Anexos ───────────────────────────────────────────────────────────────
    @app.route("/cirurgia/<caso_id>/anexar", methods=["POST"])
    def cirurgia_anexar(caso_id):
        return _acao(caso_id, "anexos", lambda: cdb.anexar(caso_id, request.files.getlist("anexos"),
                                                           request.form.get("legenda"), _usuario()), "Arquivo anexado.")

    @app.route("/cirurgia/anexo/<anexo_id>")
    def cirurgia_anexo(anexo_id):
        a = cdb.get_anexo(anexo_id)
        if not a:
            abort(404)
        resp = send_file(BytesIO(bytes(a["data"])), mimetype=a["mime_type"],
                         as_attachment=request.args.get("baixar") == "1", download_name=a["file_name"])
        resp.headers["Cache-Control"] = "private, max-age=3600"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    @app.route("/cirurgia/anexo/<anexo_id>/apagar", methods=["POST"])
    def cirurgia_anexo_apagar(anexo_id):
        try:
            caso_id = cdb.apagar_anexo(anexo_id, _usuario())
            flash("Anexo apagado.", "success")
            return _ver(caso_id, "anexos")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao apagar anexo")
        return redirect(request.referrer or url_for("cirurgia_painel"))

    # ─── Anestesia, fármacos e materiais ──────────────────────────────────────
    @app.route("/cirurgia/<caso_id>/anestesia", methods=["POST"])
    def cirurgia_anestesia(caso_id):
        return _acao(caso_id, "anestesia", lambda: cdb.salvar_anestesia(caso_id, request.form, _usuario()),
                     "Protocolo anestésico salvo.")

    @app.route("/cirurgia/<caso_id>/item", methods=["POST"])
    def cirurgia_item(caso_id):
        grupo = cdb.ITENS.get(request.form.get("tipo") or "", ("", "", "", "anestesia"))[3]
        return _acao(caso_id, "anestesia" if grupo == "anestesia" else "descricao",
                     lambda: cdb.adicionar_item(caso_id, request.form, _usuario()),
                     "Lançado" + (" e baixado do estoque." if request.form.get("produto_id") else "."))

    @app.route("/cirurgia/item/<item_id>/apagar", methods=["POST"])
    def cirurgia_item_apagar(item_id):
        try:
            caso_id = cdb.remover_item(item_id, _usuario())
            flash("Lançamento apagado. Se tinha baixa de estoque, ela foi devolvida.", "success")
            return _ver(caso_id, request.form.get("ancora") or "anestesia")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao apagar lançamento")
        return redirect(request.referrer or url_for("cirurgia_painel"))

    # ─── Monitoração ──────────────────────────────────────────────────────────
    @app.route("/cirurgia/<caso_id>/sinais", methods=["POST"])
    def cirurgia_sinais(caso_id):
        return _acao(caso_id, "monitoracao", lambda: cdb.adicionar_sinais(caso_id, request.form, _usuario()),
                     "Parâmetros registrados.")

    @app.route("/cirurgia/sinais/<sinal_id>/apagar", methods=["POST"])
    def cirurgia_sinais_apagar(sinal_id):
        try:
            caso_id = cdb.remover_sinais(sinal_id)
            flash("Registro apagado.", "success")
            return _ver(caso_id, "monitoracao")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao apagar sinais")
        return redirect(request.referrer or url_for("cirurgia_painel"))

    # ─── Descrição e pós-operatório ───────────────────────────────────────────
    @app.route("/cirurgia/<caso_id>/descricao", methods=["POST"])
    def cirurgia_descricao(caso_id):
        def _salvar():
            cdb.salvar_descricao(caso_id, request.form, _usuario())
            from .tecnicas_cirurgicas import depois_de_salvar
            dados = request.form.to_dict()
            if not dados.get("tecnica_nome"):
                dados["procedimento"] = (cdb.get_caso(caso_id) or {}).get("procedimento") or ""
            if depois_de_salvar(dados, _usuario()):
                flash("Técnica salva na biblioteca para usar em outras cirurgias.", "info")
        return _acao(caso_id, "descricao", _salvar, "Descrição cirúrgica salva.")

    @app.route("/cirurgia/<caso_id>/posop", methods=["POST"])
    def cirurgia_posop(caso_id):
        return _acao(caso_id, "posop", lambda: cdb.salvar_posop(caso_id, request.form, _usuario()),
                     "Pós-operatório salvo." + (" Retorno(s) na agenda." if request.form.get("agendar") == "1"
                                                and (request.form.get("retorno") or request.form.get("pontos")) else ""))

    @app.route("/cirurgia/<caso_id>/receita", methods=["POST"])
    def cirurgia_receita(caso_id):
        try:
            rid = cdb.gerar_receita(caso_id, _usuario())
            flash("Receita gerada. Confira e imprima.", "success")
            return redirect(url_for("ver_receita", receita_id=rid))
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao gerar receita")
        return _ver(caso_id, "posop")

    @app.route("/cirurgia/<caso_id>/internar", methods=["POST"])
    def cirurgia_internar(caso_id):
        try:
            internacao_id = cdb.internar(caso_id, _usuario())
            flash("Animal internado para o pós-operatório.", "success")
            return redirect(url_for("internamento_ver", internacao_id=internacao_id))
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao internar")
        return _ver(caso_id, "posop")

    # ─── Finalizar, cobrança, prontuário ──────────────────────────────────────
    @app.route("/cirurgia/<caso_id>/finalizar", methods=["POST"])
    def cirurgia_finalizar(caso_id):
        try:
            ticket_id, avisos = cdb.finalizar(caso_id, request.form, _usuario())
            msg = "Cirurgia finalizada e registrada no prontuário do pet."
            if ticket_id:
                msg += " Ticket gerado (pendente)."
            flash(msg, "success")
            for a in avisos:
                flash(a[0].upper() + a[1:] + ".", "warning")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao finalizar")
        return _ver(caso_id)

    @app.route("/cirurgia/<caso_id>/reabrir", methods=["POST"])
    def cirurgia_reabrir(caso_id):
        return _acao(caso_id, "", lambda: cdb.reabrir(caso_id, _usuario()), "Cirurgia reaberta.")

    @app.route("/cirurgia/<caso_id>/ticket", methods=["POST"])
    def cirurgia_ticket(caso_id):
        try:
            ticket_id = cdb.gerar_ticket(caso_id, _usuario())
            flash("Ticket gerado (pendente). Confira e receba no financeiro.", "success")
            return redirect(url_for("ver_ticket", ticket_id=ticket_id))
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            _erro("falha ao gerar ticket")
        return _ver(caso_id)

    @app.route("/cirurgia/<caso_id>/prontuario", methods=["POST"])
    def cirurgia_prontuario(caso_id):
        return _acao(caso_id, "", lambda: cdb.registrar_prontuario(caso_id), "Prontuário do pet atualizado.")

    @app.route("/cirurgia/<caso_id>/apagar", methods=["POST"])
    def cirurgia_apagar(caso_id):
        try:
            c = cdb.apagar_caso(caso_id, _usuario())
            flash("Cirurgia apagada. O estoque usado foi devolvido."
                  + (" O ticket gerado continua no financeiro." if c["ticket_id"] else ""), "success")
        except ValueError as e:
            flash(str(e), "warning")
            return _ver(caso_id)
        except Exception:
            _erro("falha ao apagar")
        return redirect(url_for("cirurgia_painel"))
