"""
webapp/doses.py — Calculadora de doses + biblioteca de fármacos da clínica / do anestesista.

Cada fármaco da biblioteca tem a dose do jeito que a pessoa trabalha:
  * dose fixa (ex.: 0,3 mg/kg) ou faixa mínima–máxima (ex.: 2 a 4 ml/kg);
  * a média da faixa é calculada sozinha;
  * o PADRÃO é escolhido pela pessoa: mínima, média, máxima ou um valor dela.
Na calculadora: peso do paciente → mg e ml de cada fármaco (mín., média, máx. e padrão).
A ficha anestésica usa a biblioteca: ao escolher o fármaco, a dose padrão, a unidade e a
concentração já vêm preenchidas (dá para mudar na hora).

Tabela public.dose_library. Endpoints doses* (área/módulo do bloco cirúrgico e anestesia).
As sugestões iniciais são opcionais (botão), marcadas para conferir antes de usar.
"""

import logging
from decimal import Decimal

from flask import flash, redirect, render_template, request, url_for

from . import db
from .extras_comum import num

log = logging.getLogger(__name__)

UNIDADES = ["mg/kg", "µg/kg", "ml/kg", "UI/kg", "mg/kg/h", "µg/kg/h", "ml/kg/h", "µg/kg/min", "mg", "ml"]
MODOS = {"min": "Mínima", "media": "Média", "max": "Máxima", "valor": "Outro valor"}
ESPECIES = ["Todas", "Cão", "Gato"]

# Sugestões para começar (referências usuais de literatura — a pessoa confere e ajusta).
SUGESTOES = [
    ("Acepromazina 0,2%", 2, "mg/kg", "0,01", "0,05", "IM / IV", "MPA"),
    ("Metadona", 10, "mg/kg", "0,2", "0,5", "IM / IV", "Analgesia / MPA"),
    ("Morfina", 10, "mg/kg", "0,2", "0,5", "IM", "Analgesia / MPA"),
    ("Dexmedetomidina", 0.5, "µg/kg", "1", "5", "IM / IV", "Sedação"),
    ("Midazolam", 5, "mg/kg", "0,2", "0,3", "IM / IV", "Co-indução"),
    ("Cetamina 10%", 100, "mg/kg", "1", "5", "IM / IV", "Indução / sedação"),
    ("Propofol 1%", 10, "mg/kg", "2", "6", "IV", "Indução (dar ao efeito)"),
    ("Meloxicam 0,2%", 2, "mg/kg", "0,1", "0,2", "SC / IV", "Anti-inflamatório"),
    ("Dipirona 50%", 500, "mg/kg", "25", "25", "IV / SC", "Analgésico"),
    ("Ringer lactato", None, "ml/kg/h", "2", "5", "IV", "Fluido transanestésico"),
]
_pronto = {"ok": False}


def _init():
    if _pronto["ok"]:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""create table if not exists public.dose_library (
                id uuid primary key default gen_random_uuid(),
                drug text not null, concentration numeric(12,4), unit text not null default 'mg/kg',
                dose_min numeric(12,4) not null, dose_max numeric(12,4),
                default_mode text not null default 'media' check (default_mode in ('min','media','max','valor')),
                default_value numeric(12,4), species text not null default 'Todas', route text, notes text,
                suggestion boolean not null default false, active boolean not null default true,
                created_at timestamptz not null default now(), updated_at timestamptz not null default now())""")
            cur.execute("alter table public.dose_library enable row level security")
        conn.commit()
    _pronto["ok"] = True


def _f(v):
    return float(v) if v is not None else None


def padrao(r):
    """Dose padrão do fármaco conforme a escolha da pessoa."""
    mn, mx = _f(r["dose_min"]), _f(r["dose_max"])
    if mx is None or mx == mn:
        return mn
    modo = r["default_mode"]
    if modo == "min":
        return mn
    if modo == "max":
        return mx
    if modo == "valor" and r.get("default_value") is not None:
        return _f(r["default_value"])
    return round((mn + mx) / 2, 4)


def _br(v):
    if v is None:
        return ""
    s = f"{v:.4f}".rstrip("0").rstrip(".")
    return s.replace(".", ",")


def _map(r):
    mn, mx = _f(r["dose_min"]), _f(r["dose_max"])
    faixa = mx is not None and mx != mn
    pd = padrao(r)
    return {"id": str(r["id"]), "farmaco": r["drug"], "conc": _f(r["concentration"]), "conc_txt": _br(_f(r["concentration"])),
            "unidade": r["unit"], "min": mn, "max": mx if faixa else None, "media": round((mn + mx) / 2, 4) if faixa else None,
            "padrao": pd, "padrao_txt": _br(pd), "modo": r["default_mode"] if faixa else "fixa",
            "modo_txt": MODOS.get(r["default_mode"], "") if faixa else "Fixa", "valor": _f(r.get("default_value")),
            "faixa_txt": (f"{_br(mn)} a {_br(mx)}" if faixa else _br(mn)) + f" {r['unit']}",
            "especie": r["species"], "via": r.get("route") or "", "obs": r.get("notes") or "",
            "sugestao": r["suggestion"], "ativo": r["active"]}


def biblioteca(so_ativos=True):
    _init()
    rows = db._pg_fetchall("select * from public.dose_library" + (" where active" if so_ativos else "")
                           + " order by lower(drug)")
    return [_map(r) for r in rows]


def por_nome():
    """Para a ficha anestésica: {nome em minúsculas: dados} (dose padrão, unidade, concentração)."""
    try:
        return {b["farmaco"].lower(): b for b in biblioteca()}
    except Exception:
        log.exception("doses: biblioteca indisponível")
        return {}


def salvar(dados, item_id=None):
    _init()
    nome = (dados.get("farmaco") or "").strip()[:160]
    if not nome:
        raise ValueError("Informe o fármaco.")
    un = dados.get("unidade") if dados.get("unidade") in UNIDADES else "mg/kg"
    mn = num(dados.get("min"), None)
    mx = num(dados.get("max"), None)
    if mn is None and mx is None:
        raise ValueError("Informe a dose (fixa ou mínima e máxima).")
    if mn is None:
        mn = mx
    if mx is not None and mx < mn:
        mn, mx = mx, mn
    modo = dados.get("modo") if dados.get("modo") in MODOS else "media"
    valor = num(dados.get("valor"), None) if modo == "valor" else None
    if modo == "valor" and valor is None:
        raise ValueError("Informe o valor que você usa como padrão.")
    conc = num(dados.get("conc"), None)
    esp = dados.get("especie") if dados.get("especie") in ESPECIES else "Todas"
    args = (nome, conc, un, mn, mx, modo, valor, esp, (dados.get("via") or "").strip()[:60] or None,
            (dados.get("obs") or "").strip()[:300] or None)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if item_id:
                cur.execute("""update public.dose_library set drug=%s, concentration=%s, unit=%s, dose_min=%s, dose_max=%s,
                                 default_mode=%s, default_value=%s, species=%s, route=%s, notes=%s, suggestion=false,
                                 updated_at=now() where id=%s::uuid""", args + (item_id,))
            else:
                cur.execute("""insert into public.dose_library (drug, concentration, unit, dose_min, dose_max, default_mode,
                                 default_value, species, route, notes) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", args)
        conn.commit()


def carregar_sugestoes():
    _init()
    existentes = {b["farmaco"].lower() for b in biblioteca(False)}
    n = 0
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            for nome, conc, un, mn, mx, via, obs in SUGESTOES:
                if nome.lower() in existentes:
                    continue
                cur.execute("""insert into public.dose_library (drug, concentration, unit, dose_min, dose_max, default_mode,
                                 route, notes, suggestion) values (%s,%s,%s,%s,%s,'media',%s,%s,true)""",
                            (nome, conc, un, num(mn), num(mx), via, obs))
                n += 1
        conn.commit()
    return n


def register_doses_routes(app):

    @app.route("/doses")
    def doses():
        lista = biblioteca(so_ativos=False)
        editar = next((b for b in lista if b["id"] == request.args.get("editar")), None)
        return render_template("doses.html", lista=lista, ativos=[b for b in lista if b["ativo"]], unidades=UNIDADES,
                               modos=MODOS, especies=ESPECIES, editar=editar, peso=request.args.get("peso") or "")

    @app.route("/doses/salvar", methods=["POST"])
    def doses_salvar():
        try:
            salvar(request.form, request.form.get("id") or None)
            flash("Fármaco salvo na biblioteca.", "success")
        except ValueError as e:
            flash(str(e), "warning")
        return redirect(url_for("doses") + "#biblioteca")

    @app.route("/doses/<item_id>/alternar", methods=["POST"])
    def doses_alternar(item_id):
        _init()
        with db._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("update public.dose_library set active = not active where id=%s::uuid", (item_id,))
            conn.commit()
        return redirect(url_for("doses") + "#biblioteca")

    @app.route("/doses/sugestoes", methods=["POST"])
    def doses_sugestoes():
        n = carregar_sugestoes()
        flash(f"{n} sugestão(ões) adicionada(s). Confira cada dose antes de usar." if n else "As sugestões já estavam na biblioteca.",
              "info")
        return redirect(url_for("doses") + "#biblioteca")
