"""
webapp/atividades_feed.py — Leitura do feed de atividades para a tela /atividades
e para o dropdown do topo (_atividades_menu.html).

Usa a mesma tabela de webapp/atividades.py (public.app_activity) e os mesmos
ícones; só acrescenta filtro por tipo, contagem por tipo, links prontos e
"há 5 min". Não muda nada em atividades.py.
"""

import logging
from datetime import datetime, timedelta, timezone

from flask import url_for
from werkzeug.routing import BuildError

from . import atividades, db

log = logging.getLogger(__name__)

BRT = timezone(timedelta(hours=-3))

# Tipos que não estão (ainda) em atividades.ICONES.
ICONES_EXTRA = {
    "automacao_alerta": ("bi-bell", "Alerta da equipe"),
}


def icone(tipo):
    return atividades.ICONES.get(tipo) or ICONES_EXTRA.get(tipo) or ("bi-bell", "Atividade")


def _url(endpoint, args):
    if not endpoint:
        return ""
    try:
        return url_for(endpoint, **(args or {}))
    except (BuildError, TypeError, ValueError):
        return ""


def _quando(dt):
    if dt is None:
        return "", ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(BRT)
    agora = datetime.now(timezone.utc).astimezone(BRT)
    seg = (agora - local).total_seconds()
    completo = local.strftime("%d/%m/%Y %H:%M")
    if seg < 60:
        return "agora", completo
    if seg < 3600:
        return f"há {int(seg // 60)} min", completo
    if local.date() == agora.date():
        return f"hoje {local.strftime('%H:%M')}", completo
    if local.date() == (agora - timedelta(days=1)).date():
        return f"ontem {local.strftime('%H:%M')}", completo
    return local.strftime("%d/%m %H:%M"), completo


def _map(r):
    ic, rotulo = icone(r["kind"])
    rel, completo = _quando(r["created_at"])
    cli = str(r["client_id"]) if r.get("client_id") else ""
    link = _url(r.get("link_endpoint"), r.get("link_args"))
    url_cliente = _url("cliente", {"id_cliente": cli}) if cli else ""
    return {
        "id": str(r["id"]), "tipo": r["kind"], "icone": ic, "rotulo": rotulo,
        "titulo": r["title"], "detalhe": r.get("detail") or "", "origem": r.get("origem") or "",
        "lida": r.get("read_at") is not None, "quando": rel, "quando_completo": completo,
        "id_cliente": cli, "cliente": r.get("client_name") or "", "url_cliente": url_cliente,
        "animal": (r.get("animal_name") or "").title(),
        "url": link or url_cliente,
    }


def listar(tipo="", so_nao_lidas=False, limite=50):
    atividades._init()
    where, params = [], []
    if tipo:
        where.append("a.kind = %s")
        params.append(tipo)
    if so_nao_lidas:
        where.append("a.read_at is null")
    rows = db._pg_fetchall(
        """select a.*, c.name as client_name, an.name as animal_name
             from public.app_activity a
        left join public.clients c on c.id = a.client_id
        left join public.animals an on an.id = a.animal_id """
        + (("where " + " and ".join(where)) if where else "")
        + " order by a.created_at desc limit %s",
        tuple(params) + (max(1, min(int(limite), 500)),))
    return [_map(r) for r in rows]


def tipos_com_contagem():
    atividades._init()
    rows = db._pg_fetchall(
        """select kind, count(*) as n, count(*) filter (where read_at is null) as nao_lidas
             from public.app_activity group by kind order by count(*) desc""")
    return [{"tipo": r["kind"], "icone": icone(r["kind"])[0], "rotulo": icone(r["kind"])[1],
             "n": r["n"], "nao_lidas": r["nao_lidas"]} for r in rows]


def get(atividade_id):
    if not db._uuid_or_none(atividade_id):
        return None
    atividades._init()
    r = db._pg_fetchone(
        """select a.*, c.name as client_name, an.name as animal_name
             from public.app_activity a
        left join public.clients c on c.id = a.client_id
        left join public.animals an on an.id = a.animal_id
            where a.id = %s::uuid""", (atividade_id,))
    return _map(r) if r else None


def menu(limite=6):
    """Dados do dropdown do topo: não lidas + fila do WhatsApp das automações. Nunca levanta erro."""
    try:
        n = atividades.nao_lidas()
        itens = listar(so_nao_lidas=True, limite=limite) if n else []
    except Exception:
        log.exception("atividades: falha ao montar o menu")
        n, itens = 0, []
    try:
        from .automacoes import contar_fila
        fila = contar_fila()
    except Exception:
        fila = 0
    return {"n": n, "itens": itens, "fila": fila}
