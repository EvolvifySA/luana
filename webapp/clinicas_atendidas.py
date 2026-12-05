"""
webapp/clinicas_atendidas.py — Para o anestesista volante: as clínicas onde ele atende.

  * Cadastro das clínicas (nome, CNPJ, contato, valor padrão por procedimento).
  * Cada ficha anestésica pode ficar ligada a uma clínica, com o valor cobrado e se já foi pago.
  * Tela da clínica: fichas do período, total a receber, marcar como pago e extrato para mandar
    pelo WhatsApp / imprimir.
Aparece no plano "Anestesista volante" (e em qualquer base que cadastrar clínicas atendidas).

Tabelas: partner_clinics, anesthesia_billing. Endpoints clinicas_atendidas* (área do bloco cirúrgico).
"""

import logging
from datetime import date, datetime
from urllib.parse import quote

from flask import abort, flash, redirect, render_template, request, url_for

from . import db, planos
from .extras_comum import num, brl, usuario_atual

log = logging.getLogger(__name__)
_pronto = {"ok": False}


def _init():
    if _pronto["ok"]:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""create table if not exists public.partner_clinics (
                id uuid primary key default gen_random_uuid(), name text not null, cnpj text, phone text,
                contact text, email text, address text, city text, default_fee numeric(10,2), notes text,
                active boolean not null default true, created_at timestamptz not null default now())""")
            cur.execute("""create table if not exists public.anesthesia_billing (
                case_id uuid primary key references public.surgical_cases(id) on delete cascade,
                clinic_id uuid references public.partner_clinics(id) on delete set null,
                amount numeric(10,2), paid_at date, payment_method text, notes text,
                updated_by text, updated_at timestamptz not null default now())""")
            for t in ("partner_clinics", "anesthesia_billing"):
                cur.execute(f"alter table public.{t} enable row level security")
        conn.commit()
    _pronto["ok"] = True


def ativo():
    """Mostra o bloco 'Clínica atendida' na ficha? Plano volante ou já tem clínica cadastrada."""
    if planos.plano_atual() == "anestesista":
        return True
    try:
        _init()
        return bool(db._pg_fetchone("select 1 from public.partner_clinics limit 1"))
    except Exception:
        return False


def _map(r):
    return {"id": str(r["id"]), "nome": r["name"], "cnpj": r.get("cnpj") or "", "fone": r.get("phone") or "",
            "contato": r.get("contact") or "", "email": r.get("email") or "", "endereco": r.get("address") or "",
            "cidade": r.get("city") or "", "valor": r.get("default_fee"), "valor_txt": brl(r["default_fee"]) if r.get("default_fee") else "",
            "obs": r.get("notes") or "", "ativo": r["active"]}


def listar(so_ativas=False):
    _init()
    rows = db._pg_fetchall(
        """select p.*,
                  coalesce((select sum(b.amount) from public.anesthesia_billing b where b.clinic_id=p.id and b.paid_at is null), 0) as aberto,
                  coalesce((select sum(b.amount) from public.anesthesia_billing b where b.clinic_id=p.id and b.paid_at is not null
                             and b.paid_at >= date_trunc('month', current_date)), 0) as recebido_mes,
                  (select count(*) from public.anesthesia_billing b join public.surgical_cases c on c.id=b.case_id
                    where b.clinic_id=p.id and c.scheduled_at >= date_trunc('month', current_date)) as fichas_mes
             from public.partner_clinics p""" + (" where p.active" if so_ativas else "") + " order by p.active desc, lower(p.name)")
    return [{**_map(r), "aberto": r["aberto"], "aberto_txt": brl(r["aberto"]), "recebido_mes": brl(r["recebido_mes"]),
             "fichas_mes": r["fichas_mes"]} for r in rows]


def get(clinica_id):
    _init()
    if not db._uuid_or_none(clinica_id):
        return None
    r = db._pg_fetchone("select * from public.partner_clinics where id=%s::uuid", (clinica_id,))
    return _map(r) if r else None


def salvar(dados, clinica_id=None):
    _init()
    nome = (dados.get("nome") or "").strip()[:160]
    if not nome:
        raise ValueError("Informe o nome da clínica.")
    campos = (nome, (dados.get("cnpj") or "").strip()[:20] or None, (dados.get("fone") or "").strip()[:30] or None,
              (dados.get("contato") or "").strip()[:120] or None, (dados.get("email") or "").strip()[:160] or None,
              (dados.get("endereco") or "").strip()[:240] or None, (dados.get("cidade") or "").strip()[:80] or None,
              num(dados.get("valor"), None), (dados.get("obs") or "").strip()[:500] or None)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if clinica_id:
                cur.execute("""update public.partner_clinics set name=%s, cnpj=%s, phone=%s, contact=%s, email=%s, address=%s,
                                 city=%s, default_fee=%s, notes=%s where id=%s::uuid""", campos + (clinica_id,))
                cid = clinica_id
            else:
                cur.execute("""insert into public.partner_clinics (name, cnpj, phone, contact, email, address, city, default_fee, notes)
                               values (%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""", campos)
                cid = str(cur.fetchone()[0])
        conn.commit()
    return cid


def dados_ficha(caso_id):
    """Bloco da ficha anestésica: clínica ligada, valor e pagamento (None se não se aplica)."""
    if not ativo():
        return None
    _init()
    b = db._pg_fetchone("select * from public.anesthesia_billing where case_id=%s::uuid", (caso_id,)) or {}
    return {"clinicas": listar(so_ativas=True), "clinica_id": str(b["clinic_id"]) if b.get("clinic_id") else "",
            "valor": f"{b['amount']:.2f}".replace(".", ",") if b.get("amount") is not None else "",
            "pago_em": b["paid_at"].isoformat() if b.get("paid_at") else "", "forma": b.get("payment_method") or "",
            "obs": b.get("notes") or ""}


def salvar_ficha(caso_id, dados):
    _init()
    clinica = db._uuid_or_none(dados.get("clinica_id"))
    valor = num(dados.get("valor"), None)
    if clinica and valor is None:
        c = get(clinica)
        valor = c["valor"] if c else None
    pago = db._parse_date(dados.get("pago_em")) if dados.get("pago") == "1" else None
    if dados.get("pago") == "1" and not pago:
        pago = date.today()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""insert into public.anesthesia_billing (case_id, clinic_id, amount, paid_at, payment_method, notes, updated_by)
                           values (%s::uuid,%s,%s,%s,%s,%s,%s)
                           on conflict (case_id) do update set clinic_id=excluded.clinic_id, amount=excluded.amount,
                             paid_at=excluded.paid_at, payment_method=excluded.payment_method, notes=excluded.notes,
                             updated_by=excluded.updated_by, updated_at=now()""",
                        (caso_id, clinica, valor, pago, (dados.get("forma") or "").strip()[:40] or None,
                         (dados.get("obs") or "").strip()[:300] or None, usuario_atual() or None))
        conn.commit()


def fichas_da_clinica(clinica_id, ini, fim, so_abertas=False):
    _init()
    rows = db._pg_fetchall(
        """select c.id, c.scheduled_at, c.pet_name, c.species, c.tutor_name, c.procedure, c.status, c.anesthesia_only,
                  b.amount, b.paid_at, b.payment_method
             from public.anesthesia_billing b join public.surgical_cases c on c.id = b.case_id
            where b.clinic_id = %s::uuid and (c.scheduled_at::date between %s and %s or (%s and b.paid_at is null))""" +
        (" and b.paid_at is null" if so_abertas else "") + " order by c.scheduled_at", (clinica_id, ini, fim, so_abertas))
    return [{"id": str(r["id"]), "data": r["scheduled_at"].strftime("%d/%m/%Y") if r.get("scheduled_at") else "",
             "pet": r.get("pet_name") or "", "especie": r.get("species") or "", "tutor": r.get("tutor_name") or "",
             "procedimento": r.get("procedure") or "", "valor": r.get("amount") or 0, "valor_txt": brl(r.get("amount") or 0),
             "pago": r["paid_at"].strftime("%d/%m/%Y") if r.get("paid_at") else "", "forma": r.get("payment_method") or ""}
            for r in rows]


def marcar_pagas(clinica_id, ids, forma=""):
    _init()
    ids = [i for i in ids if db._uuid_or_none(i)]
    if not ids:
        raise ValueError("Marque as fichas que foram pagas.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.anesthesia_billing set paid_at=current_date, payment_method=%s, updated_at=now(),
                             updated_by=%s where clinic_id=%s::uuid and case_id = any(%s::uuid[]) and paid_at is null""",
                        ((forma or "").strip()[:40] or None, usuario_atual() or None, clinica_id, ids))
            n = cur.rowcount
        conn.commit()
    return n


def register_clinicas_atendidas_routes(app):

    def _periodo():
        hoje = date.today()
        ini = db._parse_date(request.args.get("ini")) or hoje.replace(day=1)
        fim = db._parse_date(request.args.get("fim")) or hoje
        return ini, fim

    @app.route("/clinicas-atendidas", methods=["GET", "POST"])
    def clinicas_atendidas():
        if request.method == "POST":
            try:
                cid = salvar(request.form, request.form.get("id") or None)
                flash("Clínica salva.", "success")
                return redirect(url_for("clinicas_atendidas_ver", clinica_id=cid))
            except ValueError as e:
                flash(str(e), "warning")
        lista = listar()
        return render_template("clinicas_atendidas.html", lista=lista,
                               total_aberto=brl(sum(float(c["aberto"] or 0) for c in lista)))

    @app.route("/clinicas-atendidas/<clinica_id>", methods=["GET", "POST"])
    def clinicas_atendidas_ver(clinica_id):
        c = get(clinica_id)
        if not c:
            abort(404)
        if request.method == "POST":
            try:
                if request.form.get("acao") == "pagar":
                    n = marcar_pagas(clinica_id, request.form.getlist("fichas"), request.form.get("forma"))
                    flash(f"{n} ficha(s) marcada(s) como paga(s).", "success")
                elif request.form.get("acao") == "alternar":
                    with db._pg_conn() as conn:
                        with conn.cursor() as cur:
                            cur.execute("update public.partner_clinics set active = not active where id=%s::uuid", (clinica_id,))
                        conn.commit()
                else:
                    salvar(request.form, clinica_id)
                    flash("Dados da clínica salvos.", "success")
            except ValueError as e:
                flash(str(e), "warning")
            return redirect(request.full_path)
        ini, fim = _periodo()
        fichas = fichas_da_clinica(clinica_id, ini, fim)
        abertas = [f for f in fichas if not f["pago"]]
        total_aberto = sum(float(f["valor"]) for f in abertas)
        from .aparencia import nome_clinica
        quem = nome_clinica()
        linhas = "\n".join(f"• {f['data']} · {f['pet'].title()} ({f['procedimento']}) · {f['valor_txt']}" for f in abertas)
        texto = (f"Olá{', ' + c['contato'].split(' ')[0] if c['contato'] else ''}! Segue o extrato das anestesias na {c['nome']} "
                 f"({ini.strftime('%d/%m')} a {fim.strftime('%d/%m/%Y')}):\n{linhas}\n\nTotal a pagar: {brl(total_aberto)}\n— {quem}")
        fone = "".join(ch for ch in c["fone"] if ch.isdigit())
        if len(fone) in (10, 11):
            fone = "55" + fone
        return render_template("clinicas_atendidas_ver.html", c=c, fichas=fichas, ini=ini, fim=fim,
                               total=brl(sum(float(f["valor"]) for f in fichas)), total_aberto=brl(total_aberto),
                               n_abertas=len(abertas), zap=f"https://wa.me/{fone}?text={quote(texto)}" if len(fone) >= 12 else
                               f"https://wa.me/?text={quote(texto)}", imprimir=request.args.get("imprimir") == "1", quem=quem,
                               hoje=date.today().strftime("%d/%m/%Y"))

    @app.route("/anestesia/<caso_id>/clinica", methods=["POST"])
    def anestesia_clinica(caso_id):
        try:
            salvar_ficha(caso_id, request.form)
            flash("Clínica e valor da ficha salvos.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        except Exception:
            log.exception("clínica atendida: falha ao salvar na ficha")
            flash("Não foi possível salvar.", "danger")
        return redirect(url_for("anestesia_ver", caso_id=caso_id) + "#cobranca")
