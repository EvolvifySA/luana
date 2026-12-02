"""
webapp/aparencia_routes.py — Tela "Aparência" e entrega das imagens da marca.
"""

import logging
from io import BytesIO

from flask import abort, flash, redirect, render_template, request, send_file, url_for

import config
from . import aparencia

log = logging.getLogger(__name__)


def register_aparencia_routes(app):

    @app.context_processor
    def injetar_tema():
        tema = aparencia.get_tema()

        def url_marca(chave):
            v = tema["imagens"].get(chave)
            return url_for("marca_arquivo", chave=chave, v=v) if v else None

        return {"tema": tema, "url_marca": url_marca,
                "APP_MARCA": tema["nomes"]["nome_sistema"],
                # Marca da plataforma: telas de login/senha nunca são personalizadas.
                "PLATAFORMA": config.APP_MARCA,
                "NOME_CLINICA": tema["nomes"]["nome_clinica"]}

    @app.route("/marca/<chave>")
    def marca_arquivo(chave):
        """Pública (aparece no portal e no login). A URL leva a versão (?v=),
        então dá para deixar o navegador guardar em cache por muito tempo."""
        try:
            img = aparencia.get_imagem(chave)
        except Exception:
            log.exception("aparência: falha ao ler imagem")
            img = None
        if not img:
            abort(404)
        mime, dados = img
        resp = send_file(BytesIO(dados), mimetype=mime,
                         max_age=31536000 if request.args.get("v") else 300)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    @app.route("/aparencia", methods=["GET", "POST"])
    def config_aparencia():
        if request.method == "POST":
            try:
                if request.form.get("acao") == "restaurar":
                    aparencia.restaurar_padrao()
                    flash("Aparência voltou ao padrão.", "success")
                else:
                    aparencia.salvar_cores(request.form)
                    for chave in aparencia.IMAGENS:
                        if request.form.get(f"remover_{chave}") == "1":
                            aparencia.remover_imagem(chave)
                        arquivo = request.files.get(chave)
                        if arquivo and arquivo.filename:
                            aparencia.salvar_imagem(chave, arquivo)
                    flash("Aparência salva.", "success")
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                log.exception("aparência: falha ao salvar")
                flash("Não foi possível salvar a aparência agora.", "danger")
            return redirect(url_for("config_aparencia"))
        return render_template("aparencia.html", padrao=aparencia.PADRAO, imagens=aparencia.IMAGENS,
                               nomes_padrao=aparencia.NOMES_PADRAO, nome_max=aparencia.NOME_MAX)
