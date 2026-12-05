"""
webapp/extras_comum.py — Peças comuns dos módulos de pet shop/CRM (táxi dog, creche, fidelidade,
mala direta, loja no portal, relatórios).

  * ajustes(chave, padrao) / salvar_ajustes(chave, valor): JSON em public.app_settings;
  * RECURSOS_PORTAL + recurso_no_portal(chave): o que o tutor vê no portal (o admin desliga em
    Ajustes → Portal do tutor). Tudo começa ligado;
  * cobrar(...): gera um ticket (cobrança) simples para o cliente — táxi, creche, resgate etc.
  * endereco_cliente(row), brl(v), usuario_atual().
"""

import copy
import logging
from datetime import date
from decimal import Decimal

from flask import session

from . import db

log = logging.getLogger(__name__)

RECURSOS_PORTAL = [
    ("taxi", "Táxi dog (pedir busca e entrega)", "bi-truck"),
    ("creche", "Creche (diárias e saldo)", "bi-sun"),
    ("fidelidade", "Fidelidade (carimbos e pontos)", "bi-stars"),
    ("loja", "Loja (pedido de produtos)", "bi-bag"),
]

_cache = {}


def _init():
    if _cache.get("ok"):
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""create table if not exists public.app_settings (
                             key text primary key, value jsonb not null default '{}'::jsonb,
                             updated_at timestamptz not null default now())""")
            cur.execute("alter table public.app_settings enable row level security")
        conn.commit()
    _cache["ok"] = True


def ajustes(chave, padrao):
    """Configuração salva (dict) com o padrão por baixo."""
    _init()
    out = copy.deepcopy(padrao)
    try:
        row = db._pg_fetchone("select value from public.app_settings where key = %s", (chave,))
    except Exception:
        log.exception("ajustes: falha ao ler %s", chave)
        row = None
    val = (row or {}).get("value")
    if isinstance(val, dict):
        out.update({k: v for k, v in val.items() if k in padrao})
    return out


def salvar_ajustes(chave, valor):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""insert into public.app_settings (key, value, updated_at) values (%s, %s, now())
                           on conflict (key) do update set value = excluded.value, updated_at = now()""",
                        (chave, db.Json(valor)))
        conn.commit()


def recursos_portal():
    return ajustes("portal_recursos", {k: True for k, _, _ in RECURSOS_PORTAL})


def recurso_no_portal(chave):
    """O recurso aparece no portal? (admin liga/desliga; o plano também precisa ter o módulo)."""
    from . import planos
    precisa = {"taxi": ("hotel", "petshop"), "creche": ("hotel",), "loja": ("petshop",), "fidelidade": ()}
    mods = precisa.get(chave, ())
    if mods and not any(planos.liberado(m) for m in mods):
        return False
    return bool(recursos_portal().get(chave, True))


def num(texto, padrao=None):
    if texto is None or str(texto).strip() == "":
        return padrao
    try:
        t = str(texto).strip().replace("R$", "").replace(" ", "")
        if "," in t:
            t = t.replace(".", "").replace(",", ".")
        return Decimal(t)
    except Exception:
        raise ValueError(f"Valor inválido: {texto}")


def brl(v):
    v = Decimal(v or 0)
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def usuario_atual():
    u = session.get("usuario") or {}
    return u.get("nome") or u.get("username") or ""


def endereco_cliente(c):
    c = c or {}
    partes = [c.get("address"), c.get("number"), c.get("neighborhood"), c.get("city")]
    return ", ".join(str(p).strip() for p in partes if p and str(p).strip())


def cobrar(id_cliente, id_animal, descricao, valor, pago=False, forma=""):
    """Gera um ticket simples (1 item) — aparece no financeiro e na ficha do cliente."""
    valor = Decimal(valor or 0)
    if valor <= 0:
        return None
    cliente = db.get_cliente(str(id_cliente)) or {}
    animal = db._resolve_animal_pg(str(id_animal)) if id_animal else None
    v = f"{valor:.2f}".replace(".", ",")
    ticket = {
        "id": None, "data": date.today().strftime("%d/%m/%Y"), "veterinario": "",
        "id_cliente": str(id_cliente), "id_animal": str(id_animal or ""),
        "nome_cliente": cliente.get("nome", ""), "cpf": cliente.get("cpf", ""),
        "celular": cliente.get("celular", ""), "email": cliente.get("email", ""),
        "endereco": cliente.get("endereco", ""), "cidade": cliente.get("cidade", ""),
        "nome_animal": (animal or {}).get("name") or "",
        "itens": [{"descricao": descricao[:200], "tipo": "petshop", "qtd": 1, "valor": v, "desconto": "0,00",
                   "subtotal": v}],
        "total_servicos": v, "total_produtos": "0,00", "total_bruto": v, "total_descontos": "0,00",
        "total_liquido": v, "status": "paid" if pago else "pending", "payment_method": (forma or None) if pago else None,
    }
    return db.salvar_ticket(ticket)
