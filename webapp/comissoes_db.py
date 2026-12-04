"""
webapp/comissoes_db.py — Comissões dos profissionais (veterinários e equipe).

A clínica define quanto cada profissional ganha (percentual ou valor fixo, com regra padrão e
regras por tipo de item) e o sistema calcula sozinho, a partir do que foi atendido e PAGO no
período. O que foi atendido e ainda não pago aparece separado ("a receber"), sem somar.

De onde vem cada linha do extrato
  * Tickets (public.tickets / ticket_items): só record_type 'ticket' (orçamento fica fora),
    status 'paid' conta; 'pending' vai para "a receber"; cancelado e rascunho ficam fora.
    Quem fez o item: source_payload.profissional_id (campo "Profissional" da linha do ticket);
    sem isso, o veterinário do ticket (tickets.veterinarian) casado pelo nome com a Equipe.
  * Cirurgias: a linha "Cirurgia ..." do ticket gerado pelo bloco cirúrgico vira uma linha
    para cada pessoa da equipe cirúrgica (public.surgical_team): cirurgião → Cirurgia,
    anestesista → Anestesia, demais → Auxiliar de cirurgia. Cirurgia com alta e sem ticket
    entra em "a receber".
  * Banho e tosa (public.petshop_services): pago (paid_at) conta; feito e não pago vai para
    "a receber". Profissional: staff_member_id (escolhido na tela de Banho e tosa); sem ele,
    o único tosador(a) ativo da Equipe, se houver só um.
  * Pacotes de banho e tosa (webapp/pacotes_db.py): a linha "Pacote de banho e tosa" do ticket
    da venda NÃO gera comissão. Cada sessão feita (em andamento, pronta ou entregue) gera a
    comissão do tosador sobre o valor proporcional da sessão (preço do pacote / nº de sessões)
    mais o valor extra cobrado à parte, se houver. Conta como paga quando o ticket do pacote
    está pago (e o extra também); senão vai para "a receber".

Tabelas novas: public.commission_rules (uma linha por profissional) e
public.commission_closings (fechamentos lançados no Contas a pagar, para não lançar duas vezes).
"""

import calendar
import csv
import io
import json
import re
import unicodedata
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from . import db

# ─── Tipos de item ────────────────────────────────────────────────────────────
TIPOS = [
    ("consulta", "Consulta"),
    ("procedimento", "Procedimento / serviço"),
    ("vacina", "Vacina"),
    ("exame", "Exame"),
    ("produto", "Produto / medicamento vendido"),
    ("cirurgia", "Cirurgia (como cirurgião)"),
    ("anestesia", "Anestesia (como anestesista)"),
    ("auxiliar_cirurgia", "Auxiliar de cirurgia"),
    ("banho_tosa", "Banho e tosa"),
    ("internamento", "Internamento / diária"),
    ("outros", "Outros"),
]
NOME_TIPO = dict(TIPOS)

# Classificação pela descrição do item (sem acento, minúsculas). A PRIMEIRA regra que casar
# vence, então a ordem importa: "anestesia para cirurgia" é anestesia; "retorno de vacina" é
# vacina. Para ajustar, basta incluir/mexer nas expressões abaixo.
REGRAS_CLASSIFICACAO = [
    ("anestesia", r"anestes|sedac|\bmpa\b|bloqueio anest|intubac"),
    ("cirurgia", r"cirurg|castrac|orquiect|ovariosalping|ovariohister|\bovh\b|mastectom|caudectom|"
                 r"enucleac|cesar|exerese|nodulectom|herniorraf|osteossintese|amputac|esplenectom|"
                 r"cistotom|enterotom|gastrotom|laparotom|piometra|correcao de entropio|flap"),
    ("internamento", r"internac|internam|diaria|hospedagem|\buti\b|observacao clinica|pernoite"),
    ("vacina", r"vacina|\bv[3-5]\b|\bv8\b|\bv10\b|\bv11\b|antirrab|polivalente|quadrupla|quintupla|"
               r"triplice felina|leishmune|giardia"),
    ("exame", r"exame|hemograma|bioquim|raio|\brx\b|radiograf|ultrass|\busg\b|ecocardio|eletrocardio|"
              r"\becg\b|urinal|urina|parasitol|copropar|citolog|histopat|teste rapido|\bsnap\b|"
              r"glicemia|perfil|cultura|antibiograma|tomograf|raspado|swab|pcr|sorolog|fruto?samina|"
              r"\bfiv\b|\bfelv\b|cinomose teste|aferic"),
    ("banho_tosa", r"\bbanho|\btosa|hidratacao de pel|desembolo|corte de unha|escovacao de pel"),
    ("consulta", r"consulta|retorno|teleconsulta|atendimento|avaliacao|plantao|emergencia|urgencia"),
    ("procedimento", r"aplicac|medicac|curativo|limpeza|sutura|drenag|fluidoterap|sondagem|coleta|"
                     r"microchip|eutanas|tartarectom|profilaxia|retirada de ponto|nebuliz|acupuntura|"
                     r"fisioterap|procedimento|vermifug|ozonio|laserterap|transfus|cateter|"
                     r"lavagem|enema|bandagem|imobiliz|biopsia|puncao|cistocentese"),
]
_REGRAS_RE = [(t, re.compile(p)) for t, p in REGRAS_CLASSIFICACAO]

# Papéis da equipe cirúrgica (cirurgia_db.FUNCOES) → tipo de comissão.
PAPEL_TIPO = {"cirurgiao": "cirurgia", "anestesista": "anestesia"}   # o resto: auxiliar_cirurgia
PAPEL_NOME = {"cirurgiao": "cirurgião(ã)", "anestesista": "anestesista", "aux_anestesia": "auxiliar de anestesia",
              "auxiliar": "auxiliar", "instrumentador": "instrumentador(a)", "volante": "volante"}

MODOS = ("pct", "fixo", "nenhum")
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro",
         "outubro", "novembro", "dezembro"]
CATEGORIA_CONTA = "Comissões"

_PRONTO = False


def _init():
    global _PRONTO
    if _PRONTO:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.commission_rules (
                    team_member_id uuid primary key,
                    active boolean not null default true,
                    default_mode text not null default 'nenhum' check (default_mode in ('pct', 'fixo', 'nenhum')),
                    default_value numeric(12,2) not null default 0,
                    base text not null default 'liquido' check (base in ('liquido', 'bruto')),
                    by_type jsonb not null default '{}'::jsonb,
                    notes text,
                    updated_by text,
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("alter table public.commission_rules enable row level security")
            cur.execute("""
                create table if not exists public.commission_closings (
                    id uuid primary key default gen_random_uuid(),
                    team_member_id uuid not null,
                    member_name text not null,
                    period_start date not null,
                    period_end date not null,
                    kind text not null default 'fechamento' check (kind in ('fechamento', 'ajuste')),
                    amount numeric(12,2) not null,
                    base_amount numeric(12,2),
                    items_count integer,
                    payable_id uuid,
                    closed_by text,
                    closed_at timestamptz not null default now(),
                    notes text
                )
            """)
            cur.execute("alter table public.commission_closings enable row level security")
            cur.execute("""create unique index if not exists commission_closings_unico
                             on public.commission_closings (team_member_id, period_start, period_end)
                          where kind = 'fechamento'""")
            cur.execute("create index if not exists commission_closings_periodo "
                        "on public.commission_closings (period_start, period_end)")
            # Banho e tosa: quem fez o serviço (opcional).
            cur.execute("alter table if exists public.petshop_services add column if not exists staff_member_id uuid")
        conn.commit()
    _PRONTO = True


# ─── Utilidades ───────────────────────────────────────────────────────────────
_D2 = Decimal("0.01")


def _dec(v):
    if v is None:
        return Decimal(0)
    if isinstance(v, Decimal):
        return v
    try:
        return Decimal(str(v))
    except InvalidOperation:
        return Decimal(0)


def _r2(v):
    return _dec(v).quantize(_D2, rounding=ROUND_HALF_UP)


def brl(v):
    """1234.5 → '1.234,50'."""
    return f"{_r2(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def num_txt(v):
    """Percentual/valor para mostrar sem zeros sobrando: 30 → '30'; 12.5 → '12,5'."""
    d = _r2(v)
    t = f"{d:.2f}".rstrip("0").rstrip(".")
    return t.replace(".", ",")


def valor_form(texto):
    t = (texto or "").strip().replace("R$", "").replace("%", "").replace(" ", "")
    if not t:
        return Decimal(0)
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        v = Decimal(t)
    except InvalidOperation:
        raise ValueError(f"Valor inválido: {texto}. Ex.: 30 ou 150,00")
    if v < 0:
        raise ValueError("O valor não pode ser negativo.")
    return v.quantize(_D2)


def sem_acento(txt):
    t = unicodedata.normalize("NFKD", (txt or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


_TITULOS = {"dr", "dra", "drª", "doutor", "doutora", "mv", "m", "v", "vet", "medico", "medica", "veterinario",
            "veterinaria"}


def nome_chave(nome):
    """'Dra. Camila Andrade' → 'camila andrade' (sem acento, sem título, sem pontuação)."""
    t = re.sub(r"[^a-z0-9 ]", " ", sem_acento(nome).replace("ª", "a"))
    partes = t.split()
    while partes and partes[0] in _TITULOS:
        partes.pop(0)
    return " ".join(partes)


def classificar_item(descricao, item_type=""):
    """Tipo de comissão do item do ticket. Produto marcado como 'produto' é sempre produto."""
    tipo = (item_type or "").strip().lower()
    if tipo == "produto":
        return "produto"
    d = sem_acento(descricao)
    for t, rx in _REGRAS_RE:
        if rx.search(d):
            return t
    if tipo == "petshop":
        return "outros"
    return "outros"


def periodo(mes="", ini="", fim=""):
    """(inicio, fim, info). Período livre (ini/fim) ou mês 'AAAA-MM' (padrão: mês atual)."""
    hoje = date.today()
    di, df = db._parse_date(ini) if ini else None, db._parse_date(fim) if fim else None
    if di and df:
        if df < di:
            di, df = df, di
        if (df - di).days > 400:
            df = di + timedelta(days=400)
        mensal = di.day == 1 and df == date(di.year, di.month, calendar.monthrange(di.year, di.month)[1])
        info = {"mes": di.strftime("%Y-%m"), "ini": di.isoformat(), "fim": df.isoformat(), "livre": not mensal,
                "mensal": mensal,
                "label": (f"{MESES[di.month - 1]} de {di.year}" if mensal
                          else f"{di.strftime('%d/%m/%Y')} a {df.strftime('%d/%m/%Y')}"),
                "curto": (f"{di.month:02d}/{di.year}" if mensal
                          else f"{di.strftime('%d/%m/%Y')} a {df.strftime('%d/%m/%Y')}")}
        return di, df, info
    try:
        ano, m = (int(x) for x in (mes or "").split("-")[:2])
        if not 1 <= m <= 12 or not 2000 <= ano <= 2100:
            raise ValueError
    except (ValueError, TypeError):
        ano, m = hoje.year, hoje.month
    di = date(ano, m, 1)
    df = date(ano, m, calendar.monthrange(ano, m)[1])
    ant = (di - timedelta(days=1)).strftime("%Y-%m")
    prox = (df + timedelta(days=1)).strftime("%Y-%m")
    return di, df, {"mes": di.strftime("%Y-%m"), "ini": di.isoformat(), "fim": df.isoformat(), "livre": False,
                    "mensal": True, "label": f"{MESES[m - 1]} de {ano}", "curto": f"{m:02d}/{ano}",
                    "anterior": ant, "proximo": prox, "atual": di.year == hoje.year and di.month == hoje.month}


# ─── Equipe e regras ──────────────────────────────────────────────────────────
def _equipe():
    from . import equipe_db
    equipe_db._init()
    rows = db._pg_fetchall("select id, name, roles, crmv, crmv_uf, active from public.team_members")
    membros = {}
    por_nome, por_parcial, por_crmv = {}, {}, {}
    parcial_dup = set()
    for r in rows:
        mid = str(r["id"])
        membros[mid] = {"id": mid, "nome": r["name"], "funcoes": list(r.get("roles") or []), "ativo": r["active"]}
        k = nome_chave(r["name"])
        if k:
            por_nome.setdefault(k, mid)
            partes = k.split()
            if len(partes) >= 2:
                pk = partes[0] + " " + partes[-1]
                if pk in por_parcial and por_parcial[pk] != mid:
                    parcial_dup.add(pk)
                por_parcial[pk] = mid
        crmv = re.sub(r"\D", "", r.get("crmv") or "")
        if crmv:
            por_crmv.setdefault(crmv, mid)
    for pk in parcial_dup:
        por_parcial.pop(pk, None)
    return {"membros": membros, "por_nome": por_nome, "por_parcial": por_parcial, "por_crmv": por_crmv}


def casar_nome(eq, nome, crmv=""):
    """Id do profissional da Equipe com esse nome (ou CRMV). None se não achar."""
    k = nome_chave(nome)
    if k and k in eq["por_nome"]:
        return eq["por_nome"][k]
    partes = k.split()
    if len(partes) >= 2:
        pk = partes[0] + " " + partes[-1]
        if pk in eq["por_parcial"]:
            return eq["por_parcial"][pk]
    c = re.sub(r"\D", "", crmv or "")
    if c and c in eq["por_crmv"]:
        return eq["por_crmv"][c]
    return None


def _map_regra(r):
    tipos = r.get("by_type") or {}
    if isinstance(tipos, str):
        try:
            tipos = json.loads(tipos)
        except ValueError:
            tipos = {}
    limpos = {}
    for t, v in tipos.items():
        if t in NOME_TIPO and isinstance(v, dict) and v.get("modo") in MODOS:
            limpos[t] = {"modo": v["modo"], "valor": _r2(v.get("valor") or 0)}
    return {"ativo": bool(r.get("active")), "modo": r.get("default_mode") or "nenhum",
            "valor": _r2(r.get("default_value") or 0), "base": r.get("base") or "liquido",
            "tipos": limpos, "obs": r.get("notes") or "",
            "atualizado_por": r.get("updated_by") or "",
            "atualizado_em": r["updated_at"].strftime("%d/%m/%Y %H:%M") if r.get("updated_at") else ""}


def regras():
    _init()
    return {str(r["team_member_id"]): _map_regra(r)
            for r in db._pg_fetchall("select * from public.commission_rules")}


def regra(pid):
    _init()
    if not db._uuid_or_none(pid):
        return None
    r = db._pg_fetchone("select * from public.commission_rules where team_member_id = %s::uuid", (pid,))
    return _map_regra(r) if r else None


def regra_txt(modo, valor):
    if modo == "pct":
        return f"{num_txt(valor)}%"
    if modo == "fixo":
        return f"R$ {brl(valor)} por item"
    return "sem comissão"


def resumo_regra(rg):
    """Texto curto da regra para listas: 'Padrão 10% · Consulta 30% · Cirurgia 40%'."""
    if not rg:
        return "Sem regra"
    if not rg["ativo"]:
        return "Comissão desativada"
    partes = [f"Padrão {regra_txt(rg['modo'], rg['valor'])}"]
    for t, _ in TIPOS:
        v = rg["tipos"].get(t)
        if v:
            partes.append(f"{NOME_TIPO[t].split(' (')[0]} {regra_txt(v['modo'], v['valor'])}")
    if rg["base"] == "bruto":
        partes.append("sobre o bruto")
    return " · ".join(partes)


def salvar_regra(pid, form, usuario=""):
    _init()
    if not db._uuid_or_none(pid):
        raise ValueError("Profissional não encontrado.")
    modo = form.get("modo") or "nenhum"
    if modo not in MODOS:
        raise ValueError("Escolha a regra padrão.")
    valor = valor_form(form.get("valor")) if modo != "nenhum" else Decimal(0)
    if modo == "pct" and valor > 100:
        raise ValueError("O percentual padrão vai de 0 a 100.")
    if modo != "nenhum" and valor <= 0:
        raise ValueError("Informe o valor da regra padrão (ou escolha 'sem comissão').")
    tipos = {}
    for t, nome in TIPOS:
        m = form.get(f"modo_{t}") or ""
        if m not in MODOS:
            continue                      # usa a padrão
        v = valor_form(form.get(f"valor_{t}")) if m != "nenhum" else Decimal(0)
        if m == "pct" and v > 100:
            raise ValueError(f"{nome}: o percentual vai de 0 a 100.")
        if m != "nenhum" and v <= 0:
            raise ValueError(f"{nome}: informe o valor (ou deixe 'usar a padrão').")
        tipos[t] = {"modo": m, "valor": str(v)}
    base = "bruto" if form.get("base") == "bruto" else "liquido"
    ativo = form.get("ativo") == "1"
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                insert into public.commission_rules
                    (team_member_id, active, default_mode, default_value, base, by_type, notes, updated_by, updated_at)
                values (%s::uuid, %s, %s, %s, %s, %s::jsonb, %s, %s, now())
                on conflict (team_member_id) do update
                   set active = excluded.active, default_mode = excluded.default_mode,
                       default_value = excluded.default_value, base = excluded.base, by_type = excluded.by_type,
                       notes = excluded.notes, updated_by = excluded.updated_by, updated_at = now()
            """, (pid, ativo, modo, valor, base, json.dumps(tipos), (form.get("obs") or "").strip()[:500] or None,
                  usuario or None))
        conn.commit()


def aplicar_regra(rg, tipo, bruto, liquido, qtd=1):
    """(comissão, base usada, texto da regra). Regra do tipo sobrepõe a padrão."""
    if not rg:
        return Decimal(0), _r2(liquido), "Sem regra de comissão"
    base = _r2(bruto if rg["base"] == "bruto" else liquido)
    if not rg["ativo"]:
        return Decimal(0), base, "Comissão desativada"
    especifica = rg["tipos"].get(tipo)
    r = especifica or {"modo": rg["modo"], "valor": rg["valor"]}
    origem = NOME_TIPO.get(tipo, "").split(" (")[0] if especifica else "Padrão"
    if r["modo"] == "pct":
        com = _r2(base * r["valor"] / 100) if base > 0 else Decimal(0)
        txt = f"{origem}: {num_txt(r['valor'])}%" + (" do bruto" if rg["base"] == "bruto" else "")
    elif r["modo"] == "fixo":
        q = max(1, int(qtd or 1))
        com = _r2(r["valor"] * q) if base > 0 else Decimal(0)
        txt = f"{origem}: R$ {brl(r['valor'])}" + (f" × {q}" if q > 1 else " por item")
    else:
        com, txt = Decimal(0), f"{origem}: sem comissão"
    return com, base, txt


# ─── Cálculo ──────────────────────────────────────────────────────────────────
def _tosador_unico(eq):
    tos = [m for m in eq["membros"].values() if m["ativo"] and "tosador" in m["funcoes"]]
    return tos[0]["id"] if len(tos) == 1 else None


def _linhas(inicio, fim, eq):
    """Todas as linhas (pagas e a receber) do período, já com o profissional resolvido."""
    linhas = []

    # 1) Itens de tickets (pagos e pendentes). Orçamento, rascunho e cancelado ficam fora.
    itens = db._pg_fetchall("""
        select ti.id as item_id, ti.description, ti.item_type, ti.quantity, ti.unit_price, ti.discount,
               ti.subtotal, ti.source_payload, t.id as ticket_id, t.ticket_date, t.veterinarian, t.status,
               c.name as tutor, a.name as pet, t.client_id
          from public.ticket_items ti
          join public.tickets t on t.id = ti.ticket_id
     left join public.clients c on c.id = t.client_id
     left join public.animals a on a.id = t.animal_id
         where t.ticket_date between %s and %s
           and coalesce(t.record_type, 'ticket') = 'ticket'
           and t.status in ('paid', 'pending')
         order by t.ticket_date, t.created_at, ti.created_at
    """, (inicio, fim))
    # Venda de pacote de banho e tosa: a comissão vem das sessões (bloco 3), não da venda.
    try:
        from . import pacotes_db
        pacotes_db._init()
        tickets_pacote = {str(r["ticket_id"]) for r in db._pg_fetchall(
            "select ticket_id from public.petshop_packages where ticket_id is not null")}
    except Exception:
        tickets_pacote = set()
    itens = [r for r in itens if not (str(r["ticket_id"]) in tickets_pacote
                                      and sem_acento(r.get("description") or "").startswith("pacote"))]
    ticket_ids = list({str(r["ticket_id"]) for r in itens})
    casos, equipe_caso = {}, {}
    if ticket_ids:
        try:
            for c in db._pg_fetchall("select id, ticket_id, procedure from public.surgical_cases "
                                     "where ticket_id::text = any(%s)", (ticket_ids,)):
                casos[str(c["ticket_id"])] = c
            if casos:
                ids = [str(c["id"]) for c in casos.values()]
                for m in db._pg_fetchall("select case_id, role, name, crmv from public.surgical_team "
                                         "where case_id::text = any(%s) order by created_at", (ids,)):
                    equipe_caso.setdefault(str(m["case_id"]), []).append(m)
        except Exception:
            casos, equipe_caso = {}, {}          # bloco cirúrgico ainda não criado nesta base
    for r in itens:
        payload = r.get("source_payload") or {}
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except ValueError:
                payload = {}
        qtd = int(r.get("quantity") or 1)
        bruto = _dec(r.get("unit_price")) * qtd
        liquido = _dec(r.get("subtotal"))
        tipo = classificar_item(r.get("description"), r.get("item_type"))
        pid = payload.get("profissional_id") if isinstance(payload, dict) else None
        pid = pid if pid in eq["membros"] else None
        quem_txt = ""
        if pid:
            quem_txt = "escolhido na linha do ticket"
        else:
            pid = casar_nome(eq, r.get("veterinarian") or "")
            quem_txt = "veterinário do ticket" if pid else ""
        tid = str(r["ticket_id"])
        base = {"origem": "ticket", "ticket_id": tid, "chave": "ti:" + str(r["item_id"]), "data": r["ticket_date"], "pet": r.get("pet") or "",
                "tutor": r.get("tutor") or "", "descricao": r.get("description") or "", "qtd": qtd,
                "bruto": _r2(bruto), "liquido": _r2(liquido), "pago": r["status"] == "paid",
                "nome_informado": r.get("veterinarian") or "", "id_cliente": str(r.get("client_id") or "")}
        caso = casos.get(tid)
        time_caso = equipe_caso.get(str(caso["id"])) if caso else None
        if caso and time_caso and tipo == "cirurgia":
            # Linha da cirurgia: uma comissão para cada pessoa da equipe cirúrgica.
            base["caso_id"] = str(caso["id"])
            for m in time_caso:
                papel = m.get("role") or ""
                mid = casar_nome(eq, m.get("name") or "", m.get("crmv") or "")
                linhas.append({**base, "tipo": PAPEL_TIPO.get(papel, "auxiliar_cirurgia"), "profissional_id": mid,
                               "papel": PAPEL_NOME.get(papel, papel), "nome_informado": m.get("name") or "",
                               "quem": f"equipe da cirurgia ({PAPEL_NOME.get(papel, papel)})", "qtd": 1})
            continue
        if caso:
            base["caso_id"] = str(caso["id"])
        linhas.append({**base, "tipo": tipo, "profissional_id": pid, "quem": quem_txt})

    # 2) Cirurgias com alta e sem ticket: atendidas, ainda não cobradas (a receber).
    try:
        sem_ticket = db._pg_fetchall("""
            select c.id, c.procedure, c.price, c.scheduled_at, c.finished_at, c.pet_name, c.tutor_name, c.client_id
              from public.surgical_cases c
             where c.ticket_id is null and c.status in ('recuperacao', 'alta') and coalesce(c.price, 0) > 0
               and coalesce(c.finished_at, c.scheduled_at)::date between %s and %s
        """, (inicio, fim))
        if sem_ticket:
            ids = [str(c["id"]) for c in sem_ticket]
            tm = {}
            for m in db._pg_fetchall("select case_id, role, name, crmv from public.surgical_team "
                                     "where case_id::text = any(%s) order by created_at", (ids,)):
                tm.setdefault(str(m["case_id"]), []).append(m)
            for c in sem_ticket:
                quando = (c.get("finished_at") or c.get("scheduled_at"))
                for m in tm.get(str(c["id"]), []):
                    papel = m.get("role") or ""
                    linhas.append({
                        "origem": "cirurgia", "caso_id": str(c["id"]), "ticket_id": "", "chave": "c:" + str(c["id"]),
                        "data": quando.date() if hasattr(quando, "date") else quando,
                        "pet": c.get("pet_name") or "", "tutor": c.get("tutor_name") or "",
                        "descricao": f"Cirurgia: {c.get('procedure') or ''} (sem ticket)", "qtd": 1,
                        "bruto": _r2(c["price"]), "liquido": _r2(c["price"]), "pago": False,
                        "tipo": PAPEL_TIPO.get(papel, "auxiliar_cirurgia"),
                        "profissional_id": casar_nome(eq, m.get("name") or "", m.get("crmv") or ""),
                        "papel": PAPEL_NOME.get(papel, papel), "nome_informado": m.get("name") or "",
                        "quem": f"equipe da cirurgia ({PAPEL_NOME.get(papel, papel)})",
                        "id_cliente": str(c.get("client_id") or "")})
    except Exception:
        pass

    # 3) Banho e tosa.
    try:
        banhos = db._pg_fetchall("""
            select s.id, s.service_date, s.pet_name, s.tutor_name, s.services, s.price, s.status, s.paid_at,
                   s.staff_member_id, s.client_id, s.package_id, s.package_value, t.status as pacote_ticket
              from public.petshop_services s
         left join public.petshop_packages p on p.id = s.package_id
         left join public.tickets t on t.id = p.ticket_id
             where s.service_date between %s and %s and s.status <> 'cancelado'
               and ((s.package_id is null and coalesce(s.price, 0) > 0
                     and (s.paid_at is not null or s.status in ('andamento', 'pronto', 'entregue')))
                 or (s.package_id is not null and s.status in ('andamento', 'pronto', 'entregue')))
             order by s.service_date, s.start_time nulls last
        """, (inicio, fim))
    except Exception:
        banhos = []
    unico = _tosador_unico(eq)
    for b in banhos:
        sid = str(b["staff_member_id"]) if b.get("staff_member_id") else None
        if sid and sid in eq["membros"]:
            pid, quem = sid, "escolhido no banho e tosa"
        elif unico:
            pid, quem = unico, "único tosador(a) da equipe"
        else:
            pid, quem = None, ""
        valor, pago = _dec(b.get("price")), b.get("paid_at") is not None
        desc = "Banho e tosa: " + ", ".join(b.get("services") or [])
        if b.get("package_id"):
            # Sessão de pacote: valor proporcional da sessão (+ extra cobrado à parte).
            extra = valor
            valor = _dec(b.get("package_value")) + extra
            pago = b.get("pacote_ticket") == "paid" and (extra <= 0 or b.get("paid_at") is not None)
            desc += " (sessão de pacote)"
        linhas.append({
            "origem": "banho", "banho_id": str(b["id"]), "ticket_id": "", "chave": "b:" + str(b["id"]), "data": b["service_date"],
            "pet": b.get("pet_name") or "", "tutor": b.get("tutor_name") or "",
            "descricao": desc, "qtd": 1,
            "bruto": _r2(valor), "liquido": _r2(valor), "pago": pago,
            "tipo": "banho_tosa", "profissional_id": pid, "quem": quem, "nome_informado": "",
            "id_cliente": str(b.get("client_id") or "")})
    return linhas


def _fechamentos(inicio, fim, membro=None):
    from . import gestao_db
    gestao_db._init_contas()
    sql = """select f.*, p.id as conta_existe, p.paid_at as conta_paga_em, p.due_date as conta_vencimento
               from public.commission_closings f
          left join public.payables p on p.id = f.payable_id
              where f.period_start = %s and f.period_end = %s"""
    params = [inicio, fim]
    if membro:
        sql += " and f.team_member_id = %s::uuid"
        params.append(membro)
    out = {}
    for r in db._pg_fetchall(sql + " order by f.closed_at", tuple(params)):
        out.setdefault(str(r["team_member_id"]), []).append(r)
    return out


def calcular(inicio, fim, membro=None):
    """Relatório do período. membro = id do profissional (só ele) ou None (todos)."""
    _init()
    eq = _equipe()
    rg = regras()
    linhas = _linhas(inicio, fim, eq)
    fech = _fechamentos(inicio, fim, membro)
    profs = {}
    sem_prof = []

    def prof(mid):
        if mid not in profs:
            m = eq["membros"].get(mid) or {"nome": "?", "funcoes": [], "ativo": False}
            r = rg.get(mid)
            profs[mid] = {"id": mid, "nome": m["nome"], "ativo": m["ativo"], "funcoes": m["funcoes"],
                          "regra": r, "regra_txt": resumo_regra(r), "tem_regra": bool(r and r["ativo"]),
                          "itens": [], "a_receber": [], "base": Decimal(0), "comissao": Decimal(0), "qtd": 0,
                          "base_receber": Decimal(0), "comissao_receber": Decimal(0), "qtd_receber": 0,
                          "por_tipo": {}}
        return profs[mid]

    recebido = {}                  # valor pago de cada item, uma vez só (cirurgia tem várias pessoas)
    for ln in linhas:
        mid = ln.get("profissional_id")
        if ln["pago"] and not membro:
            recebido[ln["chave"]] = ln["liquido"]
        if membro and mid != membro:
            continue
        ln["tipo_nome"] = NOME_TIPO.get(ln["tipo"], ln["tipo"])
        if not mid:
            if not membro:
                ln["base"] = ln["liquido"]
                sem_prof.append(ln)
            continue
        p = prof(mid)
        com, base, txt = aplicar_regra(p["regra"], ln["tipo"], ln["bruto"], ln["liquido"], ln.get("qtd"))
        ln.update(comissao=com, base=base, regra_aplicada=txt)
        if ln["pago"]:
            p["itens"].append(ln)
            p["base"] += base
            p["comissao"] += com
            p["qtd"] += 1
            pt = p["por_tipo"].setdefault(ln["tipo"], {"tipo": ln["tipo"], "nome": ln["tipo_nome"], "qtd": 0,
                                                       "base": Decimal(0), "comissao": Decimal(0)})
            pt["qtd"] += 1
            pt["base"] += base
            pt["comissao"] += com
        else:
            p["a_receber"].append(ln)
            p["base_receber"] += base
            p["comissao_receber"] += com
            p["qtd_receber"] += 1

    # Quem tem regra ativa aparece mesmo sem itens no mês (para ver que está zerado).
    if not membro:
        for mid, r in rg.items():
            if r["ativo"] and mid in eq["membros"] and eq["membros"][mid]["ativo"]:
                prof(mid)
    elif membro in eq["membros"]:
        prof(membro)
    for mid in fech:
        if mid in eq["membros"]:
            prof(mid)

    # Fechamentos (lançados no Contas a pagar).
    for mid, p in profs.items():
        lst = fech.get(mid, [])
        validos = [f for f in lst if f.get("conta_existe")]
        p["fechamentos"] = [{
            "id": str(f["id"]), "tipo": f["kind"], "valor": _r2(f["amount"]),
            "em": f["closed_at"].strftime("%d/%m/%Y %H:%M"), "por": f.get("closed_by") or "",
            "conta_paga": f.get("conta_paga_em") is not None,
            "conta_id": str(f["conta_existe"]) if f.get("conta_existe") else "",
            "conta_paga_em": f["conta_paga_em"].strftime("%d/%m/%Y") if f.get("conta_paga_em") else "",
            "vencimento": f["conta_vencimento"].strftime("%d/%m/%Y") if f.get("conta_vencimento") else "",
        } for f in validos]
        p["conta_apagada"] = any(not f.get("conta_existe") for f in lst)
        p["fechado"] = any(f["kind"] == "fechamento" for f in validos)
        p["valor_fechado"] = sum((_r2(f["amount"]) for f in validos), Decimal(0))
        p["base"], p["comissao"] = _r2(p["base"]), _r2(p["comissao"])
        p["base_receber"], p["comissao_receber"] = _r2(p["base_receber"]), _r2(p["comissao_receber"])
        p["diferenca"] = _r2(p["comissao"] - p["valor_fechado"]) if p["fechado"] else Decimal(0)
        p["todo_pago"] = p["fechado"] and all(f["conta_paga"] for f in p["fechamentos"])
        p["por_tipo"] = sorted(p["por_tipo"].values(), key=lambda x: -x["comissao"])
        p["itens"].sort(key=lambda x: (x["data"], x["descricao"]))
        p["a_receber"].sort(key=lambda x: (x["data"], x["descricao"]))

    lista = sorted(profs.values(), key=lambda p: (-p["comissao"], p["nome"].lower()))
    total = sum((p["comissao"] for p in lista), Decimal(0))
    maior = max(lista, key=lambda p: p["comissao"]) if lista else None
    sem_pagos = [l for l in sem_prof if l["pago"]]
    return {
        "profissionais": lista,
        "total": _r2(total),
        "total_base": _r2(sum((p["base"] for p in lista), Decimal(0))),
        "total_recebido": _r2(sum(recebido.values(), Decimal(0))),
        "total_receber": _r2(sum((p["comissao_receber"] for p in lista), Decimal(0))),
        "qtd_com_comissao": sum(1 for p in lista if p["comissao"] > 0),
        "maior": maior if maior and maior["comissao"] > 0 else None,
        "fechados": sum(1 for p in lista if p["fechado"]),
        "sem_profissional": sorted(sem_prof, key=lambda x: (not x["pago"], x["data"])),
        "sem_profissional_total": _r2(sum((l["liquido"] for l in sem_pagos), Decimal(0))),
        "sem_profissional_qtd": len(sem_pagos),
    }


# ─── Fechar e lançar no Contas a pagar ────────────────────────────────────────
def _fornecedor_do_profissional(nome):
    from . import gestao_db
    gestao_db._init_fornecedores()
    k = nome_chave(nome)
    for f in db._pg_fetchall("select id, name from public.suppliers where active"):
        if nome_chave(f["name"]) == k:
            return str(f["id"]), f["name"]
    return None, nome


def _proximo_vencimento(fim):
    """Dia 5 do mês seguinte ao período."""
    m = fim.month % 12 + 1
    a = fim.year + (1 if fim.month == 12 else 0)
    return date(a, m, 5)


def vencimento_padrao(fim):
    return _proximo_vencimento(fim)


def fechar(membro, inicio, fim, info, usuario="", vencimento="", ajuste=False):
    """Lança a comissão (ou a diferença, com ajuste=True) no Contas a pagar. Devolve (valor, conta_id)."""
    _init()
    from . import gestao_db
    if not info.get("mensal"):
        raise ValueError("O fechamento é por mês. Escolha um mês no filtro.")
    rel = calcular(inicio, fim, membro)
    p = next((x for x in rel["profissionais"] if x["id"] == membro), None)
    if not p:
        raise ValueError("Profissional não encontrado.")
    if p["conta_apagada"] and not p["fechado"]:
        # A conta foi apagada no Contas a pagar: o fechamento antigo deixa de valer.
        with db._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("""delete from public.commission_closings f
                                where f.team_member_id = %s::uuid and f.period_start = %s and f.period_end = %s
                                  and not exists (select 1 from public.payables p where p.id = f.payable_id)""",
                            (membro, inicio, fim))
            conn.commit()
    if ajuste:
        if not p["fechado"]:
            raise ValueError("Este mês ainda não foi fechado.")
        valor = p["diferenca"]
        if valor <= 0:
            raise ValueError("Não há diferença a lançar.")
    else:
        if p["fechado"]:
            raise ValueError(f"A comissão de {p['nome']} em {info['curto']} já foi lançada no Contas a pagar.")
        valor = p["comissao"]
        if valor <= 0:
            raise ValueError("Não há comissão a lançar neste mês.")
    venc = db._parse_date(vencimento) if vencimento else None
    venc = venc or _proximo_vencimento(fim)
    gestao_db._init_contas()
    forn_id, forn_nome = _fornecedor_do_profissional(p["nome"])
    desc = f"Comissão {p['nome']} {info['curto']}" + (" (ajuste)" if ajuste else "")
    obs = (f"Gerado pelo relatório de comissões: {p['qtd']} itens, base R$ {brl(p['base'])}."
           if not ajuste else f"Diferença após recálculo: fechado R$ {brl(p['valor_fechado'])}, "
                              f"agora R$ {brl(p['comissao'])}.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""insert into public.payables (description, category, supplier, amount, due_date, notes, supplier_id)
                           values (%s, %s, %s, %s, %s, %s, %s) returning id""",
                        (desc, CATEGORIA_CONTA, forn_nome, valor, venc.isoformat(), obs, forn_id))
            conta_id = cur.fetchone()[0]
            cur.execute("""insert into public.commission_closings
                             (team_member_id, member_name, period_start, period_end, kind, amount, base_amount,
                              items_count, payable_id, closed_by, notes)
                           values (%s::uuid, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (membro, p["nome"], inicio, fim, "ajuste" if ajuste else "fechamento", valor, p["base"],
                         p["qtd"], conta_id, usuario or None, obs))
        conn.commit()
    return valor, str(conta_id)


# ─── Profissional por linha do ticket ─────────────────────────────────────────
def profissional_das_linhas(ticket_id, itens):
    """Coloca em cada item (de db.get_ticket) o profissional gravado no source_payload da linha.
    As linhas são casadas pela descrição, na ordem (igual ao estoque)."""
    if not ticket_id or not itens:
        return itens
    try:
        rows = db._pg_fetchall(
            "select description, source_payload from public.ticket_items where ticket_id::text = %s "
            "order by created_at, ctid", (str(ticket_id),))
    except Exception:
        return itens
    livres = [(r.get("description") or "", r.get("source_payload") or {}) for r in rows]
    for it in itens:
        for i, (desc, payload) in enumerate(livres):
            if desc == (it.get("descricao") or ""):
                if isinstance(payload, dict) and payload.get("profissional_id"):
                    it["profissional_id"] = payload.get("profissional_id")
                    it["profissional_nome"] = payload.get("profissional_nome") or ""
                livres.pop(i)
                break
    return itens


def nomes_equipe():
    """{id: nome} dos profissionais (para gravar o nome junto com o id no item do ticket)."""
    try:
        from . import equipe_db
        equipe_db._init()
        return {str(r["id"]): r["name"] for r in db._pg_fetchall("select id, name from public.team_members")}
    except Exception:
        return {}


# ─── Banho e tosa: quem fez ───────────────────────────────────────────────────
def definir_profissional_banho(servico_id, membro_id):
    _init()
    if not db._uuid_or_none(servico_id):
        raise ValueError("Serviço não encontrado.")
    membro_id = membro_id if db._uuid_or_none(membro_id) else None
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.petshop_services set staff_member_id = %s, updated_at = now() "
                        "where id = %s::uuid", (membro_id, servico_id))
        conn.commit()


# ─── Usuário logado → profissional ────────────────────────────────────────────
def membro_do_usuario(user_id):
    if not user_id:
        return None
    try:
        r = db._pg_fetchone("select team_member_id from public.users where id::text = %s", (str(user_id),))
    except Exception:
        return None
    return str(r["team_member_id"]) if r and r.get("team_member_id") else None


# ─── CSV ──────────────────────────────────────────────────────────────────────
def csv_extrato(rel, info):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Profissional", "Situação", "Data", "Pet", "Tutor", "Origem", "Ticket", "Descrição", "Tipo",
                "Qtd", "Valor bruto", "Valor líquido", "Base", "Regra aplicada", "Comissão"])
    for p in rel["profissionais"]:
        for sit, lst in (("Pago", p["itens"]), ("A receber", p["a_receber"])):
            for l in lst:
                w.writerow([p["nome"], sit, l["data"].strftime("%d/%m/%Y"), l["pet"], l["tutor"],
                            {"ticket": "Ticket", "banho": "Banho e tosa", "cirurgia": "Cirurgia"}.get(l["origem"], ""),
                            l.get("ticket_id") or "", l["descricao"]
                            + (f" ({l['papel']})" if l.get("papel") else ""), l["tipo_nome"], l["qtd"],
                            brl(l["bruto"]), brl(l["liquido"]), brl(l["base"]), l["regra_aplicada"],
                            brl(l["comissao"])])
    for l in rel.get("sem_profissional", []):
        w.writerow(["Sem profissional definido", "Pago" if l["pago"] else "A receber",
                    l["data"].strftime("%d/%m/%Y"), l["pet"], l["tutor"], l["origem"], l.get("ticket_id") or "",
                    l["descricao"], l["tipo_nome"], l["qtd"], brl(l["bruto"]), brl(l["liquido"]), brl(l["liquido"]),
                    f"informado: {l.get('nome_informado') or 'ninguém'}", "0,00"])
    w.writerow([])
    w.writerow(["Resumo " + info["label"]])
    w.writerow(["Profissional", "Itens pagos", "Base", "Comissão", "A receber (comissão)", "Lançado no Contas a pagar"])
    for p in rel["profissionais"]:
        w.writerow([p["nome"], p["qtd"], brl(p["base"]), brl(p["comissao"]), brl(p["comissao_receber"]),
                    brl(p["valor_fechado"]) if p["fechado"] else "não"])
    w.writerow(["Total", "", brl(rel["total_base"]), brl(rel["total"]), brl(rel["total_receber"]), ""])
    return "﻿" + buf.getvalue()
