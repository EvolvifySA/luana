"""
webapp/planos_routes.py — Plano da clínica: trava dos módulos, tela de upgrade e "Meu plano".

  * Tela de um módulo que não está no plano → tela de upgrade daquele módulo
    (no portal do tutor, volta para o início do portal).
  * /plano            Meu plano: o que está liberado e o que dá para liberar.
  * /plano/upgrade/X  Explica o módulo X e leva ao WhatsApp da Atrator.
  * /plano/ver        Só com PLANO_DEMO=1: "ver como plano X" nesta sessão.

A regra (plano → módulos) fica em webapp/planos.py.
"""

from flask import abort, flash, redirect, render_template, request, session, url_for

import config
from . import planos


def register_planos_routes(app):

    @app.context_processor
    def injetar_plano():
        atual = planos.plano_atual()
        mods = {m: planos.liberado(m) for m in planos.MODULOS}
        return {
            "mod": mods,
            "PLANO": {"chave": atual, "nome": planos.PLANOS_MODULOS[atual]["nome"],
                      # Base de demonstração: lista para o seletor "Ver como" do topo.
                      "lista": [(k, v["nome"]) for k, v in planos.PLANOS_MODULOS.items()] if planos.modo_demo() else [],
                      "contratado": planos.plano_contratado(),
                      "demo": planos.modo_demo(),
                      "vendo_outro": planos.modo_demo() and atual != planos.plano_contratado()},
            # nomes antigos usados nos templates
            "MODULO_HOTEL": mods["hotel"],
            "petshop_liberado": mods["petshop"],
        }

    @app.before_request
    def travar_modulos_do_plano():
        ep = request.endpoint or ""
        modulo = planos.modulo_do_endpoint(ep)
        if not modulo or planos.liberado(modulo):
            return None
        if ep.startswith("portal_"):
            return redirect(url_for("portal_inicio"))
        if request.method != "GET":
            flash(f"{planos.MODULOS[modulo]['nome']} não está no seu plano.", "warning")
        return redirect(url_for("plano_upgrade", modulo=modulo))

    def _link(texto):
        return planos.link_whatsapp(texto)

    @app.route("/plano")
    def meu_plano():
        atual = planos.plano_atual()
        lista = planos.resumo_planos()
        clinica = config.CLINICA.get("nome") or "minha clínica"
        for p in lista:
            p["link"] = _link(f"Olá! Sou da {clinica} e quero mudar para o plano {p['nome']} do {config.APP_MARCA}.")
        modulos = []
        for chave, m in planos.MODULOS.items():
            modulos.append(dict(m, chave=chave, liberado=planos.liberado(chave),
                                minimo=planos.plano_minimo(chave)["nome"]))
        return render_template("plano.html", atual=atual, nome_atual=planos.PLANOS_MODULOS[atual]["nome"],
                               contratado=planos.plano_contratado(), planos_lista=lista, modulos=modulos,
                               demo=planos.modo_demo())

    @app.route("/plano/upgrade/<modulo>")
    def plano_upgrade(modulo):
        m = planos.MODULOS.get(modulo)
        if not m:
            abort(404)
        if planos.liberado(modulo):
            return redirect(url_for("meu_plano"))
        minimo = planos.plano_minimo(modulo)
        clinica = config.CLINICA.get("nome") or "minha clínica"
        link = _link(f"Olá! Sou da {clinica} e quero liberar o módulo {m['nome']} no {config.APP_MARCA} "
                     f"(plano {minimo['nome']}).")
        return render_template("plano_upgrade.html", m=m, modulo=modulo, minimo=minimo, link=link,
                               demo=planos.modo_demo())

    @app.route("/plano/ver", methods=["POST"])
    def plano_ver():
        if not planos.modo_demo():
            abort(404)
        p = request.form.get("plano") or ""
        if p in planos.PLANOS_MODULOS and p != planos.plano_contratado():
            session["plano_ver"] = p
            flash(f"Agora você está vendo o sistema como o plano {planos.PLANOS_MODULOS[p]['nome']}. "
                  "Os módulos fora dele aparecem com cadeado.", "info")
        else:
            session.pop("plano_ver", None)
            flash(f"De volta ao plano contratado ({planos.PLANOS_MODULOS[planos.plano_contratado()]['nome']}).",
                  "success")
        destino = request.form.get("voltar") or ""
        return redirect(destino if destino.startswith("/") and not destino.startswith("//") else url_for("meu_plano"))
