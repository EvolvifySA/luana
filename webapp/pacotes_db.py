"""
webapp/pacotes_db.py — Pacotes de banho e tosa (Acesso Pet).

O tutor paga adiantado um pacote (ex.: "4 banhos por mês") e cada banho e tosa
feito para o pet desconta uma sessão. O sistema mostra saldo e validade, avisa
quando está acabando ou vencendo e guarda o histórico de uso.

Tabelas (criadas na primeira vez, como no resto do sistema):
  * public.petshop_package_plans .. modelos de pacote (nome, serviços, sessões,
                                    validade em dias, preço, porte, ativo).
  * public.petshop_packages ....... pacote vendido para um pet (cópia do modelo no
                                    momento da venda, início, vencimento, ticket).
  * public.petshop_package_uses ... cada sessão usada (ligada ao serviço do dia).
                                    Devolver = marcar reversed_at (nunca apaga).
  * petshop_services ganha package_id (pacote usado) e package_value (valor
    proporcional da sessão = preço do pacote / nº de sessões).

Regras
  * Cobrança: a venda gera UM ticket (pago ou pendente) com a linha
    "Pacote de banho e tosa: ...". O pagamento do pacote é o status desse ticket.
    Um token do formulário (sale_token, único) impede vender duas vezes no
    clique duplo.
  * Uso: o pacote cobre o serviço do dia quando inclui pelo menos um dos serviços
    marcados, está ativo, tem saldo e o dia está entre o início e o vencimento.
    O serviço passa a valer R$ 0 (ou só o "valor extra" do que o pacote não cobre).
  * Devolução: cancelar ou apagar o serviço (pela equipe ou pelo tutor no portal)
    devolve a sessão; o preço que o serviço tinha antes volta para ele.
  * Comissão (webapp/comissoes_db.py): a venda do pacote NÃO gera comissão; cada
    sessão feita (em andamento, pronta ou entregue) gera comissão do tosador sobre
    o valor proporcional da sessão (+ o valor extra, se houver). Conta como
    "pago" quando o ticket do pacote está pago (e o extra também, se houver);
    senão vai para "a receber".
"""

import re
import uuid as _uuid
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from . import db
from . import petshop_db as pdb

SERVICOS = pdb.SERVICOS
PORTES = ["Pequeno", "Médio", "Grande", "Gigante"]
VALIDADES = [30, 45, 60, 90, 120, 180, 365]
DIAS_VENCENDO = 7

SITUACOES = {
    # chave: (rótulo, classe da pílula)
    "ativo":     ("Ativo", "pill-green"),
    "acabando":  ("Acabando", "pill-amber"),
    "vencendo":  ("Vencendo", "pill-amber"),
    "futuro":    ("Começa depois", "pill-blue"),
    "vencido":   ("Vencido com saldo", "pill-red"),
    "esgotado":  ("Concluído", "pill-gray"),
    "cancelado": ("Cancelado", "pill-gray"),
}
FILTROS = [
    ("ativos", "Ativos"), ("acabando", "Acabando"), ("vencendo", "Vencendo em 7 dias"),
    ("vencidos", "Vencidos com saldo"), ("concluidos", "Concluídos"), ("cancelados", "Cancelados"),
    ("todos", "Todos"),
]

_PRONTO = False


def _init():
    global _PRONTO
    if _PRONTO:
        return
    pdb._init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.petshop_package_plans (
                    id uuid primary key default gen_random_uuid(),
                    name text not null,
                    services text[] not null default '{}',
                    sessions integer not null check (sessions between 1 and 100),
                    validity_days integer not null check (validity_days between 1 and 730),
                    price numeric(12,2) not null check (price >= 0),
                    size text,
                    active boolean not null default true,
                    notes text,
                    created_by text,
                    created_at timestamptz not null default now(),
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.petshop_packages (
                    id uuid primary key default gen_random_uuid(),
                    number bigserial,
                    plan_id uuid references public.petshop_package_plans(id) on delete set null,
                    name text not null,
                    services text[] not null default '{}',
                    sessions integer not null check (sessions between 1 and 100),
                    price numeric(12,2) not null check (price >= 0),
                    size text,
                    client_id uuid references public.clients(id) on delete set null,
                    animal_id uuid references public.animals(id) on delete set null,
                    pet_name text not null,
                    tutor_name text,
                    phone text,
                    start_date date not null,
                    expires_on date not null,
                    ticket_id uuid,
                    payment_method text,
                    status text not null default 'ativo' check (status in ('ativo', 'cancelado')),
                    sale_token text unique,
                    notes text,
                    created_by text,
                    created_at timestamptz not null default now(),
                    cancelled_at timestamptz,
                    cancelled_by text
                )
            """)
            cur.execute("""
                create table if not exists public.petshop_package_uses (
                    id uuid primary key default gen_random_uuid(),
                    package_id uuid not null references public.petshop_packages(id) on delete cascade,
                    service_id uuid references public.petshop_services(id) on delete set null,
                    used_on date not null,
                    services text[] not null default '{}',
                    session_value numeric(12,2) not null default 0,
                    price_before numeric(12,2),
                    created_by text,
                    created_at timestamptz not null default now(),
                    reversed_at timestamptz,
                    reversed_by text,
                    reverse_reason text
                )
            """)
            cur.execute("create index if not exists idx_pkg_animal on public.petshop_packages (animal_id)")
            cur.execute("create index if not exists idx_pkg_client on public.petshop_packages (client_id)")
            cur.execute("create index if not exists idx_pkg_expires on public.petshop_packages (expires_on)")
            cur.execute("create index if not exists idx_pkg_ticket on public.petshop_packages (ticket_id)")
            cur.execute("create index if not exists idx_pkg_uses_pkg on public.petshop_package_uses (package_id) "
                        "where reversed_at is null")
            # Um serviço consome no máximo uma sessão ao mesmo tempo.
            cur.execute("create unique index if not exists idx_pkg_uses_servico on public.petshop_package_uses "
                        "(service_id) where reversed_at is null and service_id is not null")
            cur.execute("alter table public.petshop_services add column if not exists "
                        "package_id uuid references public.petshop_packages(id) on delete set null")
            cur.execute("alter table public.petshop_services add column if not exists package_value numeric(12,2)")
            for t in ("petshop_package_plans", "petshop_packages", "petshop_package_uses"):
                cur.execute(f"alter table public.{t} enable row level security")
        conn.commit()
    _PRONTO = True


# ─── Utilidades ──────────────────────────────────────────────────────────────

def _hoje():
    return pdb.agora_local().date()


def valor_sessao(preco, sessoes):
    """Valor proporcional de uma sessão (preço / nº de sessões, 2 casas)."""
    if not sessoes:
        return Decimal(0)
    return (Decimal(preco or 0) / Decimal(int(sessoes))).quantize(Decimal("0.01"), ROUND_HALF_UP)


def _int(texto, campo, minimo, maximo):
    t = re.sub(r"\D", "", str(texto or ""))
    if not t:
        raise ValueError(f"Informe {campo}.")
    v = int(t)
    if v < minimo or v > maximo:
        raise ValueError(f"{campo[0].upper() + campo[1:]} precisa ficar entre {minimo} e {maximo}.")
    return v


def _lista_servicos(dados):
    brutos = dados.getlist("servicos") if hasattr(dados, "getlist") else (dados.get("servicos") or [])
    return [s for s in SERVICOS if s in brutos]


def _cobre(servicos_pacote, servicos):
    return bool(set(servicos_pacote or []) & set(servicos or []))


def _zap(fone, texto):
    from urllib.parse import quote
    d = re.sub(r"\D", "", fone or "")
    if len(d) in (10, 11):
        d = "55" + d
    if len(d) < 12:
        return ""
    return f"https://wa.me/{d}?text={quote(texto)}"


# ─── Modelos de pacote ───────────────────────────────────────────────────────

def _map_modelo(r):
    return {
        "id": str(r["id"]), "nome": r["name"], "servicos": list(r.get("services") or []),
        "sessoes": r["sessions"], "validade": r["validity_days"],
        "preco": r["price"], "preco_txt": pdb.fmt_brl(r["price"]),
        "valor_sessao_txt": pdb.fmt_brl(valor_sessao(r["price"], r["sessions"])),
        "porte": r.get("size") or "", "ativo": bool(r["active"]), "obs": r.get("notes") or "",
        "vendidos": r.get("vendidos") or 0, "em_uso": r.get("em_uso") or 0,
    }


def listar_modelos(so_ativos=False):
    _init()
    rows = db._pg_fetchall(
        f"""select m.*,
                   (select count(*) from public.petshop_packages p where p.plan_id = m.id) as vendidos,
                   (select count(*) from public.petshop_packages p
                     where p.plan_id = m.id and p.status = 'ativo' and p.expires_on >= current_date) as em_uso
              from public.petshop_package_plans m
             {"where m.active" if so_ativos else ""}
             order by m.active desc, lower(m.name)""")
    return [_map_modelo(r) for r in rows]


def get_modelo(modelo_id):
    _init()
    if not db._uuid_or_none(modelo_id):
        return None
    r = db._pg_fetchone("select * from public.petshop_package_plans where id = %s::uuid", (modelo_id,))
    return _map_modelo(r) if r else None


def salvar_modelo(dados, modelo_id=None, usuario=""):
    """Cria (modelo_id=None) ou atualiza um modelo. Devolve o id."""
    _init()
    nome = (dados.get("nome") or "").strip()[:120]
    if not nome:
        raise ValueError("Dê um nome ao pacote. Ex.: Banho mensal P.")
    servicos = _lista_servicos(dados)
    if not servicos:
        raise ValueError("Marque os serviços que o pacote inclui.")
    sessoes = _int(dados.get("sessoes"), "o número de sessões", 1, 100)
    validade = _int(dados.get("validade"), "a validade em dias", 1, 730)
    preco = pdb._numero(dados.get("preco"), "o preço", obrigatorio=True, positivo=True)
    porte = dados.get("porte") if dados.get("porte") in PORTES else None
    ativo = dados.get("ativo", "1") == "1"
    obs = (dados.get("obs") or "").strip()[:500] or None
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if modelo_id:
                cur.execute(
                    """update public.petshop_package_plans
                          set name=%s, services=%s, sessions=%s, validity_days=%s, price=%s, size=%s,
                              active=%s, notes=%s, updated_at=now()
                        where id=%s::uuid returning id""",
                    (nome, servicos, sessoes, validade, preco, porte, ativo, obs, modelo_id))
            else:
                cur.execute(
                    """insert into public.petshop_package_plans
                         (name, services, sessions, validity_days, price, size, active, notes, created_by)
                       values (%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                    (nome, servicos, sessoes, validade, preco, porte, ativo, obs, usuario or None))
            row = cur.fetchone()
            if not row:
                raise ValueError("Modelo de pacote não encontrado.")
        conn.commit()
    return str(row[0])


def alternar_modelo(modelo_id):
    _init()
    if not db._uuid_or_none(modelo_id):
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.petshop_package_plans set active = not active, updated_at = now() "
                        "where id = %s::uuid", (modelo_id,))
        conn.commit()


# ─── Pacotes vendidos ────────────────────────────────────────────────────────

_SQL_PACOTE = """
    select p.*, coalesce(u.usadas, 0) as usadas, u.ultimo_uso,
           t.status as ticket_status, t.payment_method as ticket_forma,
           c.email as client_email
      from public.petshop_packages p
 left join lateral (select count(*) as usadas, max(used_on) as ultimo_uso
                      from public.petshop_package_uses x
                     where x.package_id = p.id and x.reversed_at is null) u on true
 left join public.tickets t on t.id = p.ticket_id
 left join public.clients c on c.id = p.client_id
"""


def _situacao(r, hoje):
    restantes = r["sessions"] - int(r["usadas"] or 0)
    if r["status"] == "cancelado" or r.get("ticket_status") == "cancelled":
        return "cancelado"
    if restantes <= 0:
        return "esgotado"
    if r["expires_on"] < hoje:
        return "vencido"
    if r["start_date"] > hoje:
        return "futuro"
    if restantes == 1:
        return "acabando"
    if r["expires_on"] <= hoje + timedelta(days=DIAS_VENCENDO):
        return "vencendo"
    return "ativo"


def _map_pacote(r, hoje=None):
    from .aparencia import nome_clinica
    hoje = hoje or _hoje()
    usadas = int(r["usadas"] or 0)
    restantes = max(0, r["sessions"] - usadas)
    sit = _situacao(r, hoje)
    rotulo, classe = SITUACOES[sit]
    dias = (r["expires_on"] - hoje).days
    if r.get("ticket_status") == "paid":
        pag = ("Pago", "pill-green", r.get("ticket_forma") or r.get("payment_method") or "")
    elif r.get("ticket_status") == "pending":
        pag = ("A receber", "pill-amber", "")
    elif r.get("ticket_status") == "cancelled":
        pag = ("Cobrança cancelada", "pill-gray", "")
    else:
        pag = ("Sem cobrança", "pill-gray", "")
    validade = r["expires_on"].strftime("%d/%m/%Y")
    pet = (r.get("pet_name") or "seu pet").strip().title()
    primeiro = (r.get("tutor_name") or "").split(" ")[0].title()
    if sit in ("esgotado", "vencido"):
        situacao_txt = ("as sessões acabaram" if sit == "esgotado"
                        else f"venceu em {validade} com {restantes} sessão(ões) sem usar")
        msg = (f"Olá{', ' + primeiro if primeiro else ''}! Aqui é da {nome_clinica()}. "
               f"O pacote \"{r['name']}\" do(a) {pet} {situacao_txt}. "
               f"Quer renovar para garantir os próximos banhos? 🐾")
    else:
        msg = (f"Olá{', ' + primeiro if primeiro else ''}! Aqui é da {nome_clinica()}. "
               f"O pacote \"{r['name']}\" do(a) {pet} tem {restantes} de {r['sessions']} sessão(ões) "
               f"e vale até {validade}. Quer renovar ou agendar o próximo banho? 🐾")
    return {
        "id": str(r["id"]), "numero": r.get("number"), "nome": r["name"],
        "modelo_id": str(r["plan_id"]) if r.get("plan_id") else "",
        "servicos": list(r.get("services") or []), "porte": r.get("size") or "",
        "sessoes": r["sessions"], "usadas": usadas, "restantes": restantes,
        "pct_usado": round(usadas / r["sessions"] * 100) if r["sessions"] else 0,
        "preco": r["price"], "preco_txt": pdb.fmt_brl(r["price"]),
        "valor_sessao": valor_sessao(r["price"], r["sessions"]),
        "valor_sessao_txt": pdb.fmt_brl(valor_sessao(r["price"], r["sessions"])),
        "pet": r["pet_name"], "tutor": r.get("tutor_name") or "", "fone": r.get("phone") or "",
        "id_cliente": str(r["client_id"]) if r.get("client_id") else "",
        "id_animal": str(r["animal_id"]) if r.get("animal_id") else "",
        "inicio": r["start_date"].strftime("%d/%m/%Y"), "inicio_iso": r["start_date"].isoformat(),
        "validade": validade, "validade_iso": r["expires_on"].isoformat(), "dias_para_vencer": dias,
        "vence_txt": ("vence hoje" if dias == 0 else "vence amanhã" if dias == 1
                      else f"vence em {validade}" if dias > 1 else f"venceu em {validade}"),
        "ultimo_uso": r["ultimo_uso"].strftime("%d/%m/%Y") if r.get("ultimo_uso") else "",
        "situacao": sit, "situacao_rotulo": rotulo, "situacao_classe": classe,
        "utilizavel": sit in ("ativo", "acabando", "vencendo"),
        "pagamento": pag[0], "pagamento_classe": pag[1], "forma": pag[2],
        "pago": r.get("ticket_status") == "paid",
        "ticket_id": str(r["ticket_id"]) if r.get("ticket_id") else "",
        "obs": r.get("notes") or "",
        "vendido_em": pdb._brt(r["created_at"]).strftime("%d/%m/%Y") if r.get("created_at") else "",
        "vendido_por": r.get("created_by") or "",
        "zap": _zap(r.get("phone"), msg),
    }


def get_pacote(pacote_id):
    _init()
    if not db._uuid_or_none(pacote_id):
        return None
    r = db._pg_fetchone(_SQL_PACOTE + " where p.id = %s::uuid", (pacote_id,))
    return _map_pacote(r) if r else None


def usos(pacote_id):
    """Histórico de uso do pacote (inclusive as sessões devolvidas)."""
    _init()
    rows = db._pg_fetchall(
        """select u.*, s.status as servico_status, s.service_date, s.start_time
             from public.petshop_package_uses u
        left join public.petshop_services s on s.id = u.service_id
            where u.package_id = %s::uuid
            order by u.used_on desc, u.created_at desc""", (pacote_id,))
    saida = []
    for u in rows:
        status = pdb.STATUS_SERVICO.get(u.get("servico_status") or "", ("", "pill-gray"))
        saida.append({
            "id": str(u["id"]), "data": u["used_on"].strftime("%d/%m/%Y"), "data_iso": u["used_on"].isoformat(),
            "hora": u["start_time"].strftime("%H:%M") if u.get("start_time") else "",
            "servicos": list(u.get("services") or []), "valor_txt": pdb.fmt_brl(u["session_value"]),
            "devolvida": u.get("reversed_at") is not None,
            "devolvida_em": pdb._brt(u["reversed_at"]).strftime("%d/%m/%Y %H:%M") if u.get("reversed_at") else "",
            "motivo": u.get("reverse_reason") or "", "por": u.get("created_by") or "",
            "servico_id": str(u["service_id"]) if u.get("service_id") else "",
            "servico_status": status[0], "servico_classe": status[1],
        })
    return saida


def listar(filtro="ativos", q=""):
    """Lista do painel + contadores. filtro: chave de FILTROS."""
    _init()
    hoje = _hoje()
    rows = db._pg_fetchall(_SQL_PACOTE + " order by p.expires_on, p.created_at desc")
    todos = [_map_pacote(r, hoje) for r in rows]
    resumo = {
        "ativos": sum(1 for p in todos if p["utilizavel"] or p["situacao"] == "futuro"),
        "acabando": sum(1 for p in todos if p["utilizavel"] and p["restantes"] == 1),
        "vencendo": sum(1 for p in todos if p["utilizavel"] and 0 <= p["dias_para_vencer"] <= DIAS_VENCENDO),
        "vencidos": sum(1 for p in todos if p["situacao"] == "vencido"),
        "sessoes_abertas": sum(p["restantes"] for p in todos if p["utilizavel"] or p["situacao"] == "futuro"),
    }
    mes = db._pg_fetchone(
        """select count(*) as n, coalesce(sum(p.price), 0) as vendido,
                  coalesce(sum(p.price) filter (where t.status = 'paid'), 0) as recebido
             from public.petshop_packages p
        left join public.tickets t on t.id = p.ticket_id
            where p.status = 'ativo' and coalesce(t.status, '') <> 'cancelled'
              and (p.created_at at time zone 'America/Sao_Paulo')::date >= %s""",
        (hoje.replace(day=1),))
    resumo["mes_n"] = mes["n"]
    resumo["mes_vendido"] = float(mes["vendido"])
    resumo["mes_recebido"] = float(mes["recebido"])

    def passa(p):
        if filtro == "ativos":
            return p["utilizavel"] or p["situacao"] == "futuro"
        if filtro == "acabando":
            return p["utilizavel"] and p["restantes"] == 1
        if filtro == "vencendo":
            return p["utilizavel"] and 0 <= p["dias_para_vencer"] <= DIAS_VENCENDO
        if filtro == "vencidos":
            return p["situacao"] == "vencido"
        if filtro == "concluidos":
            return p["situacao"] == "esgotado"
        if filtro == "cancelados":
            return p["situacao"] == "cancelado"
        return True

    lista = [p for p in todos if passa(p)]
    termo = pdb_sem_acento(q)
    if termo:
        lista = [p for p in lista if termo in pdb_sem_acento(" ".join([p["pet"], p["tutor"], p["nome"], p["fone"]]))]
    return {"lista": lista, "resumo": resumo}


def pdb_sem_acento(txt):
    import unicodedata
    t = unicodedata.normalize("NFKD", str(txt or "")).encode("ascii", "ignore").decode()
    return t.lower().strip()


def pacotes_do_animal(id_animal, so_utilizaveis=False):
    _init()
    animal = db._resolve_animal_pg(id_animal) if id_animal else None
    if not animal:
        return []
    rows = db._pg_fetchall(_SQL_PACOTE + " where p.animal_id = %s order by p.expires_on desc", (animal["id"],))
    lista = [_map_pacote(r) for r in rows]
    if so_utilizaveis:
        lista = [p for p in lista if p["utilizavel"]]
    return lista


def pacotes_do_cliente(id_cliente):
    """{id do pet: [pacotes ativos/futuros/vencidos com saldo]} para a ficha do cliente."""
    _init()
    client = db._resolve_client_pg(id_cliente) if id_cliente else None
    if not client:
        return {}
    rows = db._pg_fetchall(_SQL_PACOTE + " where p.client_id = %s order by p.expires_on", (client["id"],))
    saida = {}
    for r in rows:
        p = _map_pacote(r)
        if p["situacao"] in ("ativo", "acabando", "vencendo", "futuro", "vencido") and p["id_animal"]:
            saida.setdefault(p["id_animal"], []).append(p)
    return saida


def melhor_pacote(animal_uuid, servicos, dia, cur=None):
    """O pacote que deve ser usado: cobre algum serviço, tem saldo e vale no dia.
    Entre vários, o que vence primeiro. Devolve a linha do banco (dict) ou None."""
    sql = """select p.id, p.name, p.services, p.sessions, p.price, p.start_date, p.expires_on,
                    (select count(*) from public.petshop_package_uses x
                      where x.package_id = p.id and x.reversed_at is null) as usadas
               from public.petshop_packages p
          left join public.tickets t on t.id = p.ticket_id
              where p.animal_id = %s and p.status = 'ativo' and coalesce(t.status, '') <> 'cancelled'
                and p.start_date <= %s and p.expires_on >= %s
              order by p.expires_on, p.created_at"""
    params = (animal_uuid, dia, dia)
    if cur is None:
        rows = db._pg_fetchall(sql, params)
    else:
        cur.execute(sql, params)
        cols = [c.name for c in cur.description]
        rows = [dict(zip(cols, x)) for x in cur.fetchall()]
    for r in rows:
        if r["sessions"] - int(r["usadas"] or 0) > 0 and _cobre(r["services"], servicos):
            return r
    return None


def preco_fora_do_pacote(servicos_pacote, servicos):
    """Soma da tabela de preços do banho (Vagas e portal) para o que o pacote não cobre.
    None quando algum desses serviços não tem preço na tabela; 0 quando tudo é coberto."""
    fora = [s for s in servicos if s not in (servicos_pacote or [])]
    if not fora:
        return Decimal(0)
    try:
        cfg = pdb.config_banho()
        return pdb._preco_estimado(cfg, fora)
    except Exception:
        return None


def usar_no_servico(cur, servico_id, pacote_id=None, usuario="", valor_extra="auto", guardar_preco=True):
    """Desconta 1 sessão para o serviço (dentro da transação de quem chama).

    pacote_id=None escolhe o melhor pacote do pet. valor_extra: Decimal/None para gravar
    no preço do serviço, ou "auto" (tabela de preços do que o pacote não cobre).
    Devolve o dict do pacote usado (linha do banco). Erros: ValueError."""
    _init()
    cur.execute("select id, animal_id, services, service_date, price, status, package_id "
                "from public.petshop_services where id = %s::uuid for update", (servico_id,))
    s = cur.fetchone()
    if not s:
        raise ValueError("Serviço não encontrado.")
    sid, animal_id, servicos, dia, preco_antes, status, atual = s
    if atual:
        raise ValueError("Este serviço já está usando um pacote.")
    if status == "cancelado":
        raise ValueError("Serviço cancelado não usa pacote.")
    if not animal_id:
        raise ValueError("Só pets cadastrados usam pacote.")
    if pacote_id:
        if not db._uuid_or_none(pacote_id):
            raise ValueError("Pacote não encontrado.")
        cur.execute("select animal_id from public.petshop_packages where id = %s::uuid", (pacote_id,))
        dono = cur.fetchone()
        if not dono or str(dono[0]) != str(animal_id):
            raise ValueError("Este pacote é de outro pet.")
    else:
        p = melhor_pacote(animal_id, servicos, dia, cur)
        if not p:
            raise ValueError("Este pet não tem pacote com saldo que cubra estes serviços neste dia.")
        pacote_id = str(p["id"])
    # Trava o pacote: duas telas usando a última sessão ao mesmo tempo não passam.
    cur.execute(
        """select p.id, p.name, p.services, p.sessions, p.price, p.start_date, p.expires_on, p.status,
                  t.status as ticket_status
             from public.petshop_packages p left join public.tickets t on t.id = p.ticket_id
            where p.id = %s::uuid for update of p""", (pacote_id,))
    cols = [c.name for c in cur.description]
    linha = cur.fetchone()
    if not linha:
        raise ValueError("Pacote não encontrado.")
    pac = dict(zip(cols, linha))
    cur.execute("select count(*) from public.petshop_package_uses where package_id = %s::uuid "
                "and reversed_at is null", (pacote_id,))
    usadas = cur.fetchone()[0]
    if pac["status"] != "ativo" or pac.get("ticket_status") == "cancelled":
        raise ValueError("Este pacote foi cancelado.")
    if usadas >= pac["sessions"]:
        raise ValueError("As sessões deste pacote acabaram.")
    if not (pac["start_date"] <= dia <= pac["expires_on"]):
        raise ValueError(f"O pacote vale de {pac['start_date'].strftime('%d/%m/%Y')} "
                         f"a {pac['expires_on'].strftime('%d/%m/%Y')}.")
    if not _cobre(pac["services"], servicos):
        raise ValueError("O pacote não inclui nenhum dos serviços marcados.")
    if valor_extra == "auto":
        valor_extra = preco_fora_do_pacote(pac["services"], servicos)
    if valor_extra is not None and Decimal(valor_extra) <= 0:
        valor_extra = None
    sessao = valor_sessao(pac["price"], pac["sessions"])
    cur.execute(
        """insert into public.petshop_package_uses
             (package_id, service_id, used_on, services, session_value, price_before, created_by)
           values (%s::uuid, %s, %s, %s, %s, %s, %s)""",
        (pacote_id, sid, dia, servicos, sessao, preco_antes if guardar_preco else None, usuario or None))
    cur.execute("update public.petshop_services set package_id = %s::uuid, package_value = %s, price = %s, "
                "updated_at = now() where id = %s", (pacote_id, sessao, valor_extra, sid))
    pac["restantes"] = pac["sessions"] - usadas - 1
    return pac


def devolver_na_transacao(cur, servico_id, motivo="", usuario=""):
    """Devolve a sessão usada pelo serviço (se houver). True se devolveu."""
    cur.execute(
        """update public.petshop_package_uses
              set reversed_at = now(), reversed_by = %s, reverse_reason = %s
            where service_id = %s::uuid and reversed_at is null
        returning price_before, services""", (usuario or None, (motivo or "")[:200] or None, servico_id))
    row = cur.fetchone()
    if not row:
        return False
    preco = row[0]
    if preco is None:
        # Serviço criado já com pacote: volta ao preço da tabela (Vagas e portal), se houver.
        try:
            preco = pdb._preco_estimado(pdb.config_banho(), list(row[1] or []))
        except Exception:
            preco = None
    cur.execute("update public.petshop_services set package_id = null, package_value = null, price = %s, "
                "updated_at = now() where id = %s::uuid", (preco, servico_id))
    return True


def usar_pacote(servico_id, pacote_id=None, usuario=""):
    """Botão "Usar pacote" num serviço já agendado."""
    _init()
    if not db._uuid_or_none(servico_id):
        raise ValueError("Serviço não encontrado.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            pac = usar_no_servico(cur, servico_id, pacote_id, usuario)
        conn.commit()
    return pac


def devolver_sessao(servico_id, motivo="", usuario=""):
    _init()
    if not db._uuid_or_none(servico_id):
        return False
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            ok = devolver_na_transacao(cur, servico_id, motivo, usuario)
        conn.commit()
    return ok


def disponivel_para_servico(s):
    """Para a lista do banho e tosa: o pacote que o serviço (dict de _map_servico) pode usar."""
    if s.get("pacote_id") or s.get("status") == "cancelado" or not s.get("id_animal"):
        return None
    try:
        _init()
        r = melhor_pacote(s["id_animal"], s["servicos"], s["data_iso"])
    except Exception:
        return None
    if not r:
        return None
    return {"id": str(r["id"]), "nome": r["name"], "restantes": r["sessions"] - int(r["usadas"] or 0),
            "sessoes": r["sessions"]}


def nomes_pacotes(ids):
    """{id: (nome, restantes, sessões)} dos pacotes usados numa lista de serviços."""
    ids = [i for i in {db._uuid_or_none(x) for x in ids if x} if i]
    if not ids:
        return {}
    _init()
    rows = db._pg_fetchall(_SQL_PACOTE + " where p.id = any(%s::uuid[])", (ids,))
    return {str(r["id"]): _map_pacote(r) for r in rows}


# ─── Venda ───────────────────────────────────────────────────────────────────

def vender(dados, usuario=""):
    """Vende um pacote para o pet e gera a cobrança (ticket). Devolve o id do pacote."""
    _init()
    modelo = get_modelo(dados.get("modelo_id"))
    if not modelo:
        raise ValueError("Escolha o pacote.")
    if not modelo["ativo"]:
        raise ValueError("Este modelo de pacote está desativado.")
    client = db._resolve_client_pg(dados.get("id_cliente")) if dados.get("id_cliente") else None
    animal = db._resolve_animal_pg(dados.get("id_animal")) if dados.get("id_animal") else None
    if not client or not animal or str(animal.get("client_id")) != str(client["id"]):
        raise ValueError("Escolha o pet.")
    inicio = db._parse_date(dados.get("inicio")) or _hoje()
    if inicio < _hoje() - timedelta(days=60):
        raise ValueError("A data de início está muito no passado.")
    vence = inicio + timedelta(days=modelo["validade"] - 1)
    pago = dados.get("pago") == "1"
    forma = (dados.get("forma") or "").strip()[:40] if pago else ""
    if pago and forma not in pdb.FORMAS_PAGAMENTO:
        raise ValueError("Escolha a forma de pagamento.")
    token = (dados.get("token") or "").strip()[:64] or str(_uuid.uuid4())
    obs = (dados.get("obs") or "").strip()[:500] or None
    fone = client.get("mobile") or client.get("phone") or ""

    existente = db._pg_fetchone("select id from public.petshop_packages where sale_token = %s", (token,))
    if existente:
        return str(existente["id"])          # clique duplo: a venda já foi feita

    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.petshop_packages
                     (plan_id, name, services, sessions, price, size, client_id, animal_id, pet_name,
                      tutor_name, phone, start_date, expires_on, payment_method, sale_token, notes, created_by)
                   values (%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   on conflict (sale_token) do nothing returning id""",
                (modelo["id"], modelo["nome"], modelo["servicos"], modelo["sessoes"], modelo["preco"],
                 modelo["porte"] or None, client["id"], animal["id"], animal.get("name") or "Pet",
                 client.get("name"), fone, inicio.isoformat(), vence.isoformat(), forma or None, token,
                 obs, usuario or None))
            row = cur.fetchone()
        conn.commit()
    if not row:
        existente = db._pg_fetchone("select id from public.petshop_packages where sale_token = %s", (token,))
        return str(existente["id"])
    pacote_id = str(row[0])

    # Cobrança: um ticket só, ligado ao pacote.
    valor = pdb.fmt_brl(modelo["preco"])
    descricao = (f"Pacote de banho e tosa: {modelo['nome']} ({modelo['sessoes']} sessões, "
                 f"válido até {vence.strftime('%d/%m/%Y')}) · {(animal.get('name') or '').title()}")
    cliente = db.get_cliente(str(client["id"])) or {}
    ticket = {
        "id": None, "data": _hoje().strftime("%d/%m/%Y"), "veterinario": "",
        "id_cliente": str(client["id"]), "id_animal": str(animal["id"]),
        "nome_cliente": cliente.get("nome", ""), "cpf": cliente.get("cpf", ""),
        "celular": cliente.get("celular", ""), "email": cliente.get("email", ""),
        "endereco": cliente.get("endereco", ""), "cidade": cliente.get("cidade", ""),
        "nome_animal": animal.get("name") or "",
        "itens": [{"descricao": descricao, "tipo": "petshop", "qtd": 1, "valor": valor, "desconto": "0,00",
                   "subtotal": valor, "pacote_banho_id": pacote_id}],
        "total_servicos": valor, "total_produtos": "0,00", "total_bruto": valor,
        "total_descontos": "0,00", "total_liquido": valor,
        "status": "paid" if pago else "pending", "payment_method": forma or None,
        "observacao": f"Pacote de banho e tosa nº {pacote_id[:8]}",
    }
    try:
        ticket_id = db.salvar_ticket(ticket)
    except Exception:
        with db._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("delete from public.petshop_packages where id = %s::uuid", (pacote_id,))
            conn.commit()
        raise
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.petshop_packages set ticket_id = %s::uuid where id = %s::uuid",
                        (ticket_id, pacote_id))
        conn.commit()
    return pacote_id


def cancelar(pacote_id, usuario=""):
    """Cancela o pacote. Cobrança pendente é cancelada junto; paga fica para estornar no Financeiro.
    Devolve 'pendente_cancelada' | 'pago' | 'sem_cobranca'."""
    _init()
    p = get_pacote(pacote_id)
    if not p:
        raise ValueError("Pacote não encontrado.")
    if p["situacao"] == "cancelado":
        raise ValueError("Este pacote já está cancelado.")
    resultado = "sem_cobranca"
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.petshop_packages set status = 'cancelado', cancelled_at = now(), "
                        "cancelled_by = %s where id = %s::uuid", (usuario or None, pacote_id))
            if p["ticket_id"]:
                cur.execute("update public.tickets set status = 'cancelled', updated_at = now() "
                            "where id = %s::uuid and status = 'pending'", (p["ticket_id"],))
                resultado = "pendente_cancelada" if cur.rowcount else "pago"
            # Agendamentos futuros que usavam o pacote voltam a ser cobrados normalmente.
            cur.execute("""select u.service_id from public.petshop_package_uses u
                             join public.petshop_services s on s.id = u.service_id
                            where u.package_id = %s::uuid and u.reversed_at is null
                              and s.status = 'agendado'""", (pacote_id,))
            for (sid,) in cur.fetchall():
                devolver_na_transacao(cur, str(sid), "Pacote cancelado", usuario)
        conn.commit()
    return resultado


# ─── Busca de pet (para vender a partir da tela de pacotes) ──────────────────

def buscar_pets(q, limite=12):
    q = (q or "").strip()
    if len(q) < 2:
        return []
    termo = f"%{q.lower()}%"
    dig = re.sub(r"\D", "", q)
    rows = db._pg_fetchall(
        """select a.id as id_animal, a.name as pet, a.species, a.breed, c.id as id_cliente, c.name as tutor,
                  coalesce(nullif(c.mobile, ''), c.phone) as fone
             from public.animals a join public.clients c on c.id = a.client_id
            where a.deceased_at is null
              and (lower(a.name) like %s or lower(c.name) like %s
                   or (%s <> '' and regexp_replace(coalesce(c.mobile, '') || coalesce(c.phone, ''), '\\D', '', 'g') like %s))
            order by lower(a.name) limit %s""",
        (termo, termo, dig, f"%{dig}%", limite))
    return [{**r, "id_animal": str(r["id_animal"]), "id_cliente": str(r["id_cliente"])} for r in rows]
