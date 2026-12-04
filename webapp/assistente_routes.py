"""
webapp/assistente_routes.py — Tela do Assistente AtraVet (/assistente).

Só para a equipe logada (o before_request global de routes.py já exige login;
o endpoint não começa com 'portal_', então o portal do tutor não alcança).

  GET  /assistente            → tela (pergunta, sugestões, histórico)
  POST /assistente            → sem JavaScript: responde e mostra na própria tela
  POST /assistente/perguntar  → usado pela tela (fetch): devolve JSON
"""

import logging
import time

from flask import jsonify, redirect, render_template, request, session, url_for

from . import assistente, bot_relatorios

log = logging.getLogger(__name__)


def _usuario():
    return session.get("usuario") or {}


def _responder(pergunta):
    """Valida, checa limite, pergunta à IA e registra. Devolve (dict, http_status)."""
    usuario = _usuario()
    pergunta = (pergunta or "").strip()
    if not pergunta:
        return {"ok": False, "erro": "Escreva uma pergunta."}, 400
    if len(pergunta) > assistente.PERGUNTA_MAX:
        return {"ok": False, "erro": f"Pergunta muito longa (máximo {assistente.PERGUNTA_MAX} caracteres)."}, 400
    # Bot pré-programado: sem IA, sem chave e sem custo (decisão do dono).
    t0 = time.monotonic()
    try:
        r = bot_relatorios.responder(pergunta)
    except Exception:
        log.exception("bot de relatórios: falha")
        r = {"ok": False, "erro": "Não foi possível montar esse relatório agora. Tente de novo.", "ferramentas": []}
    ms = int((time.monotonic() - t0) * 1000)
    status = "ok" if r.get("ok") else "erro"
    hist_id = assistente.registrar(usuario, pergunta, r.get("resposta") if r.get("ok") else r.get("erro"),
                                   r.get("ferramentas"), status, uso=r.get("uso"), duracao_ms=ms)
    try:
        uso = assistente.uso_hoje(usuario.get("username"))
    except Exception:
        uso = None
    corpo = {
        "ok": bool(r.get("ok")),
        "id": hist_id,
        "pergunta": pergunta,
        "html": str(assistente.markdown_seguro(r["resposta"])) if r.get("ok") else "",
        "erro": r.get("erro") or "",
        "ferramentas": [{"rotulo": f["rotulo"], "icone": f.get("icone", "bi-database"),
                         "detalhe": f.get("detalhe", ""), "ok": f.get("ok", True)}
                        for f in r.get("ferramentas") or []],
        "segundos": round(ms / 1000, 1),
        "uso": uso,
    }
    return corpo, 200 if r.get("ok") else 502


def _contexto(resultado=None, pergunta=""):
    usuario = _usuario()
    hist, uso, erro_banco = [], None, False
    try:
        hist = assistente.historico(usuario.get("username"), limite=12)
        uso = assistente.uso_hoje(usuario.get("username"))
    except Exception:
        log.exception("assistente: falha ao carregar histórico")
        erro_banco = True
    return {
        "configurado": True,
        "sugestoes": bot_relatorios.sugestoes(),
        "historico": hist,
        "uso": uso,
        "erro_banco": erro_banco,
        "modelo": "bot",
        "ferramentas": [{"rotulo": assistente.FERRAMENTAS[t["name"]]["rotulo"],
                         "icone": assistente.FERRAMENTAS[t["name"]]["icone"]}
                        for t in assistente.ferramentas_disponiveis()],
        "resultado": resultado,
        "pergunta": pergunta,
        "pergunta_max": assistente.PERGUNTA_MAX,
    }


def register_assistente_routes(app):

    @app.route("/assistente", methods=["GET", "POST"])
    def assistente_tela():
        if not session.get("usuario"):          # redundante com o before_request global
            return redirect(url_for("login", next=request.path))
        if request.method == "POST":
            pergunta = request.form.get("pergunta") or ""
            corpo, _ = _responder(pergunta)
            return render_template("assistente.html", **_contexto(resultado=corpo, pergunta=pergunta))
        return render_template("assistente.html", **_contexto(pergunta=(request.args.get("q") or "")[:500]))

    @app.route("/assistente/perguntar", methods=["POST"])
    def assistente_perguntar():
        if not session.get("usuario"):
            return jsonify({"ok": False, "erro": "Sua sessão expirou. Entre novamente.", "sessao": True}), 401
        dados = request.get_json(silent=True) or request.form
        corpo, status = _responder(dados.get("pergunta"))
        return jsonify(corpo), status
