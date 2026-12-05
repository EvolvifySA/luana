"""
webapp/pwa.py — Deixa o AtraVet instalável como app (PWA) e pronto para a Play Store.

  * /manifest.webmanifest           app da equipe (abre no login / painel)
  * /manifest.webmanifest?app=portal  app do tutor (abre no Portal do tutor)
  * /sw.js                          service worker (tela "sem internet" e cache dos arquivos fixos)
  * /.well-known/assetlinks.json    prova para o Android de que o app da Play Store é deste site
                                    (ANDROID_PACKAGE e ANDROID_SHA256 no .env — ver docs/app-android.md)
Tudo público (não precisa de login).
"""

import json
import os

from flask import Response, current_app, request, send_from_directory, url_for

import config


def _nome():
    try:
        from .aparencia import nome_clinica
        return nome_clinica() or config.APP_MARCA
    except Exception:
        return getattr(config, "APP_MARCA", "AtraVet")


def register_pwa_routes(app):

    @app.route("/manifest.webmanifest")
    def pwa_manifest():
        portal = request.args.get("app") == "portal"
        nome = _nome()
        icones = [{"src": url_for("static", filename=f"pwa/icone-{t}.png"), "sizes": f"{t}x{t}", "type": "image/png",
                   "purpose": "any"} for t in (192, 512)]
        icones += [{"src": url_for("static", filename=f"pwa/icone-{t}-maskable.png"), "sizes": f"{t}x{t}",
                    "type": "image/png", "purpose": "maskable"} for t in (192, 512)]
        m = {
            "id": "/portal" if portal else "/",
            "name": f"{nome} · Portal do Tutor" if portal else f"{config.APP_MARCA} · {nome}",
            "short_name": "Meu pet" if portal else config.APP_MARCA,
            "description": "Vacinas, exames e agendamentos do seu pet." if portal else
                           "Gestão veterinária: agenda, prontuário, internamento, anestesia, hotel e pet shop.",
            "start_url": url_for("portal_inicio") if portal else "/?origem=app",
            "scope": "/",
            "display": "standalone",
            "orientation": "portrait-primary",
            "background_color": "#0b0c0e",
            "theme_color": "#0b0c0e",
            "lang": "pt-BR",
            "categories": ["medical", "business", "productivity"],
            "icons": icones,
        }
        return Response(json.dumps(m, ensure_ascii=False), mimetype="application/manifest+json",
                         headers={"Cache-Control": "public, max-age=3600"})

    @app.route("/sw.js")
    def pwa_sw():
        r = send_from_directory(os.path.join(current_app.static_folder, "pwa"), "sw.js", mimetype="application/javascript")
        r.headers["Service-Worker-Allowed"] = "/"
        r.headers["Cache-Control"] = "no-cache"
        return r

    @app.route("/.well-known/assetlinks.json")
    def pwa_assetlinks():
        pacote = (os.environ.get("ANDROID_PACKAGE") or "").strip()
        digitais = [d.strip() for d in (os.environ.get("ANDROID_SHA256") or "").split(",") if d.strip()]
        dados = []
        if pacote and digitais:
            dados = [{"relation": ["delegate_permission/common.handle_all_urls"],
                      "target": {"namespace": "android_app", "package_name": pacote,
                                 "sha256_cert_fingerprints": digitais}}]
        return Response(json.dumps(dados), mimetype="application/json")
