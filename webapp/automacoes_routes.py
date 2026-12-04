"""
webapp/automacoes_routes.py — Telas da Central de automações e do feed de atividades.

  /automacoes                      central (cards, fila do WhatsApp, últimas execuções)
  /automacoes/<chave>              configurar uma automação (liga/desliga, quando, canal, texto)
  /automacoes/rodar     [POST]     "Rodar agora" (simular=1 só mostra o que enviaria)
  /automacoes/fila/<id>/enviado    marca o lembrete da fila do WhatsApp como enviado
  /automacoes/fila/<id>/descartar
  /automacoes/historico            o que foi enviado/gerado, quando, para quem, canal, erros
  /tarefas/automacoes?token=...    para o cron da VPS (token em AUTOMACOES_TOKEN)
  /atividades                      feed "o tutor fez algo" (filtro por tipo, marcar lidas)
  /atividades/<id>/abrir           marca como lida e abre o link
  /atividades/lidas     [POST]     marca todas (ou ids) como lidas
"""

import hmac
import logging
import os

from flask import abort, flash, jsonify, redirect, render_template, request, session, url_for

from . import atividades, atividades_feed, automacoes as am

log = logging.getLogger(__name__)

# Endpoint chamado pelo cron: sem login da equipe (protegido pelo token).
ENDPOINT_CRON = "tarefas_automacoes"


def _usuario():
    u = session.get("usuario") or {}
    return u.get("nome") or u.get("username") or "equipe"


def _voltar(padrao):
    destino = request.form.get("voltar") or request.args.get("voltar") or ""
    return redirect(destino if destino.startswith("/") and not destino.startswith("//") else padrao)


def _token_ok():
    esperado = os.environ.get("AUTOMACOES_TOKEN", "").strip()
    if len(esperado) < 16:          # sem token (ou fraco demais) a rota fica desligada
        return False
    recebido = (request.headers.get("X-Automacoes-Token") or request.args.get("token")
                or request.form.get("token") or "").strip()
    return hmac.compare_digest(recebido.encode(), esperado.encode())


def _json_resumo(res):
    return {
        "ok": True, "simulado": res["simulado"], "agora": res["agora"].strftime("%Y-%m-%d %H:%M"),
        "totais": res["totais"],
        "automacoes": [{"chave": a["chave"], "itens": len(a["itens"]), "motivo": a["motivo"]}
                       for a in res["automacoes"]],
    }


def register_automacoes_routes(app):

    # A rota do cron não passa pelo login da equipe (o token protege).
    try:
        from .routes import ENDPOINTS_PUBLICOS
        ENDPOINTS_PUBLICOS.add(ENDPOINT_CRON)
    except Exception:
        log.exception("automacoes: não consegui liberar a rota do cron no login")

    @app.context_processor
    def injetar_atividades_menu():
        # Função (preguiçosa): só consulta o banco se o template chamar atividades_menu().
        return {"atividades_menu": atividades_feed.menu}

    # ─── Central ──────────────────────────────────────────────────────────────
    @app.route("/automacoes")
    def automacoes():
        try:
            cfg = am.carregar_config()
            fila = am.fila_whatsapp()
            execucoes = am.ultimas_execucoes(5)
            stats = am.resumo_por_automacao()
        except Exception:
            log.exception("automacoes: falha ao carregar a central")
            flash("Não foi possível carregar as automações.", "danger")
            return redirect(url_for("dashboard"))
        cards = []
        for a in am.AUTOMACOES:
            ok, motivo = am.disponivel(a)
            cards.append({**a, "cfg": cfg[a["chave"]], "disponivel": ok, "motivo": motivo,
                          "canal_info": am.CANAIS[cfg[a["chave"]]["canal"]], "stats": stats.get(a["chave"], {})})
        return render_template("automacoes.html", cards=cards, fila=fila, execucoes=execucoes,
                               canais=am.status_canais(), hora_limite=am.HORA_LIMITE_TUTOR,
                               agora=am.agora_brt())

    @app.route("/automacoes/<chave>", methods=["GET", "POST"])
    def automacao_editar(chave):
        auto = am.POR_CHAVE.get(chave)
        if not auto:
            abort(404)
        if request.method == "POST":
            try:
                if request.form.get("acao") == "restaurar":
                    am.restaurar_texto(chave)
                    flash("Texto padrão restaurado.", "success")
                    return redirect(url_for("automacao_editar", chave=chave))
                am.salvar_config(chave, request.form)
                flash(f"\"{auto['nome']}\" salva.", "success")
                return redirect(url_for("automacoes"))
            except ValueError as e:
                flash(str(e), "warning")
                form = request.form.to_dict()
                form["ativo"] = request.form.get("ativo") in ("1", "on")
                cfg = {**am.carregar_config()[chave], **form}
            except Exception:
                log.exception("automacoes: falha ao salvar %s", chave)
                flash("Não foi possível salvar.", "danger")
                cfg = am.carregar_config()[chave]
        else:
            cfg = am.carregar_config()[chave]
        ok, motivo = am.disponivel(auto)
        canais = [(k, am.CANAIS[k]) for k in am.canais_permitidos(auto)]
        return render_template("automacoes_editar.html", a=auto, cfg=cfg, canais=canais, disponivel=ok,
                               motivo=motivo, st=am.status_canais(), exemplo=am.exemplo_variaveis(auto),
                               hora_limite=am.HORA_LIMITE_TUTOR)

    @app.route("/automacoes/<chave>/alternar", methods=["POST"])
    def automacao_alternar(chave):
        try:
            am.alternar(chave, request.form.get("ligar") == "1")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("automacoes: falha ao alternar %s", chave)
            flash("Não foi possível mudar a automação.", "danger")
        return _voltar(url_for("automacoes"))

    @app.route("/automacoes/rodar", methods=["POST"])
    def automacoes_rodar():
        simular = request.form.get("simular") == "1"
        somente = [request.form["chave"]] if request.form.get("chave") in am.POR_CHAVE else None
        try:
            res = am.rodar_automacoes(simular=simular, origem="botão", somente=somente)
        except Exception:
            log.exception("automacoes: falha ao rodar")
            flash("Não foi possível rodar as automações.", "danger")
            return redirect(url_for("automacoes"))
        if simular:
            return render_template("automacoes_simulacao.html", res=res, canais=am.CANAIS, somente=somente)
        t = res["totais"]
        partes = [f"{t['enviados']} enviado(s)", f"{t['fila']} na fila do WhatsApp"]
        if t["sem_contato"]:
            partes.append(f"{t['sem_contato']} sem contato")
        if t["erros"]:
            partes.append(f"{t['erros']} com erro")
        if t["adiados"]:
            partes.append(f"{t['adiados']} ficaram para a próxima rodada")
        flash("Automações rodadas: " + ", ".join(partes) + ".", "danger" if t["erros"] else "success")
        return redirect(url_for("automacoes"))

    # ─── Fila do WhatsApp ─────────────────────────────────────────────────────
    def _resposta_fila(ok, msg_erro):
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify({"ok": ok})
        if not ok:
            flash(msg_erro, "warning")
        return _voltar(url_for("automacoes") + "#fila")

    @app.route("/automacoes/fila/<log_id>/enviado", methods=["POST"])
    def automacao_fila_enviado(log_id):
        try:
            ok = am.marcar_enviado_fila(log_id, _usuario())
        except Exception:
            log.exception("automacoes: falha ao marcar enviado")
            ok = False
        return _resposta_fila(ok, "Esse lembrete já tinha sido marcado.")

    @app.route("/automacoes/fila/<log_id>/descartar", methods=["POST"])
    def automacao_fila_descartar(log_id):
        try:
            ok = am.descartar_fila(log_id, _usuario())
        except Exception:
            log.exception("automacoes: falha ao descartar")
            ok = False
        return _resposta_fila(ok, "Esse lembrete já tinha saído da fila.")

    # ─── Histórico ────────────────────────────────────────────────────────────
    @app.route("/automacoes/historico")
    def automacoes_historico():
        filtro_a = request.args.get("automacao", "")
        filtro_s = request.args.get("status", "")
        try:
            linhas = am.historico(filtro_a, filtro_s, 300)
            execucoes = am.ultimas_execucoes(20)
        except Exception:
            log.exception("automacoes: falha ao ler histórico")
            flash("Não foi possível carregar o histórico.", "danger")
            return redirect(url_for("automacoes"))
        return render_template("automacoes_historico.html", linhas=linhas, execucoes=execucoes,
                               automacoes_lista=am.AUTOMACOES, status_lista=am.STATUS_LOG,
                               filtro_a=filtro_a, filtro_s=filtro_s)

    # ─── Cron (VPS) ───────────────────────────────────────────────────────────
    @app.route("/tarefas/automacoes", methods=["GET", "POST"], endpoint=ENDPOINT_CRON)
    def tarefas_automacoes():
        if not _token_ok():
            return jsonify({"ok": False, "erro": "token inválido"}), 403
        simular = request.values.get("simular") == "1"
        try:
            res = am.rodar_automacoes(simular=simular, origem="cron")
        except Exception as e:
            log.exception("automacoes: falha no cron")
            return jsonify({"ok": False, "erro": str(e)[:300]}), 500
        return jsonify(_json_resumo(res))

    # ─── Atividades ───────────────────────────────────────────────────────────
    @app.route("/atividades")
    def atividades_tela():
        tipo = request.args.get("tipo", "")
        so_nao_lidas = request.args.get("nao_lidas") == "1"
        try:
            limite = max(50, min(int(request.args.get("limite", 50)), 500))
        except ValueError:
            limite = 50
        try:
            itens = atividades_feed.listar(tipo, so_nao_lidas, limite)
            tipos = atividades_feed.tipos_com_contagem()
            n_nao_lidas = atividades.nao_lidas()
        except Exception:
            log.exception("atividades: falha ao carregar")
            flash("Não foi possível carregar as atividades.", "danger")
            return redirect(url_for("dashboard"))
        return render_template("atividades.html", itens=itens, tipos=tipos, tipo=tipo, so_nao_lidas=so_nao_lidas,
                               n_nao_lidas=n_nao_lidas, limite=limite, tem_mais=len(itens) >= limite)

    @app.route("/atividades/<atividade_id>/abrir")
    def atividade_abrir(atividade_id):
        a = atividades_feed.get(atividade_id)
        if not a:
            flash("Atividade não encontrada.", "warning")
            return redirect(url_for("atividades_tela"))
        try:
            atividades.marcar_lidas([a["id"]])
        except Exception:
            log.exception("atividades: falha ao marcar lida")
        return redirect(a["url"] or url_for("atividades_tela"))

    @app.route("/atividades/lidas", methods=["POST"])
    def atividades_marcar_lidas():
        ids = [i for i in request.form.getlist("id") if atividades_feed.db._uuid_or_none(i)]
        try:
            atividades.marcar_lidas(ids or None)
        except Exception:
            log.exception("atividades: falha ao marcar lidas")
            flash("Não foi possível marcar como lidas.", "danger")
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify({"ok": True})
        return _voltar(url_for("atividades_tela"))
