"""
webapp/portal_petshop_routes.py — Banho e tosa pelo Portal do Tutor.

O tutor logado vê os horários livres e agenda banho/tosa para o pet dele.
Só aparece com o Acesso Pet ligado (planos.liberado("petshop")) E o gestor liberando
em Acesso Pet → Vagas e portal. O pedido entra na fila do banho e tosa
(petshop_services, source='portal'), aguardando confirmação ou já agendado,
conforme a configuração.

Endpoints começam com "portal_" (ficam fora do login da equipe).
Registro: register_portal_petshop_routes(app) em webapp/__init__.py.
"""

import logging

from flask import flash, redirect, render_template, request, url_for

import config

from . import planos
from . import petshop_db as pdb
from . import portal_db
from .portal_routes import tutor_obrigatorio

log = logging.getLogger(__name__)


def banho_portal_liberado():
    """Pet shop ligado e gestor liberou o agendamento pelo portal (com cache curto)."""
    if not planos.liberado("petshop"):
        return False
    try:
        return bool(pdb.config_banho(cache=True)["portal_ativo"])
    except Exception:
        log.exception("portal banho: falha ao ler a configuração")
        return False


def _ids_clientes(clientes):
    return [str(c["id"]) for c in clientes]


def _link_clinica(texto):
    try:
        from . import whatsapp
        return whatsapp.link_clinica(texto)
    except Exception:
        return ""


def register_portal_petshop_routes(app):

    @app.context_processor
    def injetar_banho_portal():
        # Só nas telas do portal: o botão "Banho e tosa" aparece quando liberado.
        if not (request.endpoint or "").startswith("portal_"):
            return {}
        return {"banho_portal_liberado": banho_portal_liberado()}

    @app.route("/portal/banho-e-tosa", methods=["GET", "POST"])
    @tutor_obrigatorio
    def portal_banho(clientes):
        if not planos.liberado("petshop"):
            return redirect(url_for("portal_inicio"))
        try:
            cfg = pdb.config_banho()
        except Exception:
            log.exception("portal banho: configuração indisponível")
            cfg = None
        nome_tutor = (clientes[0].get("name") or "").split(" ")[0].title() if clientes else ""
        if not cfg or not cfg["portal_ativo"]:
            return render_template("portal_banho.html", liberado=False, cfg=cfg,
                                   link_whatsapp=_link_clinica("Olá! Gostaria de agendar banho e tosa."),
                                   meus=_meus(clientes),
                                   pacotes=_pacotes(portal_db.animais_do_tutor(clientes)))

        animais = portal_db.animais_do_tutor(clientes)
        form = {"id_animal": request.values.get("pet") or (animais[0]["id_animal"] if len(animais) == 1 else ""),
                "data": request.values.get("dia") or "", "hora": "", "servicos": ["Banho"], "obs": ""}
        erro = ""
        if request.method == "POST":
            form = {"id_animal": (request.form.get("id_animal") or "").strip(),
                    "data": (request.form.get("data") or "").strip(),
                    "hora": (request.form.get("hora") or "").strip(),
                    "servicos": request.form.getlist("servicos"),
                    "obs": (request.form.get("obs") or "").strip()[:500]}
            animal = next((a for a in animais if a["id_animal"] == form["id_animal"]), None)
            # Confere de novo no banco que o pet é do tutor logado.
            if not animal or not portal_db.animal_do_tutor(form["id_animal"], clientes):
                erro = "Escolha o pet."
            else:
                try:
                    s = pdb.agendar_pelo_portal(animal["id_cliente"], animal["id_animal"], form["data"],
                                                form["hora"], form["servicos"], form["obs"])
                except ValueError as e:
                    erro = str(e)
                except Exception:
                    log.exception("portal banho: falha ao agendar")
                    erro = "Não conseguimos registrar agora. Tente novamente em instantes."
                else:
                    _avisar_equipe(s, animal, clientes)
                    return redirect(url_for("portal_banho_ok", servico_id=s["id"]))

        try:
            dias = pdb.vagas_periodo(dias=cfg["antecedencia_dias"] + 1, prazo_horas=cfg["prazo_min_horas"], cfg=cfg)
        except Exception:
            log.exception("portal banho: falha ao calcular vagas")
            dias = []
        abertos = [d for d in dias if not d["fechado"] and d["livres"] > 0]
        if not any(d["iso"] == form["data"] for d in abertos):
            form["data"] = abertos[0]["iso"] if abertos else ""
        servicos = [{"nome": s, "preco": cfg["precos"].get(s, "") if cfg["mostrar_precos"] else ""}
                    for s in cfg["servicos_portal"]]
        return render_template("portal_banho.html", liberado=True, cfg=cfg, animais=animais, dias=dias,
                               form=form, erro=erro, servicos=servicos, meus=_meus(clientes),
                               nome_tutor=nome_tutor, pacotes=_pacotes(animais))

    def _pacotes(animais):
        """{id do pet: [pacotes com saldo]}: o tutor vê saldo e validade e o aviso de desconto."""
        try:
            from . import pacotes_db
            saida = {}
            for a in animais:
                lista = pacotes_db.pacotes_do_animal(a["id_animal"], so_utilizaveis=True)
                if lista:
                    saida[a["id_animal"]] = [{"nome": p["nome"], "restantes": p["restantes"], "sessoes": p["sessoes"],
                                              "validade": p["validade"], "vence_txt": p["vence_txt"],
                                              "servicos": p["servicos"], "pet": a["nome"]} for p in lista]
            return saida
        except Exception:
            log.exception("portal banho: falha ao listar pacotes")
            return {}

    def _meus(clientes):
        try:
            return pdb.servicos_do_tutor(_ids_clientes(clientes))
        except Exception:
            log.exception("portal banho: falha ao listar agendamentos do tutor")
            return []

    def _avisar_equipe(s, animal, clientes):
        """Feed de atividades (+ aviso à clínica). Nunca derruba a tela do tutor."""
        cliente = next((c for c in clientes if str(c["id"]) == animal["id_cliente"]), clientes[0])
        quando = f"{s['data'][:5]} às {s['hora']}"
        detalhe = (f"{quando} · {', '.join(s['servicos'])}"
                   + (" · aguardando confirmação" if s["pendente"] else " · já agendado")
                   + (f" · Obs.: {s['obs']}" if s["obs"] else ""))
        titulo = f"{cliente.get('name') or 'Tutor'} agendou banho/tosa para {animal['nome'].title()}"
        try:
            from . import atividades
            atividades.registrar("banho_pedido", titulo, detalhe=detalhe, id_cliente=animal["id_cliente"],
                                 id_animal=animal["id_animal"], link=("petshop_servicos", {"dia": s["data_iso"]}))
        except Exception:
            log.exception("portal banho: falha ao registrar atividade")
        try:
            from . import whatsapp
            whatsapp.avisar_clinica(
                f"🛁 *Banho e tosa pelo portal*\n{titulo} em *{quando}*.\n"
                f"Serviços: {', '.join(s['servicos'])}\n"
                + (f"Obs.: {s['obs']}\n" if s["obs"] else "")
                + ("Confirme o pedido em Acesso Pet → Banho e tosa." if s["pendente"] else "Já está na agenda."),
                assunto=f"Banho e tosa pelo portal: {animal['nome'].title()} em {s['data'][:5]}")
        except Exception:
            log.exception("portal banho: falha ao avisar a clínica")

    @app.route("/portal/banho-e-tosa/pedido/<servico_id>")
    @tutor_obrigatorio
    def portal_banho_ok(clientes, servico_id):
        s = (pdb.servicos_do_tutor(_ids_clientes(clientes), servico_id) or [None])[0]
        if not s:
            return redirect(url_for("portal_banho"))
        msg = (f"Olá! Sou {clientes[0].get('name') or ''} e agendei pelo portal banho/tosa para o(a) "
               f"{s['pet'].title()} no dia {s['data'][:5]} às {s['hora']} ({', '.join(s['servicos'])}).")
        return render_template("portal_banho_ok.html", s=s, link_whatsapp=_link_clinica(msg))

    @app.route("/portal/banho-e-tosa/<servico_id>/cancelar", methods=["POST"])
    @tutor_obrigatorio
    def portal_banho_cancelar(clientes, servico_id):
        try:
            s = pdb.cancelar_pelo_portal(servico_id, _ids_clientes(clientes))
        except ValueError as e:
            flash(str(e), "erro")
        except Exception:
            log.exception("portal banho: falha ao desmarcar")
            flash("Não conseguimos desmarcar agora. Tente novamente em instantes.", "erro")
        else:
            flash(f"Banho/tosa do(a) {s['pet'].title()} em {s['data'][:5]} desmarcado.", "ok")
            try:
                from . import atividades
                atividades.registrar(
                    "banho_cancelado",
                    f"{s['tutor'] or 'Tutor'} desmarcou o banho/tosa de {s['pet'].title()}",
                    detalhe=f"{s['data'][:5]} às {s['hora']} · {', '.join(s['servicos'])}",
                    id_cliente=s["id_cliente"] or None, link=("petshop_servicos", {"dia": s["data_iso"]}))
            except Exception:
                log.exception("portal banho: falha ao registrar atividade")
        return redirect(url_for("portal_banho"))
