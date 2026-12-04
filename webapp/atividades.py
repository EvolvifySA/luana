"""
webapp/atividades.py — Feed de atividades: "o tutor fez algo" aparece para a equipe.

Qualquer módulo chama:
    from . import atividades
    atividades.registrar("consulta_pedida", "Leonardo pediu uma consulta para Thor",
                         detalhe="03/12 à tarde · coceira", id_cliente=..., id_animal=...,
                         link=("agendamentos", {}))

Tipos usados hoje (crie novos à vontade, com ícone em ICONES):
  consulta_pedida, hotel_pedido, banho_pedido, convite_ativado, cadastro_atualizado,
  foto_pet, pre_cadastro, automacao_enviada
Nunca levanta erro: se o banco falhar, só registra no log (a ação do tutor não pode quebrar).
"""

import logging

from . import db

log = logging.getLogger(__name__)

ICONES = {
    "cirurgia":            ("bi-scissors", "Bloco cirúrgico"),
    "consulta_pedida":     ("bi-calendar-plus", "Consulta pedida"),
    "hotel_pedido":        ("bi-house-heart", "Pedido de hotel"),
    "banho_pedido":        ("bi-droplet-half", "Banho e tosa agendado"),
    "banho_cancelado":     ("bi-droplet", "Banho e tosa desmarcado"),
    "convite_ativado":     ("bi-phone", "Tutor entrou no portal"),
    "cadastro_atualizado": ("bi-person-check", "Cadastro atualizado"),
    "foto_pet":            ("bi-camera", "Foto do pet"),
    "pre_cadastro":        ("bi-link-45deg", "Pré-cadastro respondido"),
    "automacao_enviada":   ("bi-send-check", "Lembrete enviado"),
    "automacao_alerta":    ("bi-bell", "Alerta da equipe"),
}

_PRONTO = False


def _init():
    global _PRONTO
    if _PRONTO:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.app_activity (
                    id uuid primary key default gen_random_uuid(),
                    kind text not null,
                    title text not null,
                    detail text,
                    client_id uuid references public.clients(id) on delete set null,
                    animal_id uuid references public.animals(id) on delete set null,
                    link_endpoint text,
                    link_args jsonb not null default '{}'::jsonb,
                    origem text not null default 'tutor',
                    read_at timestamptz,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("create index if not exists idx_app_activity_created on public.app_activity (created_at desc)")
            cur.execute("create index if not exists idx_app_activity_unread on public.app_activity (read_at) where read_at is null")
            cur.execute("alter table public.app_activity enable row level security")
        conn.commit()
    _PRONTO = True


def registrar(tipo, titulo, detalhe="", id_cliente=None, id_animal=None, link=None, origem="tutor"):
    """Registra uma atividade. `link` = (endpoint, {args}) para abrir ao clicar."""
    try:
        _init()
        cli = db._uuid_or_none(id_cliente) if id_cliente else None
        ani = db._uuid_or_none(id_animal) if id_animal else None
        endpoint, args = (link or (None, {}))
        with db._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """insert into public.app_activity (kind, title, detail, client_id, animal_id, link_endpoint, link_args, origem)
                       values (%s, %s, %s, %s, %s, %s, %s, %s)""",
                    (tipo, titulo[:300], (detalhe or "")[:1000] or None, cli, ani, endpoint, db.Json(args or {}), origem),
                )
            conn.commit()
    except Exception:
        log.exception("atividades: falha ao registrar %s", tipo)


def listar(limite=50, so_nao_lidas=False):
    _init()
    rows = db._pg_fetchall(
        """select a.*, c.name as client_name, an.name as animal_name
             from public.app_activity a
        left join public.clients c on c.id = a.client_id
        left join public.animals an on an.id = a.animal_id
            """ + ("where a.read_at is null " if so_nao_lidas else "") +
        "order by a.created_at desc limit %s", (limite,))
    saida = []
    for r in rows:
        icone, rotulo = ICONES.get(r["kind"], ("bi-bell", "Atividade"))
        saida.append({
            "id": str(r["id"]), "tipo": r["kind"], "icone": icone, "rotulo": rotulo,
            "titulo": r["title"], "detalhe": r.get("detail") or "",
            "lida": r["read_at"] is not None, "quando": r["created_at"],
            "id_cliente": str(r["client_id"]) if r.get("client_id") else "",
            "link": (r["link_endpoint"], r["link_args"] or {}) if r.get("link_endpoint") else None,
        })
    return saida


def nao_lidas():
    try:
        _init()
        return db._pg_fetchone("select count(*) as n from public.app_activity where read_at is null")["n"]
    except Exception:
        return 0


def marcar_lidas(ids=None):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if ids:
                cur.execute("update public.app_activity set read_at = now() where read_at is null and id = any(%s::uuid[])", (list(ids),))
            else:
                cur.execute("update public.app_activity set read_at = now() where read_at is null")
        conn.commit()
