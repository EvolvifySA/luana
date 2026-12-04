"""
webapp/equipe_routes.py — Recepção → Equipe (profissionais da clínica).

  /equipe                   lista com busca e filtro por função
  /equipe/novo              cadastrar
  /equipe/<id>              editar
  /equipe/<id>/ativo        desativar / reativar (POST)
  /equipe/lista.json        [{id, nome, crmv, funcoes, rotulo}] — ?funcao=anestesista (ou várias: a,b)

Também registra no Jinja a função `profissionais(funcoes)`, usada pela macro de _profissional.html.
"""

from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for

from . import equipe_db


def _profissionais_para_template(funcoes=None):
    """Lista para a macro (cache por request; nunca derruba a página)."""
    chave = ",".join(funcoes) if isinstance(funcoes, (list, tuple)) else (funcoes or "")
    cache = g.setdefault("_equipe_escolha", {})
    if chave not in cache:
        try:
            cache[chave] = equipe_db.para_escolha(funcoes)
        except Exception:
            cache[chave] = []
    return cache[chave]


def register_equipe_routes(app):
    app.jinja_env.globals["profissionais"] = _profissionais_para_template
    app.jinja_env.globals["FUNCOES_EQUIPE"] = equipe_db.FUNCOES

    @app.route("/equipe")
    def equipe():
        q = (request.args.get("q") or "").strip()
        funcao = request.args.get("funcao") or ""
        if funcao not in equipe_db.NOME_FUNCAO:
            funcao = ""
        inativos = request.args.get("inativos") == "1"
        pessoas = equipe_db.listar(q=q, funcao=funcao, inativos=inativos)
        return render_template("equipe.html", pessoas=pessoas, q=q, funcao=funcao, inativos=inativos,
                               funcoes=equipe_db.FUNCOES, icones=equipe_db.ICONE_FUNCAO,
                               contagem=equipe_db.contagem_por_funcao())

    def _form(pessoa, form):
        return render_template("equipe_form.html", pessoa=pessoa, form=form, funcoes=equipe_db.FUNCOES,
                               ufs=equipe_db.UFS, crmv_funcoes=sorted(equipe_db.FUNCOES_CRMV))

    @app.route("/equipe/novo", methods=["GET", "POST"])
    def equipe_novo():
        if request.method == "POST":
            try:
                equipe_db.salvar(request.form)
                flash(f"{request.form.get('nome', '').strip()} entrou na equipe.", "success")
                return redirect(url_for("equipe"))
            except ValueError as e:
                flash(str(e), "warning")
            f = request.form.to_dict()
            f["funcoes"] = request.form.getlist("funcoes")
            return _form(None, f)
        pre = request.args.get("funcao")
        return _form(None, {"funcoes": [pre] if pre in equipe_db.NOME_FUNCAO else [], "crmv_uf": "PB",
                            "ativo": "1"})

    @app.route("/equipe/<pid>", methods=["GET", "POST"])
    def equipe_editar(pid):
        pessoa = equipe_db.get(pid)
        if not pessoa:
            abort(404)
        if request.method == "POST":
            try:
                equipe_db.salvar(request.form, pid)
                flash("Cadastro atualizado.", "success")
                return redirect(url_for("equipe"))
            except ValueError as e:
                flash(str(e), "warning")
            f = request.form.to_dict()
            f["funcoes"] = request.form.getlist("funcoes")
            return _form(pessoa, f)
        f = {"nome": pessoa["name"], "funcoes": pessoa["funcoes"], "crmv": pessoa.get("crmv") or "",
             "crmv_uf": pessoa.get("crmv_uf") or "", "especialidade": pessoa.get("specialty") or "",
             "celular": pessoa.get("phone") or "", "email": pessoa.get("email") or "",
             "observacao": pessoa.get("notes") or "", "ativo": "1" if pessoa["active"] else "0"}
        return _form(pessoa, f)

    @app.route("/equipe/<pid>/ativo", methods=["POST"])
    def equipe_ativo(pid):
        pessoa = equipe_db.get(pid)
        if not pessoa:
            abort(404)
        ativo = request.form.get("ativo") == "1"
        equipe_db.definir_ativo(pid, ativo)
        flash(f"{pessoa['name']} {'reativado(a)' if ativo else 'desativado(a)'}.", "success")
        voltar = request.form.get("voltar") or ""
        return redirect(voltar if voltar.startswith("/") and not voltar.startswith("//") else url_for("equipe"))

    @app.route("/equipe/lista.json")
    def equipe_lista_json():
        funcoes = [f for f in (request.args.get("funcao") or "").split(",") if f]
        return jsonify(equipe_db.para_escolha(funcoes))
