"""
webapp/lancamentos.py — Ajustes no que já foi lançado.

  * Retorno de vacina "Cliente fez" (aqui ou em outro lugar) — sai da lista e dos lembretes.
  * Editar / apagar vacina registrada (permissão "Editar lançamentos").
  * Óbito do pet (marca e desfaz) — a ficha fica escura e o pet sai de retornos e lembretes.
  * Editar agendamento (remarcar dia/horário).

A edição de orçamento usa a tela de ticket que já existe; a trava fica em routes.editar_ticket
(permissão "Editar lançamentos", ligada nas permissões de cada usuário; Administrador sempre pode).
"""

import logging
from datetime import date

from flask import flash, redirect, render_template, request, session, url_for

from . import db, gestao_db

log = logging.getLogger(__name__)

AREA_EDITAR = "editar_lancados"
_pronto = {"ok": False}


def _init():
    if _pronto["ok"]:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("alter table public.vaccinations add column if not exists return_done_at date")
            cur.execute("alter table public.vaccinations add column if not exists return_done_where text")
            cur.execute("alter table public.vaccinations add column if not exists return_done_by text")
            cur.execute("alter table public.animals add column if not exists deceased_notes text")
        conn.commit()
    _pronto["ok"] = True


def _usuario():
    u = session.get("usuario") or {}
    return u.get("nome") or u.get("username") or ""


def _voltar(padrao):
    destino = request.form.get("voltar") or request.args.get("voltar") or ""
    return redirect(destino if destino.startswith("/") and not destino.startswith("//") else padrao)


# ─── Vacinas ──────────────────────────────────────────────────────────────────
def get_vacina(vacina_id):
    if not db._uuid_or_none(vacina_id):
        return None
    _init()
    return db._pg_fetchone(
        """select v.*, coalesce(v.return_at, v.applied_at + interval '1 year')::date as proxima,
                  a.name as animal_name, c.name as client_name
             from public.vaccinations v
             join public.clients c on c.id = v.client_id
        left join public.animals a on a.id = v.animal_id
            where v.id = %s::uuid""", (vacina_id,))


def marcar_retorno_feito(vacina_id, onde="", quando=None):
    """O tutor já fez o reforço (aqui ou em outra clínica): o retorno sai da lista e dos lembretes."""
    _init()
    if not db._uuid_or_none(vacina_id):
        raise ValueError("Vacina não encontrada.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.vaccinations
                              set return_attended = true, return_done_at = %s, return_done_where = %s,
                                  return_done_by = %s, updated_at = now()
                            where id = %s::uuid""",
                        (quando or date.today(), (onde or "").strip()[:200] or None, _usuario() or None, vacina_id))
            if cur.rowcount != 1:
                raise ValueError("Vacina não encontrada.")
        conn.commit()


def fechar_retornos_anteriores(cur, animal_id, vacina_nome, aplicada_em):
    """Vacina nova registrada aqui: o retorno da dose anterior da mesma vacina já foi feito."""
    if not animal_id or not vacina_nome:
        return
    cur.execute("""update public.vaccinations
                      set return_attended = true, return_done_at = coalesce(%s::date, current_date),
                          return_done_where = 'Aplicada aqui', updated_at = now()
                    where animal_id = %s and lower(trim(vaccine_name)) = lower(trim(%s))
                      and coalesce(return_attended, false) = false and return_declined_at is null
                      and applied_at < coalesce(%s::date, current_date)""",
                (aplicada_em or None, animal_id, vacina_nome, aplicada_em or None))


def salvar_vacina(vacina_id, dados):
    _init()
    nome = (dados.get("vacina") or "").strip()[:200]
    if not nome:
        raise ValueError("Informe a vacina.")
    aplicada = db._parse_date(dados.get("data"))
    if not aplicada:
        raise ValueError("Informe a data da aplicação.")
    proxima = db._parse_date(dados.get("proxima")) if (dados.get("proxima") or "").strip() else None
    if proxima and proxima < aplicada:
        raise ValueError("A próxima dose não pode ser antes da aplicação.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.vaccinations
                              set vaccine_name = %s, applied_at = %s, return_at = %s, veterinarian = %s,
                                  notes = %s, updated_at = now()
                            where id = %s::uuid""",
                        (nome, aplicada, proxima, (dados.get("veterinario") or "").strip()[:160] or None,
                         (dados.get("observacao") or "").strip()[:2000] or None, vacina_id))
            if cur.rowcount != 1:
                raise ValueError("Vacina não encontrada.")
        conn.commit()


def apagar_vacina(vacina_id):
    if not db._uuid_or_none(vacina_id):
        raise ValueError("Vacina não encontrada.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.vaccinations where id = %s::uuid", (vacina_id,))
        conn.commit()


# ─── Óbito ────────────────────────────────────────────────────────────────────
def marcar_obito(id_animal, quando=None, obs=""):
    _init()
    animal = db._resolve_animal_pg(id_animal)
    if not animal:
        raise ValueError("Pet não encontrado.")
    quando = quando or date.today()
    if quando > date.today():
        raise ValueError("A data do óbito não pode ser no futuro.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.animals set deceased_at = %s, deceased_notes = %s where id = %s",
                        (quando, (obs or "").strip()[:500] or None, animal["id"]))
            # Agendamentos futuros do pet não fazem mais sentido.
            cur.execute("""update public.appointments set status = 'cancelled'
                            where animal_id = %s and appointment_date >= current_date
                              and status in ('scheduled', 'waiting')""", (animal["id"],))
        conn.commit()


def desfazer_obito(id_animal):
    animal = db._resolve_animal_pg(id_animal)
    if not animal:
        raise ValueError("Pet não encontrado.")
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.animals set deceased_at = null, deceased_notes = null where id = %s",
                        (animal["id"],))
        conn.commit()


# ─── Agendamento ──────────────────────────────────────────────────────────────
def get_agendamento(ag_id):
    if not db._uuid_or_none(ag_id):
        return None
    r = db._pg_fetchone(gestao_db._SQL_AG + " where ap.id = %s::uuid", (ag_id,))
    return gestao_db._map_ag(r) if r else None


def salvar_agendamento(ag_id, dados):
    dia = db._parse_date(dados.get("data"))
    if not dia:
        raise ValueError("Informe o dia do agendamento.")
    inicio, fim = gestao_db._hora(dados.get("hora")), gestao_db._hora(dados.get("hora_fim"))
    atual = get_agendamento(ag_id)
    if not atual:
        raise ValueError("Agendamento não encontrado.")
    remarcou = atual["data_iso"] != dia.isoformat() or (atual["hora"] or None) != inicio
    status = atual["status"]
    if remarcou:
        # Remarcou: volta a "Agendado" (a confirmação era para o horário antigo).
        status = "scheduled" if status in ("waiting", "absent", "cancelled") else status
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.appointments
                              set appointment_date = %s, start_time = %s, end_time = %s, agenda_type = %s,
                                  employee_name = %s, notes = %s, status = %s
                            where id = %s::uuid""",
                        (dia.isoformat(), inicio, fim, (dados.get("tipo") or "").strip() or atual["tipo"] or "Consulta",
                         (dados.get("profissional") or "").strip() or None,
                         (dados.get("obs") or "").strip() or None, status, ag_id))
        conn.commit()
    return remarcou


# ─── Rotas ────────────────────────────────────────────────────────────────────
def register_lancamentos_routes(app):

    @app.route("/retornos/<vacina_id>/feito", methods=["POST"])
    def retorno_feito(vacina_id):
        try:
            quando = db._parse_date(request.form.get("data")) or date.today()
            marcar_retorno_feito(vacina_id, request.form.get("onde") or "", quando)
            flash("Anotado: o cliente já fez o reforço. O retorno saiu da lista e dos lembretes.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("retornos: falha ao marcar como feito")
            flash("Não foi possível marcar agora.", "danger")
        return _voltar(url_for("dashboard"))

    @app.route("/vacinas/<vacina_id>/editar", methods=["GET", "POST"])
    def vacina_editar(vacina_id):
        v = get_vacina(vacina_id)
        if not v:
            flash("Vacina não encontrada.", "warning")
            return redirect(url_for("dashboard"))
        id_cliente, id_animal = str(v["client_id"]), str(v["animal_id"] or "")
        destino = url_for("cliente", id_cliente=id_cliente, animal=id_animal, secao="vacinas") + "#historico"
        form = {
            "vacina": v.get("vaccine_name") or "",
            "data": v["applied_at"].isoformat() if v.get("applied_at") else "",
            "proxima": v["return_at"].isoformat() if v.get("return_at") else "",
            "proxima_padrao": v["proxima"].strftime("%d/%m/%Y") if v.get("proxima") else "",
            "veterinario": v.get("veterinarian") or "",
            "observacao": v.get("notes") or "",
        }
        if request.method == "POST":
            form.update(request.form.to_dict())
            try:
                salvar_vacina(vacina_id, request.form)
                flash("Vacina atualizada.", "success")
                return redirect(destino)
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                log.exception("vacinas: falha ao editar")
                flash("Não foi possível salvar a vacina.", "danger")
        try:
            from .internacao_db import vets_usados
            vets = vets_usados()
        except Exception:
            vets = []
        return render_template("vacina_editar.html", v=v, form=form, destino=destino, vets=vets)

    @app.route("/vacinas/<vacina_id>/apagar", methods=["POST"])
    def vacina_apagar(vacina_id):
        v = get_vacina(vacina_id)
        try:
            apagar_vacina(vacina_id)
            flash("Vacina apagada.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("vacinas: falha ao apagar")
            flash("Não foi possível apagar a vacina.", "danger")
        if v:
            return redirect(url_for("cliente", id_cliente=str(v["client_id"]), animal=str(v["animal_id"] or ""),
                                    secao="vacinas") + "#historico")
        return redirect(url_for("dashboard"))

    @app.route("/clientes/<id_cliente>/animais/<id_animal>/obito", methods=["POST"])
    def animal_obito(id_cliente, id_animal):
        try:
            if request.form.get("desfazer") == "1":
                desfazer_obito(id_animal)
                flash("Óbito desfeito. A ficha voltou ao normal.", "success")
            else:
                quando = db._parse_date(request.form.get("data")) or date.today()
                marcar_obito(id_animal, quando, request.form.get("obs") or "")
                flash("Óbito registrado. O pet saiu dos retornos e lembretes e os agendamentos futuros foram cancelados.",
                      "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("óbito: falha ao salvar")
            flash("Não foi possível salvar agora.", "danger")
        return redirect(url_for("cliente", id_cliente=id_cliente, animal=id_animal))

    @app.route("/agendamentos/<ag_id>/editar", methods=["GET", "POST"])
    def agendamento_editar(ag_id):
        a = get_agendamento(ag_id)
        if not a:
            flash("Agendamento não encontrado.", "warning")
            return redirect(url_for("agendamentos"))
        voltar = request.values.get("voltar") or ""
        if not (voltar.startswith("/") and not voltar.startswith("//")):
            voltar = url_for("agendamentos")
        form = {"data": a["data_iso"], "hora": a["hora"], "hora_fim": a["hora_fim"], "tipo": a["tipo"],
                "profissional": a["profissional"], "obs": a["obs"]}
        if request.method == "POST":
            form = request.form.to_dict()
            try:
                remarcou = salvar_agendamento(ag_id, request.form)
                flash("Agendamento remarcado." if remarcou else "Agendamento atualizado.", "success")
                return redirect(voltar)
            except ValueError as e:
                flash(str(e), "warning")
            except Exception:
                log.exception("agendamentos: falha ao editar")
                flash("Não foi possível salvar o agendamento.", "danger")
        cliente = db.get_cliente(a["id_cliente"]) or {"nome": a["cliente"]}
        animal = {"nome": a["animal"]}
        return render_template("novo_agendamento.html", cliente=cliente, animal=animal,
                               id_cliente=a["id_cliente"], id_animal=a["id_animal"], form=form,
                               tipos=gestao_db.TIPOS_AGENDA, editando=a, voltar=voltar)
