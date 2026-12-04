"""
webapp/usuarios_routes.py — Ajustes → Usuários e permissões (só Administrador).

  /usuarios                 lista + limite do plano
  /usuarios/novo            criar (cria também no Supabase Auth)
  /usuarios/<id>            editar perfil, áreas (caixinhas), profissional ligado
  /usuarios/<id>/ativo      desativar / reativar (POST)
  /usuarios/<id>/senha      redefinir senha (POST)

A trava "só admin" vem de permissoes.py (prefixo "usuario" → área de administrador).
"""

from flask import abort, flash, redirect, render_template, request, session, url_for

import config
from . import equipe_db, planos, usuarios_db
from .permissoes import AREAS, PERFIS


def register_usuarios_routes(app):

    def _quem():
        return (session.get("usuario") or {}).get("id")

    def _link_upgrade():
        return planos.link_mais_usuarios(config.CLINICA.get("nome") or "")

    @app.route("/usuarios")
    def usuarios():
        lista = usuarios_db.listar()
        return render_template("usuarios.html", usuarios=lista, lim=usuarios_db.situacao_limite(),
                               link_upgrade=_link_upgrade(), eu=str(_quem() or ""))

    def _form(u, form):
        return render_template("usuarios_form.html", u=u, form=form, perfis=PERFIS, areas=AREAS,
                               equipe=equipe_db.listar(), lim=usuarios_db.situacao_limite(),
                               link_upgrade=_link_upgrade(), senha_min=usuarios_db.SENHA_MIN,
                               eu=str(_quem() or ""))

    def _form_post():
        f = request.form.to_dict()
        f["perfis"] = request.form.getlist("perfis")
        f["areas"] = [a["chave"] for a in AREAS if request.form.get(f"area_{a['chave']}") == "1"]
        f.pop("senha", None)
        return f

    @app.route("/usuarios/novo", methods=["GET", "POST"])
    def usuarios_novo():
        lim = usuarios_db.situacao_limite()
        if request.method == "POST":
            try:
                usuarios_db.criar(request.form)
                flash(f"Usuário {request.form.get('username', '').strip().lower()} criado. "
                      "Ele já pode entrar com esse usuário e a senha inicial.", "success")
                return redirect(url_for("usuarios"))
            except ValueError as e:
                flash(str(e), "warning")
            except Exception as e:
                app.logger.exception("usuarios: falha ao criar")
                flash(f"Não foi possível criar o usuário: {e}", "danger")
            return _form(None, _form_post())
        if lim["atingido"]:
            flash(f"Seu plano ({lim['plano']}) permite até {lim['limite']} usuário(s) ativo(s).", "warning")
            return redirect(url_for("usuarios"))
        prof = equipe_db.get(request.args["profissional"]) if request.args.get("profissional") else None
        form = {"perfis": ["veterinario"], "areas": PERFIS["veterinario"]["areas"]}
        if prof:
            mapa = {"veterinario": "veterinario", "cirurgiao": "cirurgiao", "anestesista": "anestesista",
                    "recepcao": "recepcao", "auxiliar": "auxiliar", "tosador": "petshop"}
            form.update(nome=prof["name"], email=prof.get("email") or "", team_member_id=prof["id"],
                        perfis=[mapa[f] for f in prof.get("funcoes", []) if f in mapa] or ["veterinario"],
                        crmv=prof.get("crmv") or "", crmv_uf=prof.get("crmv_uf") or "")
        return _form(None, form)

    @app.route("/usuarios/<uid>", methods=["GET", "POST"])
    def usuarios_editar(uid):
        u = usuarios_db.get(uid)
        if not u:
            abort(404)
        if request.method == "POST":
            try:
                usuarios_db.atualizar(uid, request.form, _quem())
                flash("Usuário atualizado. As permissões já valem na próxima tela que ele abrir.", "success")
                return redirect(url_for("usuarios"))
            except ValueError as e:
                flash(str(e), "warning")
            except Exception as e:
                app.logger.exception("usuarios: falha ao salvar")
                flash(f"Não foi possível salvar: {e}", "danger")
            return _form(u, _form_post())
        prof_u = equipe_db.get(u["team_member_id"]) if u.get("team_member_id") else None
        form = {"nome": u.get("full_name") or "", "email": u.get("email") or "", "username": u["username"],
                "perfis": u["perfis"], "areas": u["areas"], "team_member_id": u["team_member_id"],
                "crmv": (prof_u or {}).get("crmv") or "", "crmv_uf": (prof_u or {}).get("crmv_uf") or "",
                "ajuste_fino": "1" if u["personalizado"] else ""}
        return _form(u, form)

    @app.route("/usuarios/<uid>/ativo", methods=["POST"])
    def usuarios_ativo(uid):
        ativo = request.form.get("ativo") == "1"
        try:
            usuarios_db.definir_ativo(uid, ativo, _quem())
            flash("Usuário reativado." if ativo else "Usuário desativado. Ele não consegue mais entrar.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        return redirect(url_for("usuarios"))

    @app.route("/usuarios/<uid>/senha", methods=["POST"])
    def usuarios_senha(uid):
        senha = request.form.get("senha_nova") or ""
        if senha != (request.form.get("senha_conf") or ""):
            flash("A confirmação da senha não confere.", "warning")
            return redirect(url_for("usuarios_editar", uid=uid))
        try:
            usuarios_db.redefinir_senha(uid, senha)
            flash("Senha redefinida. Passe a nova senha para a pessoa.", "success")
        except ValueError as e:
            flash(str(e), "warning")
            return redirect(url_for("usuarios_editar", uid=uid))
        except Exception as e:
            app.logger.exception("usuarios: falha ao redefinir senha")
            flash(f"Não foi possível redefinir a senha: {e}", "danger")
            return redirect(url_for("usuarios_editar", uid=uid))
        return redirect(url_for("usuarios"))
