"""
webapp/calculadora_precos.py — Calculadora de proposta (uso interno da Atrator).

Só existe na base de demonstração (PLANO_DEMO=1) e só para Administrador. Monta o preço de
qualquer combinação ("só hotel", "essencial + hotel", "completa + hotel"…), acha a combinação
mais barata entre os pacotes e os módulos avulsos, e gera o texto da proposta.

A tabela de preços padrão vem de webapp/planos.py; o que for alterado na tela fica gravado em
public.app_settings (key 'precos_calculadora') — sem mexer no código.
"""

import copy
import logging

from flask import abort, flash, redirect, render_template, request, url_for

from . import db, planos
from .permissoes import eh_admin

log = logging.getLogger(__name__)

CHAVE = "precos_calculadora"

# atendimento: "dom" = domiciliar, "cli" = clínica (clínica cobre o domiciliar). Módulos: int, cir, hotel, pet.
PADRAO = {
    "pacotes": [
        {"id": "domiciliar", "nome": "Domiciliar", "preco": 197.00, "usuarios": 1, "atend": "dom", "mods": []},
        {"id": "essencial", "nome": "Clínica Essencial", "preco": 297.00, "usuarios": 3, "atend": "cli", "mods": []},
        {"id": "completa", "nome": "Clínica Completa", "preco": 359.99, "usuarios": 5, "atend": "cli", "mods": ["int", "cir"]},
        {"id": "cli_hotel", "nome": "Clínica + Hotel", "preco": 459.99, "usuarios": 5, "atend": "cli", "mods": ["int", "cir", "hotel"]},
        {"id": "cli_pet", "nome": "Clínica + Pet shop", "preco": 559.99, "usuarios": 5, "atend": "cli", "mods": ["int", "cir", "pet"]},
        {"id": "completo", "nome": "Completo", "preco": 659.99, "usuarios": 7, "atend": "cli", "mods": ["int", "cir", "hotel", "pet"]},
        # Anestesista volante: sozinho, roda várias clínicas (ficha anestésica, doses, clínicas atendidas).
        {"id": "anestesista", "nome": "Anestesista volante", "preco": 149.99, "usuarios": 1, "atend": "anest", "mods": []},
        # Sem clínica: plano completo sozinho (financeiro com contas a pagar e a receber, fornecedores).
        {"id": "so_hotel", "nome": "Só Hotel", "preco": 249.99, "usuarios": 3, "atend": "", "mods": ["hotel"]},
        {"id": "so_pet", "nome": "Só Pet shop", "preco": 299.99, "usuarios": 3, "atend": "", "mods": ["pet"]},
        {"id": "hotel_pet", "nome": "Hotel + Pet shop", "preco": 399.99, "usuarios": 5, "atend": "", "mods": ["hotel", "pet"]},
    ],
    "avulsos": {k: v for k, v in {
        "int": planos.MODULOS_AVULSOS.get("internamento", 79.90),
        "cir": planos.MODULOS_AVULSOS.get("cirurgia", 69.90),
        "hotel": planos.MODULOS_AVULSOS.get("hotel", 99.90),
        "pet": planos.MODULOS_AVULSOS.get("petshop", 199.90),
    }.items()},
    "usuario_extra": planos.USUARIO_EXTRA,
    "pacote_5_usuarios": planos.PACOTE_5_USUARIOS,
    "meses_pagos_anual": planos.MESES_PAGOS_NO_ANUAL,
    "implantacao": planos.IMPLANTACAO,
}

NOMES_MODULOS = {"int": "Internamento", "cir": "Bloco cirúrgico e ficha anestésica", "hotel": "Hotel", "pet": "Pet shop"}


def _num(v, padrao):
    try:
        n = float(str(v).replace("R$", "").replace(" ", "").replace(".", "").replace(",", ".")
                  if isinstance(v, str) and "," in v else v)
        return round(n, 2) if n >= 0 else padrao
    except (TypeError, ValueError):
        return padrao


def tabela():
    """Tabela padrão com o que foi alterado na tela por cima."""
    t = copy.deepcopy(PADRAO)
    try:
        from .aparencia import _init as _init_settings
        _init_settings()
        row = db._pg_fetchone("select value from public.app_settings where key = %s", (CHAVE,))
    except Exception:
        log.exception("calculadora: falha ao ler a tabela salva")
        row = None
    salvo = (row or {}).get("value") or {}
    precos = salvo.get("pacotes") or {}
    for p in t["pacotes"]:
        if p["id"] in precos:
            p["preco"] = _num(precos[p["id"]].get("preco"), p["preco"])
            p["usuarios"] = int(_num(precos[p["id"]].get("usuarios"), p["usuarios"]))
    for k in t["avulsos"]:
        if k in (salvo.get("avulsos") or {}):
            t["avulsos"][k] = _num(salvo["avulsos"][k], t["avulsos"][k])
    for k in ("usuario_extra", "pacote_5_usuarios", "implantacao"):
        if k in salvo:
            t[k] = _num(salvo[k], t[k])
    if "meses_pagos_anual" in salvo:
        t["meses_pagos_anual"] = int(_num(salvo["meses_pagos_anual"], t["meses_pagos_anual"])) or 10
    return t


def salvar(dados):
    """dados = JSON da tela: {pacotes: {id: {preco, usuarios}}, avulsos: {...}, usuario_extra, ...}."""
    base = PADRAO
    limpo = {"pacotes": {}, "avulsos": {}}
    for p in base["pacotes"]:
        d = (dados.get("pacotes") or {}).get(p["id"]) or {}
        limpo["pacotes"][p["id"]] = {"preco": _num(d.get("preco"), p["preco"]),
                                     "usuarios": int(_num(d.get("usuarios"), p["usuarios"]))}
    for k, v in base["avulsos"].items():
        limpo["avulsos"][k] = _num((dados.get("avulsos") or {}).get(k), v)
    for k in ("usuario_extra", "pacote_5_usuarios", "implantacao", "meses_pagos_anual"):
        limpo[k] = _num(dados.get(k), base[k])
    from .aparencia import _init as _init_settings
    _init_settings()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""insert into public.app_settings (key, value, updated_at) values (%s, %s, now())
                           on conflict (key) do update set value = excluded.value, updated_at = now()""",
                        (CHAVE, db.Json(limpo)))
        conn.commit()


def restaurar():
    from .aparencia import _init as _init_settings
    _init_settings()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.app_settings where key = %s", (CHAVE,))
        conn.commit()


def register_calculadora_routes(app):

    def _so_atrator():
        if not planos.modo_demo() or not eh_admin():
            abort(404)

    @app.route("/plano/calculadora")
    def plano_calculadora():
        _so_atrator()
        return render_template("plano_calculadora.html", t=tabela(), nomes_modulos=NOMES_MODULOS,
                               fundadores=planos.FUNDADORES_VAGAS)

    @app.route("/plano/calculadora/tabela", methods=["POST"])
    def plano_calculadora_tabela():
        _so_atrator()
        try:
            if request.form.get("restaurar") == "1":
                restaurar()
                flash("Tabela de preços voltou ao padrão.", "success")
            else:
                import json
                salvar(json.loads(request.form.get("tabela") or "{}"))
                flash("Tabela de preços salva.", "success")
        except Exception:
            log.exception("calculadora: falha ao salvar a tabela")
            flash("Não foi possível salvar a tabela.", "danger")
        return redirect(url_for("plano_calculadora"))
