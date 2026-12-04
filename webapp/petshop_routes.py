"""
webapp/petshop_routes.py — Telas do Acesso Pet (módulo do upgrade).

Sem o módulo liberado (planos.liberado("petshop")), o item "Acesso Pet" continua
no menu, com cadeado, e qualquer rota do módulo leva à tela de upgrade.
"""

import logging
from datetime import date, timedelta

from flask import flash, redirect, render_template, request, session, url_for

import config
from . import planos
from . import db, petshop_db as pdb

log = logging.getLogger(__name__)


def _usuario():
    u = session.get("usuario") or {}
    return u.get("nome") or u.get("username") or ""


def _voltar(padrao):
    destino = request.form.get("voltar") or ""
    return redirect(destino if destino.startswith("/") and not destino.startswith("//") else padrao)


# Os dois estoques usam as mesmas telas; muda o setor, os textos e as rotas.
SETOR_PETSHOP = {
    "chave": "petshop", "modulo": "Acesso Pet", "abas": "_petshop_abas.html",
    "sub_lista": "Medicamentos, vacinas, shampoos, rações e tudo o que o pet shop tem",
    "sub_novo": "Medicamento, vacina, shampoo, ração, acessório…",
    "exemplo_nome": "ex.: Shampoo neutro 500ml, Vermífugo 10kg, Vacina V10…",
    "ep_lista": "petshop_estoque", "ep_produto": "petshop_produto", "ep_novo": "petshop_produto_novo",
    "ep_mov": "petshop_movimentar", "ep_arquivar": "petshop_arquivar",
    "categorias": pdb.CATEGORIAS, "resumo": False,
}
SETOR_CLINICA = {
    "chave": "clinica", "modulo": "Estoque da clínica", "abas": "_clinica_abas.html",
    "sub_lista": "Vacinas, medicamentos, material hospitalar e produtos para pets, com validade e lote",
    "sub_novo": "Vacina, medicamento, material hospitalar, produto para pet…",
    "exemplo_nome": "ex.: Vacina V10, Seringa 3ml, Dipirona gotas, Coleira antipulgas…",
    "ep_lista": "estoque", "ep_produto": "estoque_item", "ep_novo": "estoque_item_novo",
    "ep_mov": "estoque_movimentar", "ep_arquivar": "estoque_arquivar",
    "categorias": pdb.CATEGORIAS_CLINICA, "resumo": True,
}


def register_petshop_routes(app, periodo_vendas):

    app.jinja_env.filters["qtd"] = pdb.fmt_qtd
    app.jinja_env.filters["brl"] = pdb.fmt_brl

    @app.context_processor
    def injetar_petshop():
        return {"petshop_liberado": planos.liberado("petshop")}

    @app.before_request
    def travar_petshop():
        ep = request.endpoint or ""
        if not ep.startswith("petshop_") or ep == "petshop_upgrade":
            return
        if not planos.liberado("petshop"):
            return redirect(url_for("petshop_upgrade"))

    def _ctx(S=SETOR_PETSHOP):
        return {"categorias": S["categorias"], "unidades": pdb.UNIDADES, "tipos_mov": pdb.TIPOS_MOV, "S": S}

    # ─── Telas de estoque (as mesmas para pet shop e clínica) ─────────────────
    def _tela_estoque(S):
        q = (request.args.get("q") or "").strip()
        categoria = request.args.get("categoria") or ""
        filtro = request.args.get("filtro") or ""
        try:
            produtos = pdb.listar_produtos(q, categoria, filtro, setor=S["chave"])
            contagem = pdb.contagem_categorias(S["chave"])
            resumo = pdb.resumo_estoque(S["chave"]) if S["resumo"] else None
        except Exception:
            log.exception("estoque %s: falha ao listar", S["chave"])
            flash("Não foi possível carregar o estoque.", "danger")
            return redirect(url_for("dashboard"))
        return render_template("petshop_estoque.html", produtos=produtos, contagem=contagem, resumo=resumo,
                               q=q, categoria=categoria, filtro=filtro, **_ctx(S))

    def _tela_novo(S):
        padrao = S["categorias"][0][0]
        form = {"categoria": request.args.get("categoria") or padrao, "unidade": "un"}
        if request.method == "POST":
            form = request.form.to_dict()
            try:
                novo = pdb.criar_produto(request.form, _usuario(), setor=S["chave"])
                flash(f"“{form.get('nome', '').strip()}” cadastrado.", "success")
                if request.form.get("outro") == "1":
                    return redirect(url_for(S["ep_novo"], categoria=form.get("categoria")))
                return redirect(url_for(S["ep_produto"], produto_id=novo))
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                log.exception("estoque %s: falha ao criar produto", S["chave"])
                flash("Não foi possível salvar o produto.", "danger")
        return render_template("petshop_produto.html", produto=None, form=form, movimentos=[], **_ctx(S))

    def _tela_produto(S, produto_id):
        produto = pdb.get_produto(produto_id, S["chave"])
        if not produto:
            flash("Produto não encontrado.", "warning")
            return redirect(url_for(S["ep_lista"]))
        form = {"nome": produto["nome"], "categoria": produto["categoria"], "marca": produto["marca"],
                "unidade": produto["unidade"], "minimo": produto["minimo_txt"],
                "custo": produto["custo_txt"], "preco": produto["preco_txt"],
                "validade": produto["validade_iso"], "lote": produto["lote"],
                "fornecedor": produto["fornecedor"], "codigo": produto["codigo"], "obs": produto["obs"]}
        if request.method == "POST":
            form = request.form.to_dict()
            try:
                pdb.atualizar_produto(produto_id, request.form, S["chave"])
                flash("Produto atualizado.", "success")
                return redirect(url_for(S["ep_produto"], produto_id=produto_id))
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                log.exception("estoque %s: falha ao atualizar produto", S["chave"])
                flash("Não foi possível salvar o produto.", "danger")
        return render_template("petshop_produto.html", produto=produto, form=form,
                               movimentos=pdb.movimentos_produto(produto_id), **_ctx(S))

    def _acao_movimentar(S, produto_id):
        try:
            if not pdb.get_produto(produto_id, S["chave"]):
                raise ValueError("Produto não encontrado.")
            tipo = request.form.get("tipo")
            novo = pdb.movimentar(produto_id, tipo, request.form.get("quantidade"),
                                  request.form.get("preco"), request.form.get("obs"), _usuario())
            flash(f"Movimentação registrada ({pdb.TIPOS_MOV[tipo][0].lower()}). "
                  f"Saldo agora: {pdb.fmt_qtd(novo)}.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("estoque %s: falha ao movimentar", S["chave"])
            flash("Não foi possível registrar a movimentação.", "danger")
        return _voltar(url_for(S["ep_produto"], produto_id=produto_id))

    def _acao_arquivar(S, produto_id):
        try:
            if pdb.get_produto(produto_id, S["chave"]):
                pdb.arquivar_produto(produto_id)
                flash("Produto removido do estoque. O histórico foi mantido.", "success")
        except Exception:
            log.exception("estoque %s: falha ao arquivar", S["chave"])
            flash("Não foi possível remover o produto.", "danger")
        return redirect(url_for(S["ep_lista"]))

    # ─── Estoque da clínica (liberado para todos, sem upgrade) ────────────────
    @app.route("/estoque")
    def estoque():
        return _tela_estoque(SETOR_CLINICA)

    @app.route("/estoque/novo", methods=["GET", "POST"])
    def estoque_item_novo():
        return _tela_novo(SETOR_CLINICA)

    @app.route("/estoque/<produto_id>", methods=["GET", "POST"])
    def estoque_item(produto_id):
        return _tela_produto(SETOR_CLINICA, produto_id)

    @app.route("/estoque/<produto_id>/movimentar", methods=["POST"])
    def estoque_movimentar(produto_id):
        return _acao_movimentar(SETOR_CLINICA, produto_id)

    @app.route("/estoque/<produto_id>/arquivar", methods=["POST"])
    def estoque_arquivar(produto_id):
        return _acao_arquivar(SETOR_CLINICA, produto_id)

    # ─── Upgrade (tela que aparece sem o módulo) ──────────────────────────────
    @app.route("/acesso-pet/upgrade")
    def petshop_upgrade():
        if planos.liberado("petshop"):
            return redirect(url_for("petshop_painel"))
        return redirect(url_for("plano_upgrade", modulo="petshop"))

    # ─── Painel ───────────────────────────────────────────────────────────────
    @app.route("/acesso-pet")
    def petshop_painel():
        try:
            d = pdb.painel()
        except Exception:
            log.exception("petshop: falha ao carregar o painel")
            flash("Não foi possível carregar o Acesso Pet agora.", "danger")
            return redirect(url_for("dashboard"))
        return render_template("petshop_painel.html", d=d, **_vagas_ctx(), **_ctx())

    def _vagas_ctx(dias=7):
        """Vagas de hoje e dos próximos dias + pedidos do portal (não derruba a tela se falhar)."""
        try:
            return {"vagas": pdb.vagas_periodo(dias=dias), "pendentes": pdb.pedidos_pendentes(),
                    "cfg_banho": pdb.config_banho()}
        except Exception:
            log.exception("petshop: falha ao calcular as vagas")
            return {"vagas": [], "pendentes": [], "cfg_banho": None}

    # ─── Estoque ──────────────────────────────────────────────────────────────
    @app.route("/acesso-pet/estoque")
    def petshop_estoque():
        return _tela_estoque(SETOR_PETSHOP)

    @app.route("/acesso-pet/produtos/novo", methods=["GET", "POST"])
    def petshop_produto_novo():
        return _tela_novo(SETOR_PETSHOP)

    @app.route("/acesso-pet/produtos/<produto_id>", methods=["GET", "POST"])
    def petshop_produto(produto_id):
        return _tela_produto(SETOR_PETSHOP, produto_id)

    @app.route("/acesso-pet/produtos/<produto_id>/movimentar", methods=["POST"])
    def petshop_movimentar(produto_id):
        return _acao_movimentar(SETOR_PETSHOP, produto_id)

    @app.route("/acesso-pet/produtos/<produto_id>/arquivar", methods=["POST"])
    def petshop_arquivar(produto_id):
        return _acao_arquivar(SETOR_PETSHOP, produto_id)

    # ─── Loja (caixa e vendas) ────────────────────────────────────────────────
    @app.route("/acesso-pet/loja", methods=["GET", "POST"])
    def petshop_loja():
        """Tela de caixa: monta o carrinho e finaliza a venda."""
        if request.method == "POST":
            itens = list(zip(request.form.getlist("item_id"), request.form.getlist("item_qtd"),
                             request.form.getlist("item_preco")))
            try:
                venda_id = pdb.registrar_venda(
                    itens, request.form.get("desconto"), request.form.get("forma"),
                    request.form.get("cliente"), request.form.get("telefone"), "",
                    request.form.get("obs"), _usuario())
                flash("Venda registrada e estoque atualizado.", "success")
                return redirect(url_for("petshop_venda", venda_id=venda_id, nova=1))
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                log.exception("petshop: falha ao registrar venda")
                flash("Não foi possível registrar a venda.", "danger")
            return redirect(url_for("petshop_loja"))
        try:
            catalogo = pdb.produtos_para_venda()
        except Exception:
            log.exception("petshop: falha ao abrir a loja")
            flash("Não foi possível abrir a loja agora.", "danger")
            return redirect(url_for("petshop_painel"))
        return render_template("petshop_loja.html", catalogo=catalogo, formas=pdb.FORMAS_PAGAMENTO,
                               categorias=pdb.CATEGORIAS)

    @app.route("/acesso-pet/vendas")
    def petshop_vendas():
        inicio, fim, filtro = periodo_vendas()
        try:
            d = pdb.vendas_periodo(inicio, fim)
        except Exception:
            log.exception("petshop: falha ao listar vendas")
            flash("Não foi possível carregar as vendas.", "danger")
            return redirect(url_for("petshop_painel"))
        return render_template("petshop_vendas.html", d=d, filtro=filtro)

    @app.route("/acesso-pet/vendas/<venda_id>")
    def petshop_venda(venda_id):
        venda = pdb.get_venda(venda_id)
        if not venda:
            flash("Venda não encontrada.", "warning")
            return redirect(url_for("petshop_vendas"))
        return render_template("petshop_venda.html", v=venda, nova=request.args.get("nova") == "1")

    @app.route("/acesso-pet/vendas/<venda_id>/cancelar", methods=["POST"])
    def petshop_venda_cancelar(venda_id):
        try:
            pdb.cancelar_venda(venda_id, _usuario())
            flash("Venda cancelada. Os itens voltaram para o estoque.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("petshop: falha ao cancelar venda")
            flash("Não foi possível cancelar a venda.", "danger")
        return redirect(url_for("petshop_venda", venda_id=venda_id))

    # ─── Dados de exemplo ─────────────────────────────────────────────────────
    @app.route("/acesso-pet/exemplos", methods=["POST"])
    def petshop_exemplos():
        try:
            if request.form.get("acao") == "apagar":
                pdb.apagar_exemplos()
                flash("Exemplos apagados. Agora é só cadastrar o seu estoque.", "success")
            elif pdb.criar_exemplos(_usuario() or "Exemplo"):
                flash("Exemplos carregados. Eles aparecem com a etiqueta “exemplo” e saem com um clique.", "success")
            else:
                flash("Os exemplos já estão carregados.", "info")
        except Exception:
            log.exception("petshop: falha nos exemplos")
            flash("Não foi possível mexer nos exemplos agora.", "danger")
        return redirect(url_for("petshop_painel"))

    # ─── Banho e tosa ─────────────────────────────────────────────────────────
    @app.route("/acesso-pet/banho-e-tosa")
    def petshop_servicos():
        dia = db._parse_date(request.args.get("dia")) or date.today()
        try:
            lista = pdb.servicos_do_dia(dia.isoformat())
            proximos = pdb.servicos_proximos() if dia == date.today() else []
        except Exception:
            log.exception("petshop: falha ao listar banho e tosa")
            flash("Não foi possível carregar o banho e tosa.", "danger")
            return redirect(url_for("petshop_painel"))
        ativos = [s for s in lista if s["status"] != "cancelado"]
        resumo = {
            "total": len(ativos),
            "fila": sum(1 for s in ativos if s["status"] in ("agendado", "andamento")),
            "prontos": sum(1 for s in ativos if s["status"] == "pronto"),
            "valor": sum(float(s["preco"] or 0) for s in ativos),
        }
        try:
            vagas_dia = pdb.vagas_periodo(dia, 1)[0]
            pendentes = pdb.pedidos_pendentes()
        except Exception:
            log.exception("petshop: falha ao calcular as vagas do dia")
            vagas_dia, pendentes = None, []
        return render_template("petshop_servicos.html", lista=lista, proximos=proximos, resumo=resumo,
                               dia=dia, hoje=date.today(), anterior=dia - timedelta(days=1),
                               seguinte=dia + timedelta(days=1), status=pdb.STATUS_SERVICO,
                               formas=pdb.FORMAS_PAGAMENTO, vagas_dia=vagas_dia, pendentes=pendentes)

    @app.route("/acesso-pet/banho-e-tosa/<servico_id>/confirmar", methods=["POST"])
    def petshop_servico_confirmar(servico_id):
        """Confirma o pedido feito pelo tutor no portal (pode acertar o valor)."""
        try:
            pdb.confirmar_servico(servico_id, request.form.get("preco"))
            flash("Pedido confirmado. Avise o tutor pelo WhatsApp, se quiser.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("petshop: falha ao confirmar pedido do portal")
            flash("Não foi possível confirmar o pedido.", "danger")
        return _voltar(url_for("petshop_servicos"))

    # ─── Vagas do banho e tosa + regras do portal do tutor ────────────────────
    @app.route("/acesso-pet/banho-e-tosa/vagas", methods=["GET", "POST"])
    def petshop_vagas():
        cfg = None
        if request.method == "POST":
            acao = request.form.get("acao") or "salvar"
            try:
                if acao == "fechar_dia":
                    dia = pdb.fechar_dia(request.form.get("dia"), request.form.get("motivo"), _usuario())
                    flash(f"Banho e tosa fechado em {dia.strftime('%d/%m/%Y')}.", "success")
                elif acao == "abrir_dia":
                    pdb.abrir_dia(request.form.get("dia"))
                    flash("Dia reaberto para banho e tosa.", "success")
                else:
                    pdb.salvar_config_banho(request.form)
                    flash("Vagas e regras do portal salvas.", "success")
                return redirect(url_for("petshop_vagas") + ("#fechados" if acao != "salvar" else ""))
            except ValueError as e:
                flash(str(e), "warning")
                if acao == "salvar":
                    # Mantém na tela o que foi digitado.
                    cfg = pdb._normalizar_config(_cfg_do_form(request.form))
            except Exception:
                log.exception("petshop: falha ao salvar vagas")
                flash("Não foi possível salvar agora.", "danger")
        try:
            cfg = cfg or pdb.config_banho()
            hoje = pdb.agora_local().date()
            fechados = pdb.dias_fechados(hoje)
            vagas = pdb.vagas_periodo(dias=14, cfg=pdb.config_banho())
        except Exception:
            log.exception("petshop: falha ao abrir a configuração de vagas")
            flash("Não foi possível carregar as vagas agora.", "danger")
            return redirect(url_for("petshop_servicos"))
        return render_template(
            "petshop_vagas.html", cfg=cfg, fechados=fechados, vagas=vagas, hoje=hoje,
            dias_semana=pdb.DIAS_SEMANA, intervalos=pdb.INTERVALOS, antecedencias=pdb.ANTECEDENCIAS,
            prazos=pdb.PRAZOS_MINIMOS, servicos=pdb.SERVICOS, por_dia=pdb.vagas_por_dia_semana(cfg),
            portal_pronto="portal_banho" in app.view_functions)

    def _cfg_do_form(form):
        """O formulário de vagas no formato da configuração (para reexibir após erro)."""
        grade = [{"aberto": form.get(f"aberto_{i}") == "1", "inicio": form.get(f"inicio_{i}"),
                  "fim": form.get(f"fim_{i}"), "intervalo": form.get(f"intervalo_{i}"),
                  "vagas": form.get(f"vagas_{i}"), "pausa_ini": form.get(f"pausa_ini_{i}") or "",
                  "pausa_fim": form.get(f"pausa_fim_{i}") or ""} for i in range(7)]
        return {"configurado": True, "grade": grade, "portal_ativo": form.get("portal_ativo") == "1",
                "exige_aprovacao": form.get("exige_aprovacao") == "1",
                "mostrar_precos": form.get("mostrar_precos") == "1",
                "mostrar_vagas": form.get("mostrar_vagas"),
                "antecedencia_dias": form.get("antecedencia_dias"),
                "prazo_min_horas": form.get("prazo_min_horas"),
                "servicos_portal": form.getlist("servicos_portal"),
                "precos": {s: form.get(f"preco_{i}") for i, s in enumerate(pdb.SERVICOS)},
                "aviso_portal": form.get("aviso_portal") or ""}

    @app.route("/acesso-pet/banho-e-tosa/novo", methods=["GET", "POST"])
    def petshop_servico_novo():
        id_cliente = request.values.get("id_cliente") or ""
        id_animal = request.values.get("id_animal") or ""
        cliente = db.get_cliente(id_cliente) if id_cliente else None
        animal = None
        if cliente and id_animal:
            animal = next((a for a in db.get_animais_cliente(id_cliente)
                           if a.get("id_animal") == id_animal), None)
        form = {"data": request.args.get("data") or date.today().isoformat(), "servicos": ["Banho"]}
        if request.method == "POST":
            form = request.form.to_dict()
            form["servicos"] = request.form.getlist("servicos")
            try:
                dia = pdb.criar_servico(request.form, id_cliente if cliente else "",
                                        id_animal if animal else "", _usuario())
                flash("Serviço agendado.", "success")
                return redirect(url_for("petshop_servicos", dia=dia.isoformat()))
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                log.exception("petshop: falha ao criar serviço")
                flash("Não foi possível salvar o serviço.", "danger")
        return render_template("petshop_servico_novo.html", cliente=cliente, animal=animal,
                               id_cliente=id_cliente, id_animal=id_animal, form=form,
                               servicos=pdb.SERVICOS, formas=pdb.FORMAS_PAGAMENTO)

    @app.route("/acesso-pet/banho-e-tosa/<servico_id>/status", methods=["POST"])
    def petshop_servico_status(servico_id):
        try:
            pdb.mudar_status_servico(servico_id, request.form.get("status"))
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("petshop: falha ao mudar status")
            flash("Não foi possível atualizar o serviço.", "danger")
        return _voltar(url_for("petshop_servicos"))

    @app.route("/acesso-pet/banho-e-tosa/<servico_id>/pagamento", methods=["POST"])
    def petshop_servico_pagamento(servico_id):
        try:
            pdb.pagar_servico(servico_id, request.form.get("forma"),
                              desfazer=request.form.get("desfazer") == "1")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("petshop: falha ao registrar pagamento")
            flash("Não foi possível registrar o pagamento.", "danger")
        return _voltar(url_for("petshop_servicos"))

    @app.route("/acesso-pet/banho-e-tosa/<servico_id>/apagar", methods=["POST"])
    def petshop_servico_apagar(servico_id):
        try:
            pdb.apagar_servico(servico_id)
            flash("Serviço apagado.", "success")
        except Exception:
            log.exception("petshop: falha ao apagar serviço")
            flash("Não foi possível apagar o serviço.", "danger")
        return _voltar(url_for("petshop_servicos"))
