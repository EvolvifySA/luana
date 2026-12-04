"""
webapp/comissoes_routes.py — Administração → Comissões.

  /comissoes                       relatório do mês (ou período livre): cartões, tabela por profissional
  /comissoes?membro=<id>           extrato item a item de um profissional
  /comissoes/csv                   exportar (mesmos filtros)
  /comissoes/imprimir              versão para imprimir / salvar em PDF
  /comissoes/fechar (POST)         lança a comissão do mês no Contas a pagar (uma vez por mês)
  /comissoes/regras                regras de cada profissional
  /comissoes/regras/<id>           editar a regra
  /minha-comissao                  o profissional ligado ao login vê só o próprio extrato
  /minha-comissao/imprimir
  /acesso-pet/banho-e-tosa/<id>/profissional (POST)   quem fez o banho/tosa (área Pet shop)

Permissões (webapp/permissoes.py): "comiss*" → Financeiro; "minha_comissao*" livre para quem
está logado (e só mostra o profissional ligado ao próprio login).
"""

import logging

from flask import Response, abort, flash, g, redirect, render_template, request, session, url_for

from . import comissoes_db as cdb

log = logging.getLogger(__name__)


def _usuario():
    u = session.get("usuario") or {}
    return u.get("nome") or u.get("username") or ""


def _periodo():
    return cdb.periodo(request.args.get("mes") or "", request.args.get("ini") or "", request.args.get("fim") or "")


def _filtros(info, **extra):
    """Parâmetros de URL que mantêm o período escolhido."""
    d = {"ini": info["ini"], "fim": info["fim"]} if info.get("livre") else {"mes": info["mes"]}
    d.update({k: v for k, v in extra.items() if v})
    return d


def register_comissoes_routes(app):
    app.jinja_env.globals["COMISSAO_TIPOS"] = cdb.TIPOS

    def tem_minha_comissao():
        """Para o menu do usuário: o login está ligado a um profissional da Equipe?"""
        if "_minha_comissao" not in g:
            try:
                g._minha_comissao = bool(cdb.membro_do_usuario((session.get("usuario") or {}).get("id")))
            except Exception:
                g._minha_comissao = False
        return g._minha_comissao

    app.jinja_env.globals["tem_minha_comissao"] = tem_minha_comissao

    @app.template_filter("reais")
    def _reais(v):
        return cdb.brl(v)

    # ─── Relatório ────────────────────────────────────────────────────────────
    @app.route("/comissoes")
    def comissoes():
        inicio, fim, info = _periodo()
        membro = request.args.get("membro") or None
        try:
            rel = cdb.calcular(inicio, fim)
        except Exception:
            log.exception("comissões: falha no cálculo")
            flash("Não foi possível calcular as comissões agora.", "danger")
            rel = {"profissionais": [], "total": 0, "total_base": 0, "total_recebido": 0, "total_receber": 0, "qtd_com_comissao": 0,
                   "maior": None, "fechados": 0, "sem_profissional": [], "sem_profissional_total": 0,
                   "sem_profissional_qtd": 0}
        sel = next((p for p in rel["profissionais"] if p["id"] == membro), None) if membro else None
        return render_template("comissoes.html", rel=rel, info=info, sel=sel, filtros=_filtros(info),
                               vencimento=cdb.vencimento_padrao(fim).isoformat(),
                               ver_sem=request.args.get("sem") == "1")

    @app.route("/comissoes/csv")
    def comissoes_csv():
        inicio, fim, info = _periodo()
        membro = request.args.get("membro") or None
        rel = cdb.calcular(inicio, fim, membro)
        nome = "comissoes-" + (info["mes"] if not info["livre"] else f"{info['ini']}-a-{info['fim']}")
        if membro and rel["profissionais"]:
            nome += "-" + "".join(c if c.isalnum() else "-" for c in cdb.sem_acento(rel["profissionais"][0]["nome"]))
        return Response(cdb.csv_extrato(rel, info), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{nome.strip("-")}.csv"'})

    def _impressao(rel, info, voltar, titulo):
        import config
        from datetime import datetime
        from .pdf_utils import pdf_context
        return render_template("comissoes_imprimir.html", **pdf_context(
            rel=rel, info=info, voltar=voltar, titulo=titulo, clinica=config.CLINICA,
            emitido=datetime.now().strftime("%d/%m/%Y %H:%M")))

    @app.route("/comissoes/imprimir")
    def comissoes_imprimir():
        inicio, fim, info = _periodo()
        membro = request.args.get("membro") or None
        rel = cdb.calcular(inicio, fim, membro)
        return _impressao(rel, info, url_for("comissoes", **_filtros(info, membro=membro)),
                          "Extrato de comissão" if membro else "Relatório de comissões")

    @app.route("/comissoes/fechar", methods=["POST"])
    def comissoes_fechar():
        inicio, fim, info = cdb.periodo(request.form.get("mes") or "")
        membro = request.form.get("membro") or ""
        ajuste = request.form.get("ajuste") == "1"
        try:
            valor, _ = cdb.fechar(membro, inicio, fim, info, usuario=_usuario(),
                                  vencimento=request.form.get("vencimento") or "", ajuste=ajuste)
            flash(("Diferença" if ajuste else "Comissão") + f" de R$ {cdb.brl(valor)} lançada no Contas a pagar.",
                  "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("comissões: falha ao fechar")
            flash("Não foi possível lançar no Contas a pagar.", "danger")
        return redirect(url_for("comissoes", mes=info["mes"], membro=membro or None))

    # ─── Regras ───────────────────────────────────────────────────────────────
    @app.route("/comissoes/regras")
    def comissoes_regras():
        from . import equipe_db
        pessoas = equipe_db.listar(inativos=request.args.get("inativos") == "1")
        rg = cdb.regras()
        for p in pessoas:
            p["regra"] = rg.get(p["id"])
            p["regra_txt"] = cdb.resumo_regra(p["regra"])
        return render_template("comissoes_regras.html", pessoas=pessoas,
                               inativos=request.args.get("inativos") == "1")

    @app.route("/comissoes/regras/<pid>", methods=["GET", "POST"])
    def comissoes_regra(pid):
        from . import equipe_db
        pessoa = equipe_db.get(pid)
        if not pessoa:
            abort(404)
        if request.method == "POST":
            try:
                cdb.salvar_regra(pid, request.form, _usuario())
                flash(f"Regra de comissão de {pessoa['name']} salva.", "success")
                voltar = request.form.get("voltar") or ""
                if voltar.startswith("/") and not voltar.startswith("//"):
                    return redirect(voltar)
                return redirect(url_for("comissoes_regras"))
            except ValueError as e:
                flash(str(e), "warning")
            form = request.form.to_dict()
        else:
            r = cdb.regra(pid)
            if r:
                form = {"ativo": "1" if r["ativo"] else "0", "modo": r["modo"],
                        "valor": cdb.num_txt(r["valor"]) if r["modo"] != "nenhum" else "",
                        "base": r["base"], "obs": r["obs"]}
                for t, v in r["tipos"].items():
                    form[f"modo_{t}"] = v["modo"]
                    form[f"valor_{t}"] = cdb.num_txt(v["valor"]) if v["modo"] != "nenhum" else ""
            else:
                form = {"ativo": "1", "modo": "pct", "valor": "", "base": "liquido"}
        return render_template("comissoes_regra.html", pessoa=pessoa, form=form, tipos=cdb.TIPOS,
                               regra=cdb.regra(pid), voltar=request.values.get("voltar") or "")

    # ─── Minha comissão (o próprio profissional) ──────────────────────────────
    def _minha():
        membro = cdb.membro_do_usuario((session.get("usuario") or {}).get("id"))
        if not membro:
            return None, None, None, None
        inicio, fim, info = _periodo()
        rel = cdb.calcular(inicio, fim, membro)
        p = next((x for x in rel["profissionais"] if x["id"] == membro), None)
        return rel, p, info, membro

    @app.route("/minha-comissao")
    def minha_comissao():
        rel, p, info, membro = _minha()
        if not membro:
            return render_template("comissoes_minha.html", p=None, info=None, filtros={})
        return render_template("comissoes_minha.html", p=p, info=info, filtros=_filtros(info))

    @app.route("/minha-comissao/imprimir")
    def minha_comissao_imprimir():
        rel, p, info, membro = _minha()
        if not membro:
            return redirect(url_for("minha_comissao"))
        rel["sem_profissional"] = []
        return _impressao(rel, info, url_for("minha_comissao", **_filtros(info)), "Minha comissão")

    # ─── Banho e tosa: quem fez ───────────────────────────────────────────────
    @app.route("/acesso-pet/banho-e-tosa/<servico_id>/profissional", methods=["POST"], endpoint="petshop_servico_profissional")
    def petshop_servico_profissional(servico_id):
        try:
            cdb.definir_profissional_banho(servico_id, request.form.get("membro") or "")
            flash("Profissional do banho e tosa salvo.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("banho e tosa: falha ao salvar o profissional")
            flash("Não foi possível salvar o profissional.", "danger")
        voltar = request.form.get("voltar") or ""
        if voltar.startswith("/") and not voltar.startswith("//"):
            return redirect(voltar)
        return redirect(url_for("petshop_servicos"))
