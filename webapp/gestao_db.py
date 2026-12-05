"""
webapp/gestao_db.py — Agendamentos (dashboard + agenda) e contas a pagar.
"""

import calendar
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from . import db

# ─── Agendamentos ────────────────────────────────────────────────────────────
#
# Status gravados (constraint da tabela appointments) e como aparecem na tela.
STATUS_AGENDA = {
    "scheduled": ("Agendado",   "pill-blue"),
    "waiting":   ("Confirmado", "pill-soft"),
    "attended":  ("Atendido",   "pill-green"),
    "done":      ("Atendido",   "pill-green"),
    "absent":    ("Faltou",     "pill-red"),
    "cancelled": ("Cancelado",  "pill-gray"),
}
STATUS_EDITAVEIS = ("scheduled", "waiting", "attended", "absent", "cancelled")
TIPOS_AGENDA = ["Visita domiciliar", "Consulta", "Retorno", "Vacinação", "Exame", "Procedimento"]


def _hora(texto):
    texto = (texto or "").strip()
    if not texto:
        return None
    m = re.fullmatch(r"([01]?\d|2[0-3])(?:[:h]?([0-5]\d))?h?", texto.lower())   # "14" vira 14:00
    if not m:
        raise ValueError("Horário inválido. Use o formato 24h, ex.: 14:30.")
    return f"{int(m.group(1)):02d}:{m.group(2) or '00'}"


def criar_agendamento(id_cliente, id_animal, dados):
    client = db._resolve_client_pg(id_cliente)
    animal = db._resolve_animal_pg(id_animal) if id_animal else None
    if not client:
        raise ValueError("Cliente não encontrado.")
    dia = db._parse_date(dados.get("data"))
    if not dia:
        raise ValueError("Informe o dia do agendamento.")
    inicio, fim = _hora(dados.get("hora")), _hora(dados.get("hora_fim"))
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.appointments
                     (client_id, animal_id, appointment_date, start_time, end_time, agenda_type,
                      employee_name, notes, status, source)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, 'scheduled', 'manual')""",
                (client["id"], animal["id"] if animal else None, dia.isoformat(), inicio, fim,
                 (dados.get("tipo") or "").strip() or "Visita domiciliar",
                 (dados.get("profissional") or "").strip() or None,
                 (dados.get("obs") or "").strip() or None),
            )
        conn.commit()


def mudar_status_agendamento(ag_id, status):
    if status not in STATUS_EDITAVEIS or not db._uuid_or_none(ag_id):
        raise ValueError("Status inválido.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.appointments set status = %s where id = %s::uuid", (status, ag_id))
        conn.commit()


def apagar_agendamento(ag_id):
    if not db._uuid_or_none(ag_id):
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.appointments where id = %s::uuid", (ag_id,))
        conn.commit()


def _contato(r, data_txt, hora_txt):
    """Telefone do tutor + links de ligar e de WhatsApp (com mensagem de confirmação)."""
    from urllib.parse import quote
    from .aparencia import nome_clinica
    fone = (r.get("client_phone") or "").strip()
    d = re.sub(r"\D", "", fone)
    if len(d) in (10, 11):
        d = "55" + d
    if len(d) < 12:
        return {"fone": fone, "tel": "", "zap": ""}
    primeiro = (r.get("client_name") or "").split(" ")[0].title()
    pet = r.get("animal_name") or "seu pet"
    msg = (f"Olá{', ' + primeiro if primeiro else ''}! Aqui é da {nome_clinica()}. "
           f"Passando para confirmar o atendimento do(a) {pet.title()} em {data_txt}"
           + (f" às {hora_txt}" if hora_txt else "") + ". Podemos confirmar?")
    return {"fone": fone, "tel": "tel:+" + d, "zap": f"https://wa.me/{d}?text={quote(msg)}"}


def _map_ag(r):
    rotulo, classe = STATUS_AGENDA.get(r.get("status") or "scheduled", ("Agendado", "pill-blue"))
    data_txt = r["appointment_date"].strftime("%d/%m/%Y")
    hora_txt = r["start_time"].strftime("%H:%M") if r.get("start_time") else ""
    return {
        **_contato(r, data_txt, hora_txt),
        "id": str(r["id"]),
        "data": r["appointment_date"].strftime("%d/%m/%Y"),
        "data_iso": r["appointment_date"].isoformat(),
        "dia_semana": ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"][r["appointment_date"].weekday()],
        "hora": r["start_time"].strftime("%H:%M") if r.get("start_time") else "",
        "hora_fim": r["end_time"].strftime("%H:%M") if r.get("end_time") else "",
        "tipo": r.get("agenda_type") or "",
        "profissional": r.get("employee_name") or "",
        "obs": r.get("notes") or "",
        "status": r.get("status") or "scheduled",
        "status_label": rotulo, "status_classe": classe,
        "cliente": r.get("client_name") or "", "id_cliente": str(r["client_id"]),
        "animal": r.get("animal_name") or "", "id_animal": str(r["animal_id"]) if r.get("animal_id") else "",
    }


_SQL_AG = """
    select ap.*, c.name as client_name, coalesce(nullif(c.mobile, ''), c.phone) as client_phone,
           a.name as animal_name
      from public.appointments ap
      join public.clients c on c.id = ap.client_id
 left join public.animals a on a.id = ap.animal_id
"""


def dashboard_agendamentos(inicio, fim):
    """Números do período + gráfico por dia + agenda de hoje e próximos dias."""
    ini, fi = date.fromisoformat(inicio), date.fromisoformat(fim)
    cont = db._pg_fetchone(
        """select count(*) filter (where status <> 'cancelled') as agendados,
                  count(*) filter (where status = 'waiting') as confirmados,
                  count(*) filter (where status in ('attended', 'done')) as atendidos,
                  count(*) filter (where status = 'absent') as faltaram,
                  count(*) filter (where status = 'cancelled') as cancelados
             from public.appointments where appointment_date between %s and %s""",
        (inicio, fim),
    )
    por_dia = {r["d"]: r["n"] for r in db._pg_fetchall(
        """select appointment_date as d, count(*) as n from public.appointments
            where appointment_date between %s and %s and status <> 'cancelled' group by 1""",
        (inicio, fim))}
    dias = [(ini + timedelta(days=i)) for i in range((fi - ini).days + 1)]
    grafico = [{"label": d.strftime("%d"), "titulo": d.strftime("%d/%m"), "valor": por_dia.get(d, 0),
                "hoje": d == date.today()} for d in dias]
    tipos = db._pg_fetchall(
        """select coalesce(agenda_type, 'Outro') as tipo, count(*) as n from public.appointments
            where appointment_date between %s and %s and status <> 'cancelled'
            group by 1 order by 2 desc""",
        (inicio, fim),
    )
    hoje = [_map_ag(r) for r in db._pg_fetchall(
        _SQL_AG + " where ap.appointment_date = current_date order by ap.start_time nulls last, c.name")]
    proximos = [_map_ag(r) for r in db._pg_fetchall(
        _SQL_AG + """ where ap.appointment_date > current_date and ap.appointment_date <= current_date + 14
                        and ap.status not in ('cancelled')
                      order by ap.appointment_date, ap.start_time nulls last limit 40""")]
    pendentes = [_map_ag(r) for r in db._pg_fetchall(
        _SQL_AG + """ where ap.appointment_date < current_date and ap.status in ('scheduled', 'waiting')
                      order by ap.appointment_date desc limit 20""")]
    total = cont["agendados"] or 0
    return {
        "cont": cont,
        "comparecimento": round(cont["atendidos"] / (cont["atendidos"] + cont["faltaram"]) * 100)
                          if (cont["atendidos"] + cont["faltaram"]) else None,
        "grafico": grafico, "grafico_max": max([g["valor"] for g in grafico] + [1]),
        "tipos": [{"tipo": t["tipo"], "n": t["n"], "pct": round(t["n"] / total * 100) if total else 0} for t in tipos],
        "hoje": hoje, "proximos": proximos, "pendentes": pendentes,
    }


def _init_recusa_vacina():
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("alter table public.vaccinations add column if not exists return_declined_at timestamptz")
            cur.execute("alter table public.vaccinations add column if not exists return_declined_by text")
            cur.execute("alter table public.vaccinations add column if not exists return_declined_reason text")
        conn.commit()


def recusar_retorno_vacina(vacina_id, usuario="", motivo=""):
    """Tutor não quer fazer o reforço: o retorno sai da lista, do sininho e dos lembretes."""
    if not db._uuid_or_none(vacina_id):
        raise ValueError("Vacina não encontrada.")
    _init_recusa_vacina()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.vaccinations
                              set return_declined_at = now(), return_declined_by = %s, return_declined_reason = %s
                            where id = %s::uuid""",
                        (usuario or None, (motivo or "").strip()[:300] or None, vacina_id))
            if cur.rowcount != 1:
                raise ValueError("Vacina não encontrada.")
        conn.commit()


def resumo_agendamentos_hoje():
    """Para o card no Dashboard principal."""
    return db._pg_fetchone(
        """select count(*) filter (where status <> 'cancelled') as total,
                  count(*) filter (where status in ('scheduled', 'waiting')) as a_atender
             from public.appointments where appointment_date = current_date"""
    )


# ─── Contas a pagar ─────────────────────────────────────────────────────────

CATEGORIAS_DESPESA = ["Medicamentos e vacinas", "Materiais", "Combustível", "Aluguel", "Equipamentos",
                      "Impostos e taxas", "Salários", "Internet e telefone", "Marketing", "Outros"]
FORMAS_PAGAMENTO = ["Pix", "Boleto", "Dinheiro", "Cartão de débito", "Cartão de crédito", "Transferência"]

_CP_PRONTO = False


def _init_contas():
    global _CP_PRONTO
    if _CP_PRONTO:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.payables (
                    id uuid primary key default gen_random_uuid(),
                    description text not null,
                    category text,
                    supplier text,
                    amount numeric(12,2) not null check (amount >= 0),
                    due_date date not null,
                    paid_at date,
                    payment_method text,
                    notes text,
                    group_id uuid,
                    created_at timestamptz not null default now(),
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("create index if not exists idx_payables_due_date on public.payables (due_date)")
            cur.execute("alter table public.payables enable row level security")
        conn.commit()
    _CP_PRONTO = True


def _valor(texto):
    t = (texto or "").strip().replace("R$", "").replace(" ", "")
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        v = Decimal(t)
    except InvalidOperation:
        raise ValueError("Valor inválido. Ex.: 150,00")
    if v <= 0:
        raise ValueError("Informe um valor maior que zero.")
    return v.quantize(Decimal("0.01"))


def _somar_meses(d, n):
    m = d.month - 1 + n
    ano, mes = d.year + m // 12, m % 12 + 1
    return date(ano, mes, min(d.day, calendar.monthrange(ano, mes)[1]))


def criar_conta(dados):
    """Cria a conta; com 'repetir' > 1, cria uma por mês (mesmo dia de vencimento)."""
    _init_contas()
    descricao = (dados.get("descricao") or "").strip()
    if not descricao:
        raise ValueError("Informe a descrição da conta.")
    valor = _valor(dados.get("valor"))
    venc = db._parse_date(dados.get("vencimento"))
    if not venc:
        raise ValueError("Informe o vencimento.")
    try:
        repetir = max(1, min(24, int(dados.get("repetir") or 1)))
    except ValueError:
        repetir = 1
    ja_paga = dados.get("ja_paga") == "1"
    # Fornecedor cadastrado: grava o vínculo e usa o nome/categoria dele; senão, avulso (texto livre).
    forn = get_fornecedor(dados.get("fornecedor_id")) if dados.get("fornecedor_id") else None
    if forn:
        dados = dict(dados)
        dados["fornecedor"] = forn["nome"]
        dados["categoria"] = (dados.get("categoria") or "").strip() or forn["categoria"]
    else:
        _init_fornecedores()
    import uuid
    grupo = str(uuid.uuid4()) if repetir > 1 else None
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            for i in range(repetir):
                cur.execute(
                    """insert into public.payables
                         (description, category, supplier, amount, due_date, paid_at, payment_method, notes, group_id,
                          supplier_id)
                       values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (descricao + (f" ({i + 1}/{repetir})" if repetir > 1 else ""),
                     (dados.get("categoria") or "").strip() or None,
                     (dados.get("fornecedor") or "").strip() or None,
                     valor, _somar_meses(venc, i).isoformat(),
                     date.today().isoformat() if (ja_paga and i == 0) else None,
                     (dados.get("forma") or "").strip() or None if (ja_paga and i == 0) else None,
                     (dados.get("obs") or "").strip() or None, grupo, forn["id"] if forn else None),
                )
        conn.commit()
    return repetir


def pagar_conta(conta_id, forma, data_pagamento=None):
    _init_contas()
    if not db._uuid_or_none(conta_id):
        raise ValueError("Conta não encontrada.")
    dia = db._parse_date(data_pagamento) or date.today()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "update public.payables set paid_at = %s, payment_method = %s, updated_at = now() where id = %s::uuid",
                (dia.isoformat(), (forma or "").strip() or None, conta_id),
            )
        conn.commit()


def reabrir_conta(conta_id):
    _init_contas()
    if not db._uuid_or_none(conta_id):
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.payables set paid_at = null, payment_method = null, updated_at = now() "
                        "where id = %s::uuid", (conta_id,))
        conn.commit()


def apagar_conta(conta_id):
    _init_contas()
    if not db._uuid_or_none(conta_id):
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.payables where id = %s::uuid", (conta_id,))
        conn.commit()


def contas_periodo(inicio, fim):
    """Contas com vencimento no período + as vencidas de antes que seguem abertas."""
    _init_contas()
    rows = db._pg_fetchall(
        """select * from public.payables
            where due_date between %s and %s
               or (paid_at is null and due_date < %s)
            order by (paid_at is not null), due_date, description""",
        (inicio, fim, inicio),
    )
    hoje = date.today()
    contas = []
    tot = {"a_pagar": Decimal(0), "pago": Decimal(0), "vencido": Decimal(0),
           "qtd_vencidas": 0, "qtd_abertas": 0}
    for r in rows:
        paga = r["paid_at"] is not None
        vencida = not paga and r["due_date"] < hoje
        contas.append({
            "id": str(r["id"]), "descricao": r["description"], "categoria": r.get("category") or "",
            "fornecedor": r.get("supplier") or "", "valor": float(r["amount"]),
            "vencimento": r["due_date"].strftime("%d/%m/%Y"),
            "pago_em": r["paid_at"].strftime("%d/%m/%Y") if paga else "",
            "forma": r.get("payment_method") or "", "obs": r.get("notes") or "",
            "paga": paga, "vencida": vencida,
            "vence_hoje": not paga and r["due_date"] == hoje,
        })
        if paga:
            tot["pago"] += r["amount"]
        else:
            tot["a_pagar"] += r["amount"]
            tot["qtd_abertas"] += 1
            if vencida:
                tot["vencido"] += r["amount"]
                tot["qtd_vencidas"] += 1
    return contas, {k: (float(v) if isinstance(v, Decimal) else v) for k, v in tot.items()}


def despesas_por_categoria(inicio, fim):
    _init_contas()
    return db._pg_fetchall(
        """select coalesce(category, 'Outros') as categoria, sum(amount)::float as total
             from public.payables where due_date between %s and %s
            group by 1 order by 2 desc""",
        (inicio, fim),
    )


def resumo_despesas(inicio, fim, meses):
    """Totais de despesas do período (por vencimento) e por mês, para descontar
    do faturamento. `meses`: lista 'AAAA-MM' (a mesma do gráfico de faturamento)."""
    _init_contas()
    tot = db._pg_fetchone(
        """select coalesce(sum(amount), 0)::float as total,
                  coalesce(sum(amount) filter (where paid_at is not null), 0)::float as pagas
             from public.payables where due_date between %s and %s""",
        (inicio, fim),
    )
    por_mes = {r["m"]: float(r["total"]) for r in db._pg_fetchall(
        """select to_char(due_date, 'YYYY-MM') as m, sum(amount) as total
             from public.payables where to_char(due_date, 'YYYY-MM') = any(%s) group by 1""",
        (list(meses),))}
    return {"total": tot["total"], "pagas": tot["pagas"], "por_mes": por_mes}


# ─── Fornecedores ───────────────────────────────────────────────────────────
# Quem a clínica paga (distribuidora, aluguel, contador, internet...). No "Contas a
# pagar" escolhe o fornecedor e a categoria, o valor e o vencimento já vêm preenchidos;
# quem não está cadastrado entra como avulso (texto livre, como antes).

_FORN_PRONTO = False


def _init_fornecedores():
    global _FORN_PRONTO
    if _FORN_PRONTO:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.suppliers (
                    id uuid primary key default gen_random_uuid(),
                    name text not null,
                    category text,
                    document text,
                    contact_name text,
                    phone text,
                    email text,
                    pix_key text,
                    default_amount numeric(12,2),
                    due_day smallint check (due_day between 1 and 31),
                    notes text,
                    active boolean not null default true,
                    created_at timestamptz not null default now(),
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("alter table public.suppliers enable row level security")
            cur.execute("alter table public.payables add column if not exists supplier_id uuid")
        conn.commit()
    _FORN_PRONTO = True


def _map_forn(r):
    return {"id": str(r["id"]), "nome": r["name"], "categoria": r.get("category") or "",
            "documento": r.get("document") or "", "contato": r.get("contact_name") or "",
            "celular": r.get("phone") or "", "email": r.get("email") or "", "pix": r.get("pix_key") or "",
            "valor": r.get("default_amount"),
            "valor_txt": (f"{r['default_amount']:.2f}".replace(".", ",") if r.get("default_amount") is not None else ""),
            "dia": r.get("due_day") or "", "obs": r.get("notes") or "", "ativo": r.get("active", True)}


def listar_fornecedores(incluir_inativos=False):
    _init_fornecedores()
    rows = db._pg_fetchall(
        "select * from public.suppliers" + ("" if incluir_inativos else " where active") +
        " order by active desc, lower(name)")
    lista = [_map_forn(r) for r in rows]
    if lista:
        # Quanto já foi pago e o que está em aberto para cada um.
        tot = {str(r["supplier_id"]): r for r in db._pg_fetchall(
            """select supplier_id, coalesce(sum(amount) filter (where paid_at is not null), 0) pago,
                      coalesce(sum(amount) filter (where paid_at is null), 0) aberto, max(due_date) ultima
                 from public.payables where supplier_id is not null group by 1""")}
        for f in lista:
            t = tot.get(f["id"]) or {}
            f["pago"], f["aberto"], f["ultima"] = t.get("pago") or 0, t.get("aberto") or 0, t.get("ultima")
    return lista


def get_fornecedor(forn_id):
    if not db._uuid_or_none(forn_id):
        return None
    _init_fornecedores()
    r = db._pg_fetchone("select * from public.suppliers where id = %s::uuid", (forn_id,))
    return _map_forn(r) if r else None


def salvar_fornecedor(dados, forn_id=None):
    _init_fornecedores()
    nome = (dados.get("nome") or "").strip()
    if not nome:
        raise ValueError("Informe o nome do fornecedor.")
    valor = None
    if (dados.get("valor") or "").strip():
        valor = _valor(dados.get("valor"))
    dia = None
    if (dados.get("dia") or "").strip():
        try:
            dia = int(dados.get("dia"))
        except ValueError:
            dia = 0
        if not 1 <= dia <= 31:
            raise ValueError("O dia do vencimento vai de 1 a 31.")
    vals = (nome[:160], *[(dados.get(k) or "").strip()[:200] or None
                          for k in ("categoria", "documento", "contato", "celular", "email", "pix")],
            valor, dia, (dados.get("obs") or "").strip()[:1000] or None)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if forn_id and db._uuid_or_none(forn_id):
                cur.execute("""update public.suppliers set name=%s, category=%s, document=%s, contact_name=%s,
                                      phone=%s, email=%s, pix_key=%s, default_amount=%s, due_day=%s, notes=%s,
                                      updated_at=now() where id=%s::uuid""", vals + (forn_id,))
            else:
                cur.execute("""insert into public.suppliers (name, category, document, contact_name, phone, email,
                                      pix_key, default_amount, due_day, notes)
                               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", vals)
        conn.commit()


def alternar_fornecedor(forn_id):
    _init_fornecedores()
    if not db._uuid_or_none(forn_id):
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.suppliers set active = not active, updated_at = now() where id = %s::uuid",
                        (forn_id,))
        conn.commit()


# ─── Recibo de pagamento (comissão, fornecedor ou avulso) ───────────────────

_UN = ["zero", "um", "dois", "três", "quatro", "cinco", "seis", "sete", "oito", "nove", "dez", "onze", "doze",
       "treze", "quatorze", "quinze", "dezesseis", "dezessete", "dezoito", "dezenove"]
_DEZ = ["", "", "vinte", "trinta", "quarenta", "cinquenta", "sessenta", "setenta", "oitenta", "noventa"]
_CEM = ["", "cento", "duzentos", "trezentos", "quatrocentos", "quinhentos", "seiscentos", "setecentos",
        "oitocentos", "novecentos"]


def _ate_mil(n):
    if n == 0:
        return ""
    if n == 100:
        return "cem"
    c, r = divmod(n, 100)
    partes = [_CEM[c]] if c else []
    if r:
        if r < 20:
            partes.append(_UN[r])
        else:
            d, u = divmod(r, 10)
            partes.append(_DEZ[d] + (f" e {_UN[u]}" if u else ""))
    return " e ".join(partes)


def _inteiro_extenso(n):
    if n == 0:
        return "zero"
    grupos, escalas = [], [("", ""), ("mil", "mil"), ("milhão", "milhões"), ("bilhão", "bilhões")]
    i = 0
    while n > 0:
        n, g = divmod(n, 1000)
        if g:
            nome = _ate_mil(g)
            sing, plur = escalas[i]
            if i == 1:
                nome = "mil" if g == 1 else f"{nome} mil"
            elif i > 1:
                nome = f"{nome} {sing if g == 1 else plur}"
            grupos.append((g, nome))
        i += 1
    grupos.reverse()
    texto = grupos[0][1]
    for g, nome in grupos[1:]:
        texto += (" e " if (g < 100 or g % 100 == 0) else " ") + nome
    return texto


def valor_extenso(valor):
    """1234.5 → 'mil, duzentos e trinta e quatro reais e cinquenta centavos'."""
    centavos_tot = int(round(float(valor) * 100))
    reais, cent = divmod(centavos_tot, 100)
    partes = []
    if reais:
        r = _inteiro_extenso(reais)
        de = " de" if reais % 1000000 == 0 and reais >= 1000000 else ""
        partes.append(f"{r}{de} {'real' if reais == 1 else 'reais'}")
    if cent:
        partes.append(f"{_inteiro_extenso(cent)} {'centavo' if cent == 1 else 'centavos'}")
    return " e ".join(partes) or "zero reais"


def dados_recibo(conta_id):
    """Conta paga + quem recebeu (fornecedor cadastrado ou profissional da comissão)."""
    _init_contas()
    _init_fornecedores()
    if not db._uuid_or_none(conta_id):
        return None
    c = db._pg_fetchone("select * from public.payables where id = %s::uuid", (conta_id,))
    if not c:
        return None
    rec = {"nome": c.get("supplier") or "", "documento": "", "crmv": "", "tipo": "Fornecedor"}
    if c.get("supplier_id"):
        f = db._pg_fetchone("select name, document from public.suppliers where id = %s", (c["supplier_id"],))
        if f:
            rec.update(nome=f["name"], documento=f.get("document") or "")
    # Comissão: o fechamento aponta para esta conta → profissional da Equipe (nome e CRMV)
    try:
        p = db._pg_fetchone(
            """select t.name, t.crmv, t.crmv_uf from public.commission_closings f
                 join public.team_members t on t.id::text = f.team_member_id::text
                where f.payable_id = %s limit 1""", (c["id"],))
    except Exception:
        p = None
    if p:
        rec.update(nome=p["name"], tipo="Profissional",
                   crmv=(f"CRMV-{p['crmv_uf']} {p['crmv']}" if p.get("crmv") and p.get("crmv_uf") else (p.get("crmv") or "")))
    return {"id": str(c["id"]), "numero": str(c["id"])[:8].upper(), "descricao": c["description"],
            "categoria": c.get("category") or "", "valor": float(c["amount"]),
            "valor_txt": f"{float(c['amount']):,.2f}".replace(",", "X").replace(".", ",").replace("X", "."),
            "extenso": valor_extenso(c["amount"]), "paga": c.get("paid_at") is not None,
            "pago_em": c["paid_at"] if c.get("paid_at") else None, "vencimento": c["due_date"],
            "forma": c.get("payment_method") or "", "obs": c.get("notes") or "", "recebedor": rec}
