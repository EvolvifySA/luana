"""
webapp/portal_routes.py — Portal do Tutor (público, login por código no e-mail)
e as telas da Luana para configurar o que o tutor vê.

Endpoints do tutor começam com "portal_" e ficam fora do login da equipe
(ver exigir_login em routes.py); a sessão do tutor é só session["tutor_email"].
"""

import logging
from datetime import date, timedelta
from functools import wraps
from io import BytesIO
from urllib.parse import quote

from flask import (abort, current_app, flash, redirect, render_template, request,
                   send_file, session, url_for)

import config

from . import aparencia, db, gestao_db, portal_db, whatsapp
from .email_utils import email_configurado, enviar_codigo_portal, enviar_email

log = logging.getLogger(__name__)

SESSAO_TUTOR_DIAS = 30


def _ip():
    return (request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()


def _clientes_logados():
    """Clientes do tutor logado — recalculado a cada página, para que bloquear
    o cliente ou trocar o e-mail no cadastro corte o acesso na hora."""
    email = session.get("tutor_email")
    if not email:
        return []
    try:
        return portal_db.clientes_do_email(email)
    except Exception:
        log.exception("portal: falha ao buscar clientes do tutor")
        return []


def tutor_obrigatorio(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        clientes = _clientes_logados()
        if not clientes:
            session.pop("tutor_email", None)
            return redirect(url_for("portal_entrar"))
        return view(clientes, *args, **kwargs)
    return wrapper


def register_portal_routes(app):
    app.permanent_session_lifetime = timedelta(days=SESSAO_TUTOR_DIAS)

    # ─── Tutor: login ─────────────────────────────────────────────────────────
    @app.route("/portal/entrar", methods=["GET", "POST"])
    def portal_entrar():
        if _clientes_logados():
            return redirect(url_for("portal_inicio"))
        erro = ""
        email = ""
        if request.method == "POST":
            email = portal_db.normalizar_email(request.form.get("email"))
            if not portal_db.email_valido(email):
                erro = "Digite um e-mail válido."
            else:
                try:
                    if portal_db.clientes_do_email(email):
                        codigo = portal_db.criar_codigo(email, _ip())
                        enviar_codigo_portal(email, codigo)
                    # Mesma resposta exista ou não o cadastro, para não revelar
                    # quem é cliente da clínica.
                    session["portal_email_pendente"] = email
                    return redirect(url_for("portal_codigo"))
                except portal_db.LimiteCodigos:
                    erro = "Você pediu vários códigos seguidos. Aguarde alguns minutos e tente de novo."
                except Exception:
                    log.exception("portal: falha ao gerar/enviar código")
                    erro = "Não conseguimos enviar o código agora. Tente novamente em instantes."
        return render_template("portal_entrar.html", etapa="email", email=email, erro=erro)

    @app.route("/portal/codigo", methods=["GET", "POST"])
    def portal_codigo():
        email = session.get("portal_email_pendente")
        if not email:
            return redirect(url_for("portal_entrar"))
        erro = ""
        if request.method == "POST":
            try:
                ok = portal_db.verificar_codigo(email, request.form.get("codigo"))
            except Exception:
                log.exception("portal: falha ao verificar código")
                ok = False
            if ok and portal_db.clientes_do_email(email):
                session.pop("portal_email_pendente", None)
                session["tutor_email"] = email
                session.permanent = True
                return redirect(url_for("portal_inicio"))
            erro = "Código incorreto ou expirado. Confira o e-mail mais recente ou peça um novo código."
        return render_template("portal_entrar.html", etapa="codigo", email=email, erro=erro)

    @app.route("/portal/convite/<token>", methods=["GET", "POST"])
    def portal_convite(token):
        """Primeiro acesso: link pessoal que a Luana manda pelo WhatsApp."""
        try:
            convite = portal_db.convite_valido(token)
        except Exception:
            log.exception("portal: convite indisponível")
            convite = None
        if not convite:
            return render_template("portal_convite.html", etapa="invalido"), 404

        cpf_ok = (not portal_db.precisa_cpf(convite)
                  or session.get("portal_convite_ok") == str(convite["invite_id"]))
        erro = ""
        form = {}
        if request.method == "POST" and request.form.get("etapa") == "cpf" and not cpf_ok:
            if portal_db.conferir_cpf(convite, request.form.get("cpf4")):
                session["portal_convite_ok"] = str(convite["invite_id"])
                return redirect(url_for("portal_convite", token=token))
            if not portal_db.convite_valido(token):
                return render_template("portal_convite.html", etapa="invalido"), 404
            erro = "Os números não conferem. Confira e tente de novo."

        elif request.method == "POST" and request.form.get("etapa") == "cadastro" and cpf_ok:
            campos = ("nome", "celular", "email", "cep", "rua", "numero", "bairro", "cidade")
            form = {k: (request.form.get(k) or "").strip() for k in campos}
            if not form["nome"] or not form["email"]:
                erro = "Preencha nome e e-mail."
            elif not portal_db.email_valido(form["email"]):
                erro = "E-mail inválido. Confira e tente de novo."
            elif len(portal_db.so_digitos(form["celular"])) < 10:
                erro = "Informe o WhatsApp com DDD."
            else:
                try:
                    email = portal_db.ativar_convite(convite, form)
                except ValueError:
                    return render_template("portal_convite.html", etapa="invalido"), 404
                except Exception:
                    log.exception("portal: falha ao ativar convite")
                    erro = "Não conseguimos salvar agora. Tente novamente em instantes."
                else:
                    session.pop("portal_convite_ok", None)
                    session["tutor_email"] = email
                    session.permanent = True
                    return redirect(url_for("portal_inicio"))

        if not form:
            form = {
                "nome": convite.get("name") or "",
                "celular": convite.get("mobile") or convite.get("phone") or "",
                "email": convite.get("email") or "",
                "cep": convite.get("zip_code") or "",
                "rua": convite.get("address") or "",
                "numero": convite.get("number") or "",
                "bairro": convite.get("neighborhood") or "",
                "cidade": convite.get("city") or "",
            }
        return render_template("portal_convite.html", etapa="cadastro" if cpf_ok else "cpf",
                               form=form, erro=erro,
                               primeiro_nome=(convite.get("name") or "").split(" ")[0])

    @app.route("/portal/sair")
    def portal_sair():
        session.pop("tutor_email", None)
        session.pop("portal_email_pendente", None)
        return redirect(url_for("portal_entrar"))

    # ─── Tutor: telas ─────────────────────────────────────────────────────────
    @app.route("/portal")
    @tutor_obrigatorio
    def portal_inicio(clientes):
        animais = portal_db.animais_do_tutor(clientes)
        fotos = portal_db.versoes_fotos([a["id_animal"] for a in animais])
        for a in animais:
            a["resumo"] = portal_db.resumo_pet({"id": a["id_animal"]})
            a["foto_v"] = fotos.get(a["id_animal"])
        return render_template("portal_inicio.html", animais=animais, clinica=config.CLINICA,
                               nome_tutor=clientes[0]["name"].split()[0] if clientes[0]["name"] else "")

    @app.route("/portal/animal/<id_animal>")
    @tutor_obrigatorio
    def portal_animal(clientes, id_animal):
        row = portal_db.animal_do_tutor(id_animal, clientes)
        if not row:
            return redirect(url_for("portal_inicio"))
        animal = db._map_animal_row(row)
        id_cliente = str(row["client_id"])
        visiveis = portal_db.secoes_visiveis_cliente(row["client_id"])

        aplicadas, proximas = portal_db.vacinas_animal(row)
        dados = {}
        if "receitas" in visiveis:
            dados["receitas"] = db.get_receitas_animal(id_cliente, id_animal)
        if "consultas" in visiveis:
            dados["consultas"] = db.get_consultas_animal(id_cliente, id_animal)
        if "exames" in visiveis:
            dados["exames"] = portal_db.exames_animal(row)
        if "cirurgias" in visiveis:
            dados["cirurgias"] = db.get_registros_animal(id_cliente, id_animal, "cirurgias")
        if "pesagens" in visiveis:
            dados["pesagens"] = db.get_registros_animal(id_cliente, id_animal, "pesagens")
        if "anexos" in visiveis:
            dados["anexos"] = portal_db.listar_anexos(row["id"], so_visiveis=True)

        secoes = [(k, label, icone) for k, label, icone in portal_db.SECOES_OPCIONAIS if k in visiveis]
        animal["foto_v"] = portal_db.versoes_fotos([id_animal]).get(str(row["id"]))
        animal["peso"] = db.get_peso_atual(id_cliente, id_animal) if "pesagens" in visiveis else ""
        return render_template("portal_animal.html", animal=animal, vacinas=aplicadas,
                               proximas=proximas, dados=dados, secoes=secoes,
                               atividade=portal_db.atividade_recente(aplicadas, dados),
                               ultima_visita=portal_db.ultima_visita(row), hoje=date.today(),
                               agenda=portal_db.agenda_pet(row), clinica=config.CLINICA)

    @app.route("/portal/agendar", methods=["GET", "POST"])
    @tutor_obrigatorio
    def portal_agendar(clientes):
        """O tutor pede uma consulta: entra na agenda da Luana como 'Agendado',
        ela recebe aviso no WhatsApp e o tutor confirma pelo WhatsApp dela."""
        animais = portal_db.animais_do_tutor(clientes)
        form = {"id_animal": request.args.get("pet") or (animais[0]["id_animal"] if animais else ""),
                "data": "", "periodo": "Manhã", "hora": "", "motivo": ""}
        erro = ""
        if request.method == "POST":
            form = {k: (request.form.get(k) or "").strip() for k in ("id_animal", "data", "periodo", "hora", "motivo")}
            animal = next((a for a in animais if a["id_animal"] == form["id_animal"]), None)
            dia = db._parse_date(form["data"])
            try:
                hora = gestao_db._hora(form["hora"])
            except ValueError:
                hora, erro = None, "Horário inválido. Ex.: 14:30."
            if erro:
                pass
            elif not animal:
                erro = "Escolha o pet."
            elif not dia or dia < date.today():
                erro = "Escolha um dia a partir de hoje."
            else:
                try:
                    gestao_db.criar_agendamento(animal["id_cliente"], animal["id_animal"], {
                        "data": dia.isoformat(), "tipo": "Consulta", "hora": hora or "",
                        "obs": f"[Pedido pelo portal] Período: {form['periodo']}"
                               + (f" · por volta das {hora}" if hora else "")
                               + (f" · Motivo: {form['motivo']}" if form["motivo"] else ""),
                    })
                except Exception:
                    log.exception("portal: falha ao pedir consulta")
                    erro = "Não conseguimos registrar agora. Tente novamente em instantes."
                else:
                    cliente = next((c for c in clientes if str(c["id"]) == animal["id_cliente"]), clientes[0])
                    quando = (f"{dia.strftime('%d/%m/%Y')} ({form['periodo'].lower()}"
                              + (f", por volta das {hora}" if hora else "") + ")")
                    fone = db._pg_fetchone("select coalesce(mobile, phone) as f from public.clients where id = %s",
                                           (animal["id_cliente"],))
                    # Aviso automático à clínica (e-mail agora; WhatsApp quando a uazapi estiver
                    # configurada) — o pedido não se perde mesmo se o tutor não abrir o WhatsApp.
                    whatsapp.avisar_clinica(
                        f"📅 *Consulta pedida pelo portal*\n{cliente['name']}"
                        + (f" ({fone['f']})" if fone and fone.get("f") else "")
                        + f" pediu uma consulta para *{animal['nome']}* em *{quando}*.\n"
                        + (f"Motivo: {form['motivo']}\n" if form["motivo"] else "")
                        + "Entre em contato para confirmar o horário.",
                        assunto=f"Consulta pedida pelo portal: {animal['nome']} em {dia.strftime('%d/%m')}")
                    msg = (f"Olá! Sou {cliente['name']} e acabei de pedir uma consulta para o(a) "
                           f"{animal['nome']} pelo portal, para {quando}."
                           + (f" Motivo: {form['motivo']}." if form["motivo"] else ""))
                    return render_template("portal_agendado.html", animal=animal, quando=quando,
                                           link_whatsapp=whatsapp.link_clinica(msg))
        return render_template("portal_agendar.html", animais=animais, form=form, erro=erro,
                               hoje=date.today().isoformat())

    @app.route("/portal/animal/<id_animal>/foto", methods=["POST"])
    @tutor_obrigatorio
    def portal_enviar_foto(clientes, id_animal):
        row = portal_db.animal_do_tutor(id_animal, clientes)
        if not row:
            return redirect(url_for("portal_inicio"))
        arquivo = request.files.get("foto")
        try:
            portal_db.salvar_foto_pet(row["id"], arquivo, "tutor")
            flash("Foto atualizada!", "ok")
        except ValueError as e:
            flash(str(e), "erro")
        except Exception:
            log.exception("portal: falha ao salvar foto do pet")
            flash("Não conseguimos salvar a foto agora.", "erro")
        return redirect(url_for("portal_animal", id_animal=id_animal))

    @app.route("/portal/anexo/<anexo_id>")
    def portal_anexo(anexo_id):
        """Arquivo anexado ao pet: a equipe sempre vê; o tutor só se o pet for
        dele, a seção Anexos estiver liberada e o anexo não estiver escondido."""
        anexo = portal_db.get_anexo(anexo_id)
        if not anexo:
            abort(404)
        if not session.get("usuario"):
            dono = portal_db.animal_do_tutor(str(anexo["animal_id"]), _clientes_logados())
            if (not dono or not anexo["visible_to_tutor"]
                    or "anexos" not in portal_db.secoes_visiveis_cliente(anexo["client_id"])):
                abort(404)
        resp = send_file(BytesIO(bytes(anexo["data"])), mimetype=anexo["mime_type"],
                         download_name=anexo["file_name"], as_attachment=False, max_age=0)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    @app.route("/clientes/<id_cliente>/animais/<id_animal>/anexos", methods=["POST"])
    def cliente_anexar(id_cliente, id_animal):
        try:
            portal_db.salvar_anexo(id_cliente, id_animal, request.files.get("arquivo"), request.form.get("legenda"))
            flash("Anexo adicionado.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("falha ao anexar arquivo")
            flash("Não foi possível anexar o arquivo.", "danger")
        return redirect(url_for("cliente", id_cliente=id_cliente, animal=id_animal, secao="anexos"))

    @app.route("/anexos/<anexo_id>/<acao>", methods=["POST"])
    def cliente_anexo_acao(anexo_id, acao):
        anexo = portal_db.get_anexo(anexo_id)
        if anexo:
            if acao == "alternar":
                portal_db.alternar_anexo(anexo_id)
            elif acao == "apagar":
                portal_db.apagar_anexo(anexo_id)
                flash("Anexo apagado.", "success")
            return redirect(url_for("cliente", id_cliente=str(anexo["client_id"]),
                                    animal=str(anexo["animal_id"]), secao="anexos"))
        return redirect(url_for("clientes"))

    @app.route("/portal/foto/<id_animal>")
    def portal_foto_pet(id_animal):
        """Foto do pet: serve para o tutor dono do pet e para a equipe logada."""
        permitido = bool(session.get("usuario"))
        if not permitido:
            permitido = portal_db.animal_do_tutor(id_animal, _clientes_logados()) is not None
        foto = portal_db.get_foto_pet(id_animal) if permitido else None
        if not foto:
            abort(404)
        mime, dados = foto
        resp = send_file(BytesIO(dados), mimetype=mime,
                         max_age=31536000 if request.args.get("v") else 0)
        resp.headers["Cache-Control"] = resp.headers["Cache-Control"].replace("public", "private")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    @app.route("/clientes/<id_cliente>/animais/<id_animal>/foto", methods=["POST"])
    def cliente_foto_pet(id_cliente, id_animal):
        """A equipe também pode trocar a foto pela ficha do cliente."""
        try:
            row = db._resolve_animal_pg(id_animal)
            if not row:
                raise ValueError("Animal não encontrado.")
            portal_db.salvar_foto_pet(row["id"], request.files.get("foto"), "equipe")
            flash("Foto do pet atualizada.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("falha ao salvar foto do pet")
            flash("Não foi possível salvar a foto.", "danger")
        return redirect(url_for("cliente", id_cliente=id_cliente))

    @app.route("/portal/receita/<receita_id>")
    @tutor_obrigatorio
    def portal_receita_pdf(clientes, receita_id):
        if not portal_db.receita_do_tutor(receita_id, clientes):
            return redirect(url_for("portal_inicio"))
        # Mesmo PDF que a Luana imprime (a posse já foi conferida acima).
        return current_app.view_functions["receita_pdf"](receita_id)

    @app.route("/portal/exame/<id_exame>")
    @tutor_obrigatorio
    def portal_exame_pdf(clientes, id_exame):
        tipo, alvo = portal_db.arquivo_exame(id_exame, clientes)
        if tipo == "local":
            import mimetypes
            return send_file(alvo, mimetype=mimetypes.guess_type(alvo)[0] or "application/pdf")
        if tipo == "url":
            return redirect(alvo)
        return redirect(url_for("portal_inicio"))

    # ─── Luana: configuração ──────────────────────────────────────────────────
    @app.route("/portal-tutor", methods=["GET", "POST"])
    def config_portal():
        if request.method == "POST":
            try:
                portal_db.salvar_config_global(
                    request.form.get("ativo") == "1",
                    set(request.form.getlist("secoes")),
                )
                flash("Configuração do portal salva.", "success")
            except Exception:
                log.exception("portal: falha ao salvar configuração")
                flash("Não foi possível salvar agora.", "danger")
            return redirect(url_for("config_portal"))
        try:
            cfg = portal_db.get_config_global()
            excecoes = portal_db.listar_excecoes()
            resumo = portal_db.resumo_emails()
        except Exception:
            log.exception("portal: configuração indisponível")
            flash("O portal precisa do banco Supabase configurado.", "danger")
            return redirect(url_for("dashboard"))
        return render_template("portal_config.html", cfg=cfg, excecoes=excecoes, resumo=resumo,
                               secoes=portal_db.SECOES_OPCIONAIS,
                               email_ok=email_configurado(),
                               link_portal=url_for("portal_entrar", _external=True))

    @app.route("/portal-tutor/teste-email", methods=["POST"])
    def config_portal_teste_email():
        para = portal_db.normalizar_email(request.form.get("email"))
        if not portal_db.email_valido(para):
            flash("Digite um e-mail válido para o teste.", "warning")
        elif not email_configurado():
            flash("Falta configurar SMTP_USUARIO e SMTP_SENHA no .env (e reiniciar o sistema).", "warning")
        else:
            clinica = aparencia.nome_clinica()
            try:
                enviar_email(
                    para, f"Teste de e-mail — {clinica}",
                    f"<p>Funcionou! Os códigos do Portal do Tutor de <b>{clinica}</b> vão sair por este e-mail.</p>",
                    f"Funcionou! Os códigos do Portal do Tutor de {clinica} vão sair por este e-mail.",
                )
                flash(f"E-mail de teste enviado para {para}. Confira a caixa de entrada (e o spam).", "success")
            except Exception as e:
                log.exception("portal: falha no e-mail de teste")
                flash(f"O e-mail não saiu: {e}", "danger")
        return redirect(url_for("config_portal"))

    @app.route("/clientes/<id_cliente>/portal/convite", methods=["POST"])
    def cliente_portal_convite(id_cliente):
        try:
            token, client = portal_db.criar_convite(id_cliente)
        except Exception:
            log.exception("portal: falha ao gerar convite")
            flash("Não foi possível gerar o convite agora.", "danger")
            return redirect(url_for("cliente", id_cliente=id_cliente))

        link = url_for("portal_convite", token=token, _external=True)
        animais = db.get_animais_cliente(id_cliente)
        nomes = [a["nome"] for a in animais if a.get("nome")]
        pets = (", ".join(nomes[:-1]) + " e " + nomes[-1]) if len(nomes) > 1 else (nomes[0] if nomes else "seu pet")
        primeiro = (client.get("name") or "").split(" ")[0].title()
        clinica = aparencia.nome_clinica()
        mensagem = (
            f"Olá{', ' + primeiro if primeiro else ''}! Aqui é da {clinica} 🐾\n\n"
            f"Agora você pode acompanhar as vacinas e o histórico de {pets} pelo celular. "
            f"É só abrir este link e confirmar seus dados:\n{link}\n\n"
            f"O link é pessoal e vale por {portal_db.CONVITE_VALIDADE_DIAS} dias."
        )
        fone = portal_db.so_digitos(client.get("mobile") or client.get("phone"))
        if len(fone) in (10, 11):
            fone = "55" + fone
        whatsapp = (f"https://wa.me/{fone}?text={quote(mensagem)}" if len(fone) >= 12
                    else f"https://wa.me/?text={quote(mensagem)}")
        session["portal_convite"] = {"cliente": str(id_cliente), "link": link,
                                     "whatsapp": whatsapp, "tem_fone": len(fone) >= 12}
        return redirect(url_for("cliente", id_cliente=id_cliente) + "#portal-tutor")

    @app.route("/clientes/<id_cliente>/portal", methods=["POST"])
    def cliente_portal(id_cliente):
        try:
            portal_db.salvar_config_cliente(
                id_cliente,
                request.form.get("bloqueado") == "1",
                {k: request.form.get(f"secao_{k}", "padrao") for k in portal_db.CHAVES_SECOES},
            )
            flash("Acesso ao portal do tutor atualizado.", "success")
        except Exception:
            log.exception("portal: falha ao salvar exceção do cliente")
            flash("Não foi possível salvar o acesso ao portal.", "danger")
        return redirect(url_for("cliente", id_cliente=id_cliente))
