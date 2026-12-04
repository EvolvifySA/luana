"""
webapp/estoque_perdas_routes.py — Telas de Perdas e baixas + Inventário rápido.

Registro (webapp/__init__.py):
    from .estoque_perdas_routes import register_estoque_perdas_routes
    register_estoque_perdas_routes(app)

Estoque da clínica: endpoints "estoque_..." (área "estoque" em permissoes.py e
módulo "estoque" em planos.py, pelo prefixo). Pet shop: endpoints "petshop_..."
(área e módulo "petshop"; sem o módulo, petshop_routes.py leva ao upgrade).
"""

import logging

from flask import Response, flash, redirect, render_template, request, session, url_for

from . import estoque_perdas as EP, petshop_db as pdb

log = logging.getLogger(__name__)

SETORES = {
    "clinica": {
        "chave": "clinica", "modulo": "Estoque da clínica", "abas": "_clinica_abas.html",
        "ep_rel": "estoque_perdas", "ep_lancar": "estoque_perdas_lancar", "ep_vencido": "estoque_perdas_vencido",
        "ep_csv": "estoque_perdas_csv", "ep_print": "estoque_perdas_imprimir", "ep_inv": "estoque_inventario",
        "ep_produto": "estoque_item", "ep_lista": "estoque",
    },
    "petshop": {
        "chave": "petshop", "modulo": "Acesso Pet", "abas": "_petshop_abas.html",
        "ep_rel": "petshop_perdas", "ep_lancar": "petshop_perdas_lancar", "ep_vencido": "petshop_perdas_vencido",
        "ep_csv": "petshop_perdas_csv", "ep_print": "petshop_perdas_imprimir", "ep_inv": "petshop_inventario",
        "ep_produto": "petshop_produto", "ep_lista": "petshop_estoque",
    },
}


def _usuario():
    u = session.get("usuario") or {}
    return u.get("nome") or u.get("username") or ""


def register_estoque_perdas_routes(app):

    def _periodo():
        return EP.parse_periodo(request.args.get("de"), request.args.get("ate"))

    def _relatorio(S, imprimir=False):
        ini, fim = _periodo()
        try:
            rel = EP.relatorio(S["chave"], ini, fim)
            risco = EP.em_risco(S["chave"])
        except Exception:
            log.exception("perdas %s: falha no relatório", S["chave"])
            flash("Não foi possível carregar o relatório de perdas.", "danger")
            return redirect(url_for(S["ep_lista"]))
        return render_template("estoque_perdas_print.html" if imprimir else "estoque_perdas.html",
                               S=S, rel=rel, risco=risco, rapidos=EP.periodos_rapidos(),
                               de=ini.isoformat(), ate=fim.isoformat())

    def _lancar(S):
        form = {"produto": request.args.get("produto") or "", "motivo": request.args.get("motivo") or "",
                "quantidade": "", "obs": ""}
        if request.method == "POST":
            form = request.form.to_dict()
            try:
                r = EP.lancar_perda(form.get("produto"), S["chave"], form.get("motivo"), form.get("quantidade"),
                                    form.get("obs"), _usuario())
                flash(f"Perda lançada: {pdb.fmt_qtd(r['qtd'])} {r['unidade']} de {r['nome']}"
                      + (f" (R$ {pdb.fmt_brl(r['valor'])})" if r["valor"] is not None else "")
                      + f". Saldo agora: {pdb.fmt_qtd(r['saldo'])}.", "success")
                if form.get("outro") == "1":
                    return redirect(url_for(S["ep_lancar"]))
                return redirect(url_for(S["ep_rel"]))
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                log.exception("perdas %s: falha ao lançar", S["chave"])
                flash("Não foi possível lançar a perda.", "danger")
        try:
            produtos = EP.produtos_para_lancar(S["chave"])
        except Exception:
            log.exception("perdas %s: falha ao listar produtos", S["chave"])
            produtos = []
        return render_template("estoque_perdas_lancar.html", S=S, form=form, produtos=produtos,
                               motivos=[(k, EP.MOTIVOS[k]) for k in EP.LANCAVEIS])

    def _vencido(S, produto_id):
        try:
            r = EP.baixa_vencido(produto_id, S["chave"], _usuario())
            flash(f"Baixa de vencido: {pdb.fmt_qtd(r['qtd'])} {r['unidade']} de {r['nome']}"
                  + (f" (R$ {pdb.fmt_brl(r['valor'])})" if r["valor"] is not None else "") + ".", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("perdas %s: falha na baixa de vencido", S["chave"])
            flash("Não foi possível dar baixa.", "danger")
        destino = request.form.get("voltar") or ""
        if destino.startswith("/") and not destino.startswith("//"):
            return redirect(destino)
        return redirect(url_for(S["ep_rel"]) + "#risco")

    def _csv(S):
        ini, fim = _periodo()
        nome = f"perdas-{S['chave']}-{ini.strftime('%d-%m-%Y')}-a-{fim.strftime('%d-%m-%Y')}.csv"
        return Response(EP.csv_relatorio(S["chave"], ini, fim), mimetype="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{nome}"'})

    def _inventario(S):
        q = (request.args.get("q") or "").strip()
        categoria = request.args.get("categoria") or ""
        if request.method == "POST":
            contagens = {k[2:]: v for k, v in request.form.items() if k.startswith("c_") and v.strip()}
            try:
                feitos = EP.inventario(S["chave"], contagens, _usuario())
                if feitos:
                    perdas = [f for f in feitos if f["dif"] < 0]
                    sobras = [f for f in feitos if f["dif"] > 0]
                    vp = sum((f["valor"] or 0) for f in perdas)
                    vs = sum((f["valor"] or 0) for f in sobras)
                    flash(f"Inventário lançado: {len(feitos)} item(ns) ajustado(s). "
                          f"Perdas: {len(perdas)} (R$ {pdb.fmt_brl(vp)}); sobras: {len(sobras)} (R$ {pdb.fmt_brl(vs)}).",
                          "success")
                else:
                    flash("Nenhuma diferença: a contagem bate com o sistema.", "info")
                return redirect(url_for(S["ep_inv"], q=q or None, categoria=categoria or None))
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                log.exception("perdas %s: falha no inventário", S["chave"])
                flash("Não foi possível lançar o inventário.", "danger")
        try:
            produtos = pdb.listar_produtos(q, categoria, setor=S["chave"])
        except Exception:
            log.exception("perdas %s: falha ao listar produtos", S["chave"])
            produtos = []
        return render_template("estoque_perdas_inventario.html", S=S, produtos=produtos, q=q, categoria=categoria,
                               categorias=pdb.SETORES[S["chave"]])

    # ─── Estoque da clínica ───────────────────────────────────────────────────
    C, P = SETORES["clinica"], SETORES["petshop"]

    @app.route("/estoque/perdas")
    def estoque_perdas():
        return _relatorio(C)

    @app.route("/estoque/perdas/imprimir")
    def estoque_perdas_imprimir():
        return _relatorio(C, imprimir=True)

    @app.route("/estoque/perdas/csv")
    def estoque_perdas_csv():
        return _csv(C)

    @app.route("/estoque/perdas/lancar", methods=["GET", "POST"])
    def estoque_perdas_lancar():
        return _lancar(C)

    @app.route("/estoque/perdas/vencido/<produto_id>", methods=["POST"])
    def estoque_perdas_vencido(produto_id):
        return _vencido(C, produto_id)

    @app.route("/estoque/inventario", methods=["GET", "POST"])
    def estoque_inventario():
        return _inventario(C)

    # ─── Pet shop (Acesso Pet) ────────────────────────────────────────────────
    @app.route("/acesso-pet/perdas")
    def petshop_perdas():
        return _relatorio(P)

    @app.route("/acesso-pet/perdas/imprimir")
    def petshop_perdas_imprimir():
        return _relatorio(P, imprimir=True)

    @app.route("/acesso-pet/perdas/csv")
    def petshop_perdas_csv():
        return _csv(P)

    @app.route("/acesso-pet/perdas/lancar", methods=["GET", "POST"])
    def petshop_perdas_lancar():
        return _lancar(P)

    @app.route("/acesso-pet/perdas/vencido/<produto_id>", methods=["POST"])
    def petshop_perdas_vencido(produto_id):
        return _vencido(P, produto_id)

    @app.route("/acesso-pet/inventario", methods=["GET", "POST"])
    def petshop_inventario():
        return _inventario(P)
