"""
webapp/hotel_db.py — Módulo Hotelzinho.

  * Acomodações (baias, canis, gatis, suítes) com porte e diária.
  * Hospedagens: reserva → check-in → check-out (gera ticket com as diárias).
  * Diário do hotel: refeições, passeios, remédios, fotos — o tutor acompanha
    pelo portal.
"""

from datetime import date, datetime, time as dtime, timedelta
from decimal import Decimal, InvalidOperation

from . import db

STATUS = {
    "solicitado": ("Aguardando aprovação", "pill-amber"),
    "recusado":   ("Recusado",   "pill-red"),
    "reservado":  ("Reservado",  "pill-blue"),
    "hospedado":  ("Hospedado",  "pill-green"),
    "finalizado": ("Finalizado", "pill-gray"),
    "cancelado":  ("Cancelado",  "pill-red"),
}
TIPOS_ACOMODACAO = ["Baia", "Canil", "Gatil", "Suíte", "Box"]
PORTES = ["P", "M", "G", "GG", "Todos"]
TIPOS_DIARIO = [
    ("refeicao",   "Refeição",   "bi-egg-fried"),
    ("passeio",    "Passeio",    "bi-tree"),
    ("remedio",    "Remédio",    "bi-capsule"),
    ("banho",      "Banho",      "bi-droplet"),
    ("brincadeira","Brincadeira","bi-balloon-heart"),
    ("saude",      "Saúde",      "bi-heart-pulse"),
    ("recado",     "Recado",     "bi-chat-heart"),
]
FOTO_MAX = 6 * 1024 * 1024

_PRONTO = False


def _init():
    global _PRONTO
    if _PRONTO:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.hotel_rooms (
                    id uuid primary key default gen_random_uuid(),
                    name text not null,
                    kind text not null default 'Baia',
                    size text not null default 'Todos',
                    daily_rate numeric(10,2) not null default 0,
                    notes text,
                    active boolean not null default true,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.hotel_stays (
                    id uuid primary key default gen_random_uuid(),
                    client_id uuid not null references public.clients(id) on delete cascade,
                    animal_id uuid not null references public.animals(id) on delete cascade,
                    room_id uuid references public.hotel_rooms(id) on delete set null,
                    status text not null default 'reservado'
                        check (status in ('reservado', 'hospedado', 'finalizado', 'cancelado')),
                    start_date date not null,
                    start_time time,
                    end_date date not null,
                    end_time time,
                    daily_rate numeric(10,2) not null default 0,
                    extras numeric(10,2) not null default 0,
                    extras_desc text,
                    feeding text,
                    medication text,
                    belongings text,
                    behavior text,
                    notes text,
                    checked_in_at timestamptz,
                    checked_out_at timestamptz,
                    ticket_id uuid references public.tickets(id) on delete set null,
                    created_at timestamptz not null default now(),
                    check (end_date >= start_date)
                )
            """)
            cur.execute("""
                create table if not exists public.hotel_logs (
                    id uuid primary key default gen_random_uuid(),
                    stay_id uuid not null references public.hotel_stays(id) on delete cascade,
                    kind text not null default 'recado',
                    body text,
                    photo bytea,
                    photo_mime text,
                    visible_to_tutor boolean not null default true,
                    author text,
                    created_at timestamptz not null default now()
                )
            """)
            # Pedidos do Portal do Tutor: novos status 'solicitado' (aguardando
            # aprovação) e 'recusado'. Troca o CHECK só se ainda for o antigo,
            # na mesma transação (não mexe nos dados existentes).
            cur.execute("""select pg_get_constraintdef(oid) from pg_constraint
                            where conrelid = 'public.hotel_stays'::regclass
                              and conname = 'hotel_stays_status_check'""")
            row = cur.fetchone()
            atual = row[0] if row else ""
            if "solicitado" not in atual or "recusado" not in atual:
                cur.execute("alter table public.hotel_stays drop constraint if exists hotel_stays_status_check")
                cur.execute("""alter table public.hotel_stays add constraint hotel_stays_status_check
                               check (status in ('solicitado', 'reservado', 'hospedado', 'finalizado',
                                                 'cancelado', 'recusado'))""")
            for col, tipo in (("origin", "text not null default 'equipe'"), ("requested_at", "timestamptz"),
                              ("decided_at", "timestamptz"), ("decided_by", "text"), ("refusal_reason", "text")):
                cur.execute(f"alter table public.hotel_stays add column if not exists {col} {tipo}")
            cur.execute("""
                create table if not exists public.app_settings (
                    key text primary key,
                    value jsonb not null default '{}'::jsonb,
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("alter table public.app_settings enable row level security")
            cur.execute("create index if not exists idx_hotel_stays_dates on public.hotel_stays (start_date, end_date)")
            cur.execute("create index if not exists idx_hotel_stays_status on public.hotel_stays (status)")
            cur.execute("create index if not exists idx_hotel_stays_animal on public.hotel_stays (animal_id)")
            cur.execute("create index if not exists idx_hotel_logs_stay on public.hotel_logs (stay_id, created_at desc)")
            for t in ("hotel_rooms", "hotel_stays", "hotel_logs"):
                cur.execute(f"alter table public.{t} enable row level security")
        conn.commit()
    _PRONTO = True


# ─── Utilidades ──────────────────────────────────────────────────────────────

def _valor(texto, obrigatorio=False):
    t = str(texto or "").strip().replace("R$", "").replace(" ", "")
    if not t:
        if obrigatorio:
            raise ValueError("Informe o valor da diária.")
        return Decimal("0")
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        v = Decimal(t)
    except InvalidOperation:
        raise ValueError("Valor inválido. Ex.: 80,00")
    if v < 0:
        raise ValueError("O valor não pode ser negativo.")
    return v.quantize(Decimal("0.01"))


def _hora(texto):
    texto = (texto or "").strip()
    if not texto:
        return None
    try:
        return datetime.strptime(texto[:5], "%H:%M").time()
    except ValueError:
        raise ValueError("Horário inválido. Ex.: 08:00")


def brl(v):
    return f"{float(v or 0):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def diarias(inicio, fim):
    """Número de diárias entre duas datas (mínimo 1 — entrar e sair no mesmo dia conta 1)."""
    return max(1, (fim - inicio).days)


# ─── Acomodações ─────────────────────────────────────────────────────────────

def listar_acomodacoes(so_ativas=False):
    _init()
    return db._pg_fetchall(
        "select * from public.hotel_rooms " + ("where active " if so_ativas else "") +
        "order by active desc, name"
    )


def salvar_acomodacao(dados, room_id=None):
    _init()
    nome = (dados.get("nome") or "").strip()
    if not nome:
        raise ValueError("Dê um nome para a acomodação (ex.: Baia 1).")
    valores = (nome, dados.get("tipo") or "Baia", dados.get("porte") or "Todos",
               _valor(dados.get("diaria"), obrigatorio=True), (dados.get("obs") or "").strip() or None)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if room_id and db._uuid_or_none(room_id):
                cur.execute("""update public.hotel_rooms set name=%s, kind=%s, size=%s, daily_rate=%s, notes=%s
                               where id=%s::uuid""", valores + (room_id,))
            else:
                cur.execute("""insert into public.hotel_rooms (name, kind, size, daily_rate, notes)
                               values (%s,%s,%s,%s,%s)""", valores)
        conn.commit()


def alternar_acomodacao(room_id):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.hotel_rooms set active = not active where id = %s::uuid", (room_id,))
        conn.commit()


def acomodacoes_livres(inicio, fim, ignorar_estadia=None):
    """Acomodações ativas sem hospedagem (reservada/hospedada) que cruze o período."""
    _init()
    return db._pg_fetchall(
        """
        select r.* from public.hotel_rooms r
         where r.active
           and not exists (
             select 1 from public.hotel_stays s
              where s.room_id = r.id and s.status in ('reservado', 'hospedado')
                and (%s::uuid is null or s.id <> %s::uuid)
                and s.start_date < %s and s.end_date > %s
           )
         order by r.name
        """,
        (ignorar_estadia, ignorar_estadia, fim, inicio),
    )


# ─── Hospedagens ─────────────────────────────────────────────────────────────

_SQL_ESTADIA = """
    select s.*, c.name as client_name, coalesce(nullif(c.mobile, ''), c.phone) as client_phone,
           a.name as animal_name, a.species, a.breed, r.name as room_name, r.kind as room_kind
      from public.hotel_stays s
      join public.clients c on c.id = s.client_id
      join public.animals a on a.id = s.animal_id
 left join public.hotel_rooms r on r.id = s.room_id
"""


def _map(r):
    hoje = date.today()
    rotulo, classe = STATUS.get(r["status"], ("—", "pill-gray"))
    fim_previsto = r["end_date"]
    n = diarias(r["start_date"], fim_previsto)
    return {
        **{k: r.get(k) for k in ("feeding", "medication", "belongings", "behavior", "notes", "extras_desc")},
        "id": str(r["id"]), "status": r["status"], "status_label": rotulo, "status_classe": classe,
        "id_cliente": str(r["client_id"]), "id_animal": str(r["animal_id"]),
        "cliente": r.get("client_name") or "", "fone": r.get("client_phone") or "",
        "animal": r.get("animal_name") or "", "especie": r.get("species") or "", "raca": r.get("breed") or "",
        "room_id": str(r["room_id"]) if r.get("room_id") else "",
        "acomodacao": r.get("room_name") or "Sem acomodação", "tipo_acomodacao": r.get("room_kind") or "",
        "entrada": r["start_date"].strftime("%d/%m/%Y"), "entrada_iso": r["start_date"].isoformat(),
        "entrada_hora": r["start_time"].strftime("%H:%M") if r.get("start_time") else "",
        "saida": fim_previsto.strftime("%d/%m/%Y"), "saida_iso": fim_previsto.isoformat(),
        "saida_hora": r["end_time"].strftime("%H:%M") if r.get("end_time") else "",
        "diarias": n, "diaria": float(r["daily_rate"] or 0), "extras": float(r["extras"] or 0),
        "total_previsto": float(r["daily_rate"] or 0) * n + float(r["extras"] or 0),
        "check_in": r["checked_in_at"].strftime("%d/%m %H:%M") if r.get("checked_in_at") else "",
        "check_out": r["checked_out_at"].strftime("%d/%m %H:%M") if r.get("checked_out_at") else "",
        "ticket_id": str(r["ticket_id"]) if r.get("ticket_id") else "",
        "origem": r.get("origin") or "equipe",
        "pedido_em": r["requested_at"].strftime("%d/%m às %H:%M") if r.get("requested_at") else "",
        "decidido_em": r["decided_at"].strftime("%d/%m às %H:%M") if r.get("decided_at") else "",
        "decidido_por": r.get("decided_by") or "",
        "motivo_recusa": r.get("refusal_reason") or "",
        "dias_hospedado": (hoje - r["start_date"]).days + 1 if r["status"] == "hospedado" else 0,
        "sai_hoje": r["status"] == "hospedado" and fim_previsto <= hoje,
        "atrasado": (r["status"] == "reservado" and r["start_date"] < hoje)
                    or (r["status"] == "hospedado" and fim_previsto < hoje),
    }


def criar_reserva(id_cliente, id_animal, dados, estadia_id=None):
    _init()
    client = db._resolve_client_pg(id_cliente)
    animal = db._resolve_animal_pg(id_animal)
    if not client or not animal:
        raise ValueError("Pet não encontrado.")
    inicio, fim = db._parse_date(dados.get("entrada")), db._parse_date(dados.get("saida"))
    if not inicio or not fim:
        raise ValueError("Informe as datas de entrada e de saída.")
    if fim < inicio:
        raise ValueError("A saída não pode ser antes da entrada.")
    room_id = dados.get("acomodacao") or None
    if room_id:
        livres = {str(r["id"]) for r in acomodacoes_livres(inicio, fim if fim > inicio else inicio + timedelta(days=1), estadia_id)}
        if room_id not in livres:
            raise ValueError("Essa acomodação já está ocupada nesse período. Escolha outra.")
    valores = (
        room_id, inicio, _hora(dados.get("entrada_hora")), fim, _hora(dados.get("saida_hora")),
        _valor(dados.get("diaria"), obrigatorio=True), _valor(dados.get("extras")),
        (dados.get("extras_desc") or "").strip() or None,
        *[(dados.get(k) or "").strip() or None for k in ("alimentacao", "medicacao", "pertences", "comportamento", "obs")],
    )
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if estadia_id:
                cur.execute("""update public.hotel_stays
                                  set room_id=%s, start_date=%s, start_time=%s, end_date=%s, end_time=%s,
                                      daily_rate=%s, extras=%s, extras_desc=%s, feeding=%s, medication=%s,
                                      belongings=%s, behavior=%s, notes=%s
                                where id=%s::uuid and status in ('reservado', 'hospedado')
                                returning id""", valores + (estadia_id,))
            else:
                cur.execute("""insert into public.hotel_stays
                                 (room_id, start_date, start_time, end_date, end_time, daily_rate, extras, extras_desc,
                                  feeding, medication, belongings, behavior, notes, client_id, animal_id)
                               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                            valores + (client["id"], animal["id"]))
            row = cur.fetchone()
            if not row:
                raise ValueError("Essa hospedagem não pode mais ser editada.")
        conn.commit()
    return str(row[0])


def get_estadia(estadia_id):
    if not db._uuid_or_none(estadia_id):
        return None
    _init()
    r = db._pg_fetchone(_SQL_ESTADIA + " where s.id = %s::uuid", (estadia_id,))
    return _map(r) if r else None


def check_in(estadia_id):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.hotel_stays set status='hospedado', checked_in_at=now()
                            where id=%s::uuid and status='reservado'""", (estadia_id,))
            if cur.rowcount != 1:
                raise ValueError("Só dá para fazer check-in de uma reserva.")
        conn.commit()


def cancelar(estadia_id):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.hotel_stays set status='cancelado'
                            where id=%s::uuid and status='reservado'""", (estadia_id,))
            if cur.rowcount != 1:
                raise ValueError("Só dá para cancelar uma reserva que ainda não fez check-in.")
        conn.commit()


def check_out(estadia_id, veterinario=""):
    """Encerra a hospedagem e gera o ticket (diárias até hoje + extras). Retorna o id do ticket."""
    e = get_estadia(estadia_id)
    if not e or e["status"] != "hospedado":
        raise ValueError("Só dá para fazer check-out de um pet hospedado.")
    hoje = date.today()
    n = diarias(date.fromisoformat(e["entrada_iso"]), hoje)
    itens = [{
        "descricao": f"Hospedagem {e['acomodacao']} ({e['entrada']} a {hoje.strftime('%d/%m/%Y')})",
        "tipo": "clinica", "qtd": n,
        "valor": brl(e["diaria"]), "desconto": "0,00", "subtotal": brl(e["diaria"] * n),
    }]
    if e["extras"]:
        itens.append({"descricao": e.get("extras_desc") or "Extras da hospedagem", "tipo": "clinica", "qtd": 1,
                      "valor": brl(e["extras"]), "desconto": "0,00", "subtotal": brl(e["extras"])})
    total = e["diaria"] * n + e["extras"]
    cliente = db.get_cliente(e["id_cliente"]) or {}
    ticket = {
        "id": None, "data": hoje.strftime("%d/%m/%Y"), "veterinario": veterinario,
        "id_cliente": e["id_cliente"], "id_animal": e["id_animal"],
        "nome_cliente": cliente.get("nome", ""), "cpf": cliente.get("cpf", ""),
        "celular": cliente.get("celular", ""), "email": cliente.get("email", ""),
        "endereco": cliente.get("endereco", ""), "cidade": cliente.get("cidade", ""),
        "nome_animal": e["animal"], "itens": itens,
        "total_servicos": brl(total), "total_produtos": "0,00", "total_bruto": brl(total),
        "total_descontos": "0,00", "total_liquido": brl(total),
        "status": "pending", "observacao": f"Hotel — hospedagem {e['id']}",
    }
    ticket_id = db.salvar_ticket(ticket)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.hotel_stays
                              set status='finalizado', checked_out_at=now(), end_date=%s, ticket_id=%s
                            where id=%s::uuid""", (max(hoje, date.fromisoformat(e["entrada_iso"])), ticket_id, estadia_id))
        conn.commit()
    return ticket_id


def painel(dias_frente=21):
    """Tudo o que o painel do hotel mostra."""
    _init()
    hoje = date.today()
    ativas = [_map(r) for r in db._pg_fetchall(
        _SQL_ESTADIA + """ where s.status in ('reservado', 'hospedado')
                             and s.start_date <= %s
                           order by s.start_date, s.start_time nulls last""",
        (hoje + timedelta(days=dias_frente),))]
    hospedados = [e for e in ativas if e["status"] == "hospedado"]
    chegadas = [e for e in ativas if e["status"] == "reservado" and e["entrada_iso"] <= hoje.isoformat()]
    saidas = [e for e in hospedados if e["sai_hoje"]]
    proximas = [e for e in ativas if e["status"] == "reservado" and e["entrada_iso"] > hoje.isoformat()]
    quartos = listar_acomodacoes(so_ativas=True)
    por_quarto = {e["room_id"]: e for e in hospedados if e["room_id"]}
    reservado_hoje = {e["room_id"]: e for e in chegadas if e["room_id"]}
    mapa = [{"id": str(q["id"]), "nome": q["name"], "tipo": q["kind"], "porte": q["size"],
             "diaria": float(q["daily_rate"]), "ocupante": por_quarto.get(str(q["id"])),
             "chegando": reservado_hoje.get(str(q["id"]))} for q in quartos]
    ocupacao = round(len(por_quarto) / len(quartos) * 100) if quartos else 0
    finalizadas_mes = db._pg_fetchone(
        """select count(*) n, coalesce(sum(t.net_total), 0)::float receita
             from public.hotel_stays s left join public.tickets t on t.id = s.ticket_id
            where s.status = 'finalizado' and date_trunc('month', s.checked_out_at) = date_trunc('month', now())""")
    return {"hospedados": hospedados, "chegadas": chegadas, "saidas": saidas, "proximas": proximas,
            "mapa": mapa, "ocupacao": ocupacao, "mes": finalizadas_mes, "pendentes": pedidos_pendentes(),
            "sem_acomodacao": [e for e in hospedados if not e["room_id"]]}


def historico_pet(animal_id, limite=10):
    _init()
    return [_map(r) for r in db._pg_fetchall(
        _SQL_ESTADIA + " where s.animal_id = %s order by s.start_date desc limit %s", (animal_id, limite))]


def estadia_atual_pet(animal_id):
    """A hospedagem em andamento (ou a próxima reserva) do pet — para o portal."""
    _init()
    r = db._pg_fetchone(
        _SQL_ESTADIA + """ where s.animal_id = %s and s.status in ('hospedado', 'reservado')
                         order by (s.status = 'hospedado') desc, s.start_date limit 1""", (animal_id,))
    return _map(r) if r else None


# ─── Diário ──────────────────────────────────────────────────────────────────

def adicionar_diario(estadia_id, dados, foto=None, autor=""):
    _init()
    texto = (dados.get("texto") or "").strip()
    tipo = dados.get("tipo") or "recado"
    foto_bytes, mime = None, None
    if foto and foto.filename:
        from .aparencia import _tipo_imagem
        foto_bytes = foto.read(FOTO_MAX + 1)
        if len(foto_bytes) > FOTO_MAX:
            raise ValueError("A foto é muito grande (máximo 6 MB).")
        mime = _tipo_imagem(foto_bytes)
        if not mime:
            raise ValueError("Envie uma foto JPG, PNG ou WEBP.")
    if not texto and not foto_bytes:
        raise ValueError("Escreva algo ou envie uma foto.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""insert into public.hotel_logs (stay_id, kind, body, photo, photo_mime, visible_to_tutor, author)
                           values (%s::uuid, %s, %s, %s, %s, %s, %s)""",
                        (estadia_id, tipo, texto or None, db.psycopg2.Binary(foto_bytes) if foto_bytes else None,
                         mime, dados.get("visivel", "1") == "1", autor or None))
        conn.commit()


def diario(estadia_id, so_visiveis=False):
    _init()
    nomes = {k: (n, i) for k, n, i in TIPOS_DIARIO}
    rows = db._pg_fetchall(
        """select id, kind, body, photo is not null as tem_foto, visible_to_tutor, author, created_at
             from public.hotel_logs where stay_id = %s::uuid """ + ("and visible_to_tutor " if so_visiveis else "") +
        "order by created_at desc", (estadia_id,))
    return [{"id": str(r["id"]), "tipo": nomes.get(r["kind"], ("Recado", "bi-chat-heart"))[0],
             "icone": nomes.get(r["kind"], ("Recado", "bi-chat-heart"))[1], "texto": r.get("body") or "",
             "tem_foto": r["tem_foto"], "visivel": r["visible_to_tutor"], "autor": r.get("author") or "",
             "quando": r["created_at"].strftime("%d/%m às %H:%M")} for r in rows]


def foto_diario(log_id):
    if not db._uuid_or_none(log_id):
        return None
    _init()
    return db._pg_fetchone(
        """select l.photo, l.photo_mime, l.visible_to_tutor, s.animal_id, s.client_id
             from public.hotel_logs l join public.hotel_stays s on s.id = l.stay_id
            where l.id = %s::uuid and l.photo is not null""", (log_id,))


def apagar_diario(log_id):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.hotel_logs where id = %s::uuid returning stay_id", (log_id,))
            row = cur.fetchone()
        conn.commit()
    return str(row[0]) if row else None


def vacinas_pendentes(animal_id):
    """Vacinas atrasadas do pet (para alertar na reserva)."""
    from .portal_db import vacinas_animal
    _, proximas = vacinas_animal({"id": animal_id})
    return [p for p in proximas if p["status"] == "atrasada"]


# ─── Cuidados programados (mapa de execução, estilo internação) ─────────────
#
# Cada item diz o que dar e em quais horários (ex.: ração às 08:00 e 18:00).
# Para cada dia da hospedagem, cada horário vira uma tarefa: pendente,
# atrasada (passou do horário) ou feita (quem fez e quando).

TIPOS_CUIDADO = [
    ("alimentacao", "Alimentação", "bi-egg-fried"),
    ("medicacao",   "Medicação",   "bi-capsule"),
    ("passeio",     "Passeio",     "bi-tree"),
    ("higiene",     "Higiene",     "bi-droplet"),
    ("outro",       "Outro",       "bi-check2-square"),
]
HORARIOS = [f"{h:02d}:{m:02d}" for h in range(24) for m in (0, 30)]
_CUIDADOS_PRONTO = False


def _init_cuidados():
    global _CUIDADOS_PRONTO
    if _CUIDADOS_PRONTO:
        return
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.hotel_care_items (
                    id uuid primary key default gen_random_uuid(),
                    stay_id uuid not null references public.hotel_stays(id) on delete cascade,
                    kind text not null default 'alimentacao',
                    description text not null,
                    times text[] not null default '{}',
                    notes text,
                    active boolean not null default true,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.hotel_care_done (
                    id uuid primary key default gen_random_uuid(),
                    item_id uuid not null references public.hotel_care_items(id) on delete cascade,
                    due_date date not null,
                    due_time text not null,
                    done_at timestamptz not null default now(),
                    done_by text,
                    unique (item_id, due_date, due_time)
                )
            """)
            cur.execute("create index if not exists idx_hotel_care_items_stay on public.hotel_care_items (stay_id)")
            cur.execute("alter table public.hotel_care_items enable row level security")
            cur.execute("alter table public.hotel_care_done enable row level security")
        conn.commit()
    _CUIDADOS_PRONTO = True


def _horarios(lista):
    """Normaliza horários '8', '08:00', '14h30' para '08:00', '14:30' (24h), sem repetir."""
    import re
    saida = []
    for h in lista:
        m = re.fullmatch(r"\s*([01]?\d|2[0-3])\s*(?:[:hH]\s*([0-5]\d)?)?\s*", str(h or ""))
        if m:
            v = f"{int(m.group(1)):02d}:{m.group(2) or '00'}"
            if v not in saida:
                saida.append(v)
    return sorted(saida)


def salvar_cuidado(estadia_id, dados, horarios):
    _init_cuidados()
    descricao = (dados.get("descricao") or "").strip()
    if not descricao:
        raise ValueError("Diga o que deve ser feito (ex.: Ração Golden 150 g).")
    hs = _horarios(horarios)
    if not hs:
        raise ValueError("Escolha pelo menos um horário.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""insert into public.hotel_care_items (stay_id, kind, description, times, notes)
                           values (%s::uuid, %s, %s, %s, %s)""",
                        (estadia_id, dados.get("tipo") or "alimentacao", descricao, hs,
                         (dados.get("obs") or "").strip() or None))
        conn.commit()


def remover_cuidado(item_id):
    _init_cuidados()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.hotel_care_items set active = false where id = %s::uuid returning stay_id", (item_id,))
            row = cur.fetchone()
        conn.commit()
    return str(row[0]) if row else None


def listar_cuidados(estadia_id):
    _init_cuidados()
    nomes = {k: (n, i) for k, n, i in TIPOS_CUIDADO}
    rows = db._pg_fetchall("""select * from public.hotel_care_items
                               where stay_id = %s::uuid and active order by created_at""", (estadia_id,))
    return [{"id": str(r["id"]), "tipo": r["kind"], "tipo_label": nomes.get(r["kind"], ("Outro", ""))[0],
             "icone": nomes.get(r["kind"], ("", "bi-check2-square"))[1], "descricao": r["description"],
             "horarios": list(r["times"] or []), "obs": r.get("notes") or ""} for r in rows]


def tarefas_do_dia(dia=None, estadia_id=None):
    """Tarefas (item x horário) do dia. Cada uma: pendente, atrasada ou feita. Ordenadas pelo horário."""
    _init_cuidados()
    dia = dia or date.today()
    if dia == date.today():
        agora = datetime.now().strftime("%H:%M")
    else:
        agora = "99:99" if dia < date.today() else "00:00"
    nomes = {k: (n, i) for k, n, i in TIPOS_CUIDADO}
    if estadia_id:
        filtro, params = "and s.id = %s::uuid", [estadia_id]
    else:
        filtro, params = "and s.status = 'hospedado'", []
    itens = db._pg_fetchall(
        "select i.*, s.id as stay_id, a.name as animal_name, r.name as room_name"
        "  from public.hotel_care_items i"
        "  join public.hotel_stays s on s.id = i.stay_id"
        "  join public.animals a on a.id = s.animal_id"
        "  left join public.hotel_rooms r on r.id = s.room_id"
        " where i.active and s.status in ('reservado', 'hospedado') " + filtro +
        "   and %s between s.start_date and s.end_date",
        tuple(params + [dia]))
    feitos = {}
    if itens:
        for f in db._pg_fetchall(
                "select item_id, due_time, done_at, done_by from public.hotel_care_done"
                " where due_date = %s and item_id = any(%s::uuid[])",
                (dia, [str(i["id"]) for i in itens])):
            feitos[(str(f["item_id"]), f["due_time"])] = f
    tarefas = []
    for i in itens:
        for h in i["times"] or []:
            f = feitos.get((str(i["id"]), h))
            tarefas.append({
                "item_id": str(i["id"]), "estadia_id": str(i["stay_id"]), "horario": h,
                "animal": (i.get("animal_name") or "").title(), "acomodacao": i.get("room_name") or "",
                "tipo": i["kind"], "tipo_label": nomes.get(i["kind"], ("Outro", ""))[0],
                "icone": nomes.get(i["kind"], ("", "bi-check2-square"))[1],
                "descricao": i["description"], "obs": i.get("notes") or "",
                "feito": bool(f), "feito_por": (f or {}).get("done_by") or "",
                "feito_as": f["done_at"].strftime("%H:%M") if f else "",
                "atrasado": (not f) and h < agora,
            })
    tarefas.sort(key=lambda t: (t["horario"], t["animal"]))
    return tarefas


def marcar_tarefa(item_id, horario, autor="", avisar_tutor=True, dia=None):
    """Marca a tarefa como feita (uma vez por dia/horário) e, se pedido, registra no diário do tutor."""
    _init_cuidados()
    dia = dia or date.today()
    item = db._pg_fetchone("select * from public.hotel_care_items where id = %s::uuid", (item_id,))
    if not item or horario not in (item["times"] or []):
        raise ValueError("Tarefa não encontrada.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""insert into public.hotel_care_done (item_id, due_date, due_time, done_by)
                           values (%s::uuid, %s, %s, %s) on conflict do nothing""",
                        (item_id, dia, horario, autor or None))
            novo = cur.rowcount == 1
        conn.commit()
    if novo and avisar_tutor:
        tipo_diario = {"alimentacao": "refeicao", "medicacao": "remedio",
                       "passeio": "passeio", "higiene": "banho"}.get(item["kind"], "recado")
        prefixo = {"alimentacao": "Comeu: ", "medicacao": "Tomou: "}.get(item["kind"], "")
        texto = f"{prefixo}{item['description']} (horário das {horario})."
        adicionar_diario(str(item["stay_id"]), {"tipo": tipo_diario, "texto": texto, "visivel": "1"}, None, autor)
    return str(item["stay_id"])


def desmarcar_tarefa(item_id, horario, dia=None):
    _init_cuidados()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.hotel_care_done where item_id = %s::uuid and due_date = %s and due_time = %s",
                        (item_id, dia or date.today(), horario))
        conn.commit()


# ─── Portal do Tutor: pedidos de reserva ─────────────────────────────────────
#
# O tutor escolhe o pet e o período, vê se há vaga e pede. O pedido entra
# como 'solicitado' (aguardando aprovação) ou já 'reservado' se a aprovação
# for automática. Ao aprovar, a equipe escolhe a acomodação.
# O gestor decide o que o tutor vê em app_settings['hotel_portal'].

PORTAL_PADRAO = {
    "ativo": False,              # reservas pelo portal ligadas?
    "mostrar_preco": False,      # mostrar "a partir de R$ X/diária"
    "mostrar_vagas": "simples",  # "numero" (3 vagas) | "simples" (tem vaga / lotado)
    "aprovacao": "manual",       # "manual" | "automatica"
    "antecedencia_min": 1,       # dias (0 = pode pedir para hoje)
    "antecedencia_max": 90,      # dias
    "exigir_vacinas": False,     # bloqueia o pedido se houver vacina atrasada
}
MAX_DIARIAS_PORTAL = 60


def _int_faixa(valor, padrao, minimo, maximo):
    try:
        v = int(str(valor).strip())
    except (TypeError, ValueError):
        return padrao
    return max(minimo, min(maximo, v))


def get_config_portal():
    _init()
    cfg = dict(PORTAL_PADRAO)
    row = db._pg_fetchone("select value from public.app_settings where key = 'hotel_portal'")
    val = row.get("value") if row else None
    if isinstance(val, dict):
        cfg.update({k: val[k] for k in PORTAL_PADRAO if k in val})
    cfg["ativo"] = bool(cfg["ativo"])
    cfg["mostrar_preco"] = bool(cfg["mostrar_preco"])
    cfg["exigir_vacinas"] = bool(cfg["exigir_vacinas"])
    if cfg["mostrar_vagas"] not in ("numero", "simples"):
        cfg["mostrar_vagas"] = "simples"
    if cfg["aprovacao"] not in ("manual", "automatica"):
        cfg["aprovacao"] = "manual"
    cfg["antecedencia_min"] = _int_faixa(cfg["antecedencia_min"], 1, 0, 365)
    cfg["antecedencia_max"] = _int_faixa(cfg["antecedencia_max"], 90, 1, 730)
    return cfg


def portal_ativo():
    """Reservas pelo portal ligadas? Nunca levanta erro (usado nas telas do tutor)."""
    try:
        return get_config_portal()["ativo"]
    except Exception:
        return False


def salvar_config_portal(form):
    _init()
    valor = {
        "ativo": form.get("ativo") == "1",
        "mostrar_preco": form.get("mostrar_preco") == "1",
        "mostrar_vagas": "numero" if form.get("mostrar_vagas") == "numero" else "simples",
        "aprovacao": "automatica" if form.get("aprovacao") == "automatica" else "manual",
        "antecedencia_min": _int_faixa(form.get("antecedencia_min"), 1, 0, 365),
        "antecedencia_max": _int_faixa(form.get("antecedencia_max"), 90, 1, 730),
        "exigir_vacinas": form.get("exigir_vacinas") == "1",
    }
    if valor["antecedencia_max"] < valor["antecedencia_min"]:
        raise ValueError("A antecedência máxima precisa ser maior que a mínima.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""insert into public.app_settings (key, value, updated_at)
                           values ('hotel_portal', %s, now())
                           on conflict (key) do update set value = excluded.value, updated_at = now()""",
                        (db.Json(valor),))
        conn.commit()
    return valor


# Vagas = acomodações ativas sem hospedagem no período − reservas/hospedagens
# confirmadas ainda sem acomodação (elas também vão ocupar um lugar).
# Período [ini, fim) — quem entra e sai no mesmo dia ocupa aquele dia.
_SQL_VAGAS = """
    with livres as (
        select r.daily_rate from public.hotel_rooms r
         where r.active
           and not exists (
             select 1 from public.hotel_stays s
              where s.room_id = r.id and s.status in ('reservado', 'hospedado')
                and s.start_date < %(fim)s and greatest(s.end_date, s.start_date + 1) > %(ini)s)
    )
    select (select count(*) from livres) as livres,
           (select min(daily_rate) from livres where daily_rate > 0) as menor,
           (select count(*) from public.hotel_stays s
             where s.room_id is null and s.status in ('reservado', 'hospedado')
               and s.start_date < %(fim)s and greatest(s.end_date, s.start_date + 1) > %(ini)s) as sem_quarto
"""


def _fim_efetivo(inicio, fim):
    return fim if fim > inicio else inicio + timedelta(days=1)


def vagas_periodo(inicio, fim, cur=None):
    """{'vagas': n, 'menor_diaria': float|None} para o período."""
    _init()
    params = {"ini": inicio, "fim": _fim_efetivo(inicio, fim)}
    if cur is not None:
        cur.execute(_SQL_VAGAS, params)
        livres, menor, sem_quarto = cur.fetchone()
    else:
        r = db._pg_fetchone(_SQL_VAGAS, params)
        livres, menor, sem_quarto = r["livres"], r["menor"], r["sem_quarto"]
    return {"vagas": max(0, int(livres) - int(sem_quarto)),
            "menor_diaria": float(menor) if menor is not None else None}


def _texto_data(d):
    return d.strftime("%d/%m/%Y")


def datas_pedido_portal(dados, cfg):
    """Valida o período pedido pelo tutor. Retorna (entrada, saída) ou levanta ValueError."""
    hoje = date.today()
    inicio = db._parse_date(dados.get("entrada"))
    if not inicio:
        raise ValueError("Escolha a data de entrada.")
    fim = db._parse_date(dados.get("saida"))
    if not fim and str(dados.get("diarias") or "").strip():
        fim = inicio + timedelta(days=_int_faixa(dados.get("diarias"), 1, 1, MAX_DIARIAS_PORTAL))
    if not fim:
        raise ValueError("Escolha a data de saída (ou quantas diárias).")
    minimo = hoje + timedelta(days=cfg["antecedencia_min"])
    maximo = hoje + timedelta(days=cfg["antecedencia_max"])
    if inicio < minimo:
        if cfg["antecedencia_min"] == 0:
            raise ValueError("Escolha uma entrada a partir de hoje.")
        if cfg["antecedencia_min"] == 1:
            raise ValueError("Pelo portal, a entrada precisa ser a partir de amanhã.")
        raise ValueError(f"Pelo portal, a reserva precisa de {cfg['antecedencia_min']} dias de antecedência "
                         f"(entrada a partir de {_texto_data(minimo)}).")
    if inicio > maximo:
        raise ValueError(f"Dá para reservar com até {cfg['antecedencia_max']} dias de antecedência "
                         f"(entrada até {_texto_data(maximo)}).")
    if fim < inicio:
        raise ValueError("A saída não pode ser antes da entrada.")
    if (fim - inicio).days > MAX_DIARIAS_PORTAL:
        raise ValueError(f"Pelo portal dá para pedir até {MAX_DIARIAS_PORTAL} diárias. "
                         "Para estadias maiores, fale com a clínica.")
    return inicio, fim


def disponibilidade_portal(inicio, fim, cfg):
    """O que o tutor vê sobre o período: tem vaga? quantas? a partir de quanto?"""
    v = vagas_periodo(inicio, fim)
    n = diarias(inicio, fim)
    tem = v["vagas"] > 0
    if not tem:
        texto = "Lotado nesse período"
    elif cfg["mostrar_vagas"] == "numero":
        s = "s" if v["vagas"] != 1 else ""
        texto = f"{v['vagas']} vaga{s} livre{s} nesse período"
    else:
        texto = "Tem vaga nesse período"
    saida = {"ok": True, "tem_vaga": tem, "texto": texto, "diarias": n,
             "entrada": _texto_data(inicio), "saida": _texto_data(fim)}
    if cfg["mostrar_vagas"] == "numero":
        saida["vagas"] = v["vagas"]
    if cfg["mostrar_preco"] and tem and v["menor_diaria"]:
        s = "s" if n != 1 else ""
        saida["preco"] = (f"Diária a partir de R$ {brl(v['menor_diaria'])} · "
                          f"{n} diária{s}: a partir de R$ {brl(v['menor_diaria'] * n)}")
    return saida


def criar_pedido_portal(animal_row, dados, cfg):
    """Registra o pedido do tutor. Retorna (estadia_id, status)."""
    _init()
    if not cfg.get("ativo"):
        raise ValueError("As reservas pelo portal estão desligadas no momento.")
    inicio, fim = datas_pedido_portal(dados, cfg)
    h_ini, h_fim = _hora(dados.get("entrada_hora")), _hora(dados.get("saida_hora"))
    if fim == inicio and h_ini and h_fim and h_fim <= h_ini:
        raise ValueError("No mesmo dia, o horário de saída precisa ser depois do de entrada.")
    if cfg.get("exigir_vacinas"):
        atrasadas = vacinas_pendentes(animal_row["id"])
        if atrasadas:
            raise ValueError("Para hospedar, as vacinas precisam estar em dia. Atrasada(s): "
                             + ", ".join(v["vacina"] for v in atrasadas) + ".")
    status = "reservado" if cfg.get("aprovacao") == "automatica" else "solicitado"
    textos = [((dados.get(k) or "").strip()[:2000] or None)
              for k in ("alimentacao", "medicacao", "comportamento", "pertences", "obs")]
    fim_ef = _fim_efetivo(inicio, fim)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            # Um pedido por vez: evita dois tutores pegarem a última vaga juntos.
            cur.execute("select pg_advisory_xact_lock(hashtext('hotel_portal_pedido'))")
            cur.execute("""select 1 from public.hotel_stays
                            where animal_id = %s and status in ('solicitado', 'reservado', 'hospedado')
                              and start_date < %s and greatest(end_date, start_date + 1) > %s limit 1""",
                        (animal_row["id"], fim_ef, inicio))
            if cur.fetchone():
                raise ValueError(f"{(animal_row.get('name') or 'Esse pet').title()} já tem um pedido ou "
                                 "reserva no hotel que cruza esse período.")
            v = vagas_periodo(inicio, fim, cur)
            if v["vagas"] <= 0:
                raise ValueError("Não há vaga nesse período. Tente outras datas.")
            cur.execute("""insert into public.hotel_stays
                             (client_id, animal_id, status, start_date, start_time, end_date, end_time, daily_rate,
                              feeding, medication, behavior, belongings, notes,
                              origin, requested_at, decided_at, decided_by)
                           values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'portal', now(), %s, %s)
                           returning id""",
                        (animal_row["client_id"], animal_row["id"], status, inicio, h_ini, fim, h_fim,
                         Decimal(str(v["menor_diaria"] or 0)).quantize(Decimal("0.01")), *textos,
                         datetime.now() if status == "reservado" else None,
                         "Aprovação automática" if status == "reservado" else None))
            novo = str(cur.fetchone()[0])
        conn.commit()
    return novo, status


def pedidos_pendentes():
    """Pedidos do portal aguardando aprovação, com as acomodações livres de cada um."""
    _init()
    pend = [_map(r) for r in db._pg_fetchall(
        _SQL_ESTADIA + " where s.status = 'solicitado' order by s.start_date, s.requested_at nulls last")]
    for p in pend:
        ini = date.fromisoformat(p["entrada_iso"])
        fim = date.fromisoformat(p["saida_iso"])
        p["livres"] = [{"id": str(q["id"]), "nome": q["name"], "tipo": q["kind"], "porte": q["size"],
                        "diaria": float(q["daily_rate"] or 0)}
                       for q in acomodacoes_livres(ini, _fim_efetivo(ini, fim))]
        try:
            p["vacinas_atrasadas"] = vacinas_pendentes(p["id_animal"])
        except Exception:
            p["vacinas_atrasadas"] = []
    return pend


def aprovar_pedido(estadia_id, room_id=None, diaria_txt="", autor=""):
    _init()
    e = get_estadia(estadia_id)
    if not e or e["status"] != "solicitado":
        raise ValueError("Esse pedido já foi respondido.")
    ini, fim = date.fromisoformat(e["entrada_iso"]), date.fromisoformat(e["saida_iso"])
    room_id = db._uuid_or_none(room_id) if room_id else None
    diaria = _valor(diaria_txt) if str(diaria_txt or "").strip() else None
    if room_id:
        livres = {str(r["id"]): r for r in acomodacoes_livres(ini, _fim_efetivo(ini, fim), estadia_id)}
        if room_id not in livres:
            raise ValueError("Essa acomodação já está ocupada nesse período. Escolha outra.")
        if diaria is None:
            diaria = Decimal(livres[room_id]["daily_rate"] or 0)
    if diaria is None:
        diaria = Decimal(str(e["diaria"] or 0))
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.hotel_stays
                              set status = 'reservado', room_id = %s, daily_rate = %s,
                                  decided_at = now(), decided_by = %s
                            where id = %s::uuid and status = 'solicitado'""",
                        (room_id, diaria, autor or None, estadia_id))
            if cur.rowcount != 1:
                raise ValueError("Esse pedido já foi respondido.")
        conn.commit()


def recusar_pedido(estadia_id, motivo="", autor=""):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""update public.hotel_stays
                              set status = 'recusado', refusal_reason = %s, decided_at = now(), decided_by = %s
                            where id = %s::uuid and status = 'solicitado'""",
                        ((motivo or "").strip()[:500] or None, autor or None, estadia_id))
            if cur.rowcount != 1:
                raise ValueError("Esse pedido já foi respondido.")
        conn.commit()


def pedidos_do_tutor(animal_ids, limite=20):
    """Pedidos e reservas dos pets do tutor: os em andamento e os dos últimos 60 dias."""
    ids = [i for i in (db._uuid_or_none(a) for a in animal_ids) if i]
    if not ids:
        return []
    _init()
    return [_map(r) for r in db._pg_fetchall(
        _SQL_ESTADIA + """ where s.animal_id = any(%s::uuid[])
                             and (s.status in ('solicitado', 'reservado', 'hospedado')
                                  or s.end_date >= current_date - 60
                                  or coalesce(s.decided_at, s.created_at) >= now() - interval '60 days')
                           order by (s.status in ('solicitado', 'reservado', 'hospedado')) desc,
                                    s.start_date desc limit %s""", (ids, limite))]


# ─── Tickets do hotel ────────────────────────────────────────────────────────

def tickets_hotel(inicio=None, fim=None, limite=200):
    """Hospedagens que já viraram ticket (check-out), com valor e situação do pagamento."""
    _init()
    rows = db._pg_fetchall(
        """select s.id as stay_id, s.start_date, s.end_date, s.checked_out_at, r.name as room_name,
                  a.name as animal_name, c.id as client_id, c.name as client_name,
                  t.id as ticket_id, t.net_total, t.status, t.payment_method, t.ticket_date
             from public.hotel_stays s
             join public.tickets t on t.id = s.ticket_id
             join public.clients c on c.id = s.client_id
             join public.animals a on a.id = s.animal_id
        left join public.hotel_rooms r on r.id = s.room_id
            where (%s::date is null or t.ticket_date >= %s::date)
              and (%s::date is null or t.ticket_date <= %s::date)
            order by t.ticket_date desc, s.checked_out_at desc nulls last
            limit %s""",
        (inicio, inicio, fim, fim, limite))
    lista = [{
        "estadia_id": str(r["stay_id"]), "ticket_id": str(r["ticket_id"]),
        "numero": str(r["ticket_id"])[:8].upper(),
        "data": r["ticket_date"].strftime("%d/%m/%Y") if r.get("ticket_date") else "",
        "periodo": f"{r['start_date'].strftime('%d/%m')} a {r['end_date'].strftime('%d/%m/%Y')}",
        "pet": (r.get("animal_name") or "").title(), "tutor": r.get("client_name") or "",
        "id_cliente": str(r["client_id"]), "acomodacao": r.get("room_name") or "—",
        "valor": float(r.get("net_total") or 0), "pago": (r.get("status") or "").lower() == "paid",
        "forma": r.get("payment_method") or "",
    } for r in rows]
    tot = {"total": sum(x["valor"] for x in lista), "recebido": sum(x["valor"] for x in lista if x["pago"]),
           "qtd": len(lista)}
    tot["a_receber"] = tot["total"] - tot["recebido"]
    return lista, tot
