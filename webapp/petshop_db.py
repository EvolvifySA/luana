"""
webapp/petshop_db.py — Acesso Pet (módulo do upgrade).

  * Estoque: produtos de todo tipo (medicamentos, vacinas, antipulgas,
    shampoos, rações, acessórios, material de uso interno), com estoque
    mínimo, validade, lote, custo e preço de venda.
  * Movimentações: entrada, venda, uso interno, perda e ajuste de contagem.
    O saldo do produto só muda por aqui, e cada mudança fica no histórico.
  * Banho e tosa: serviços do pet shop por dia, ligados (ou não) a um pet
    já cadastrado, com status até a entrega e pagamento.

As tabelas são criadas na primeira vez que o módulo é usado, como nas outras
partes do sistema (create table if not exists).
"""

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from . import db

# ─── Catálogos ───────────────────────────────────────────────────────────────

CATEGORIAS = [
    # chave, rótulo, ícone
    ("medicamentos",     "Medicamentos",             "bi-capsule"),
    ("vacinas",          "Vacinas",                  "bi-shield-plus"),
    ("antiparasitarios", "Antipulgas e vermífugos",  "bi-bug"),
    ("higiene",          "Shampoos e higiene",       "bi-droplet"),
    ("racoes",           "Rações e petiscos",        "bi-basket"),
    ("acessorios",       "Acessórios e brinquedos",  "bi-bag-heart"),
    ("materiais",        "Material de uso interno",  "bi-box-seam"),
    ("outros",           "Outros",                   "bi-three-dots"),
]
# Estoque da clínica (veterinário): separado do pet shop pela coluna `setor`
# e liberado para todos, sem upgrade.
CATEGORIAS_CLINICA = [
    ("vacinas",          "Vacinas",                          "bi-shield-plus"),
    ("medicamentos",     "Medicamentos",                     "bi-capsule"),
    ("controlados",      "Anestésicos e controlados",        "bi-exclamation-octagon"),
    ("antiparasitarios", "Antipulgas e vermífugos",          "bi-bug"),
    ("hospitalar",       "Material hospitalar",              "bi-bandaid"),
    ("higiene",          "Higiene e dermatológicos",         "bi-droplet"),
    ("racoes",           "Rações e petiscos",                "bi-basket"),
    ("acessorios",       "Produtos para pets",               "bi-bag-heart"),
    ("outros",           "Outros",                           "bi-three-dots"),
]
SETORES = {"petshop": CATEGORIAS, "clinica": CATEGORIAS_CLINICA}
# Rótulos por setor; as chaves que só existem num setor também valem no outro.
_CAT_SETOR = {s: {k: {"rotulo": r, "icone": i} for k, r, i in lista} for s, lista in SETORES.items()}
CATEGORIA = {**_CAT_SETOR["clinica"], **_CAT_SETOR["petshop"]}


def _cat(chave, setor="petshop"):
    return _CAT_SETOR.get(setor, {}).get(chave) or CATEGORIA.get(chave) or CATEGORIA["outros"]


def _setor(setor):
    return setor if setor in SETORES else "petshop"
UNIDADES = ["un", "ml", "comprimido", "dose", "gotas", "g", "frasco", "caixa", "cartela",
            "ampola", "L", "kg", "pacote", "saco"]
# Embalagem em que o item chega (o saldo fica na unidade de uso: ml, comprimido…).
EMBALAGENS = ["frasco", "caixa", "cartela", "ampola", "bisnaga", "pacote", "galão", "seringa"]

# Baixas automáticas no estoque da clínica (ticket, consulta, vacina).
ORIGENS_USO = {
    "ticket":   ("Ticket",   "bi-receipt"),
    "consulta": ("Consulta", "bi-clipboard2-pulse"),
    "vacina":   ("Vacina",   "bi-shield-plus"),
}

# tipo: (rótulo, sinal, classe da pílula, ícone). Ajuste grava o saldo contado.
TIPOS_MOV = {
    "entrada": ("Entrada",            +1, "pill-green", "bi-box-arrow-in-down"),
    "venda":   ("Venda",              -1, "pill-blue",  "bi-cart-check"),
    "uso":     ("Uso interno",        -1, "pill-soft",  "bi-droplet-half"),
    "perda":   ("Perda / vencido",    -1, "pill-red",   "bi-trash3"),
    "ajuste":  ("Ajuste de contagem",  0, "pill-gray",  "bi-sliders"),
}

SERVICOS = ["Banho", "Tosa higiênica", "Tosa completa", "Hidratação",
            "Corte de unhas", "Limpeza de ouvidos", "Escovação de dentes"]
STATUS_SERVICO = {
    "agendado":  ("Agendado",         "pill-blue"),
    "andamento": ("Em andamento",     "pill-amber"),
    "pronto":    ("Pronto p/ buscar", "pill-soft"),
    "entregue":  ("Entregue",         "pill-green"),
    "cancelado": ("Cancelado",        "pill-gray"),
}
FORMAS_PAGAMENTO = ["Pix", "Dinheiro", "Cartão de débito", "Cartão de crédito", "Transferência"]

DIAS_VALIDADE_ALERTA = 30

_PRONTO = False


def _init():
    global _PRONTO
    if _PRONTO:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.petshop_products (
                    id uuid primary key default gen_random_uuid(),
                    name text not null,
                    category text not null default 'outros',
                    brand text,
                    unit text not null default 'un',
                    quantity numeric(12,3) not null default 0,
                    min_quantity numeric(12,3) not null default 0,
                    cost_price numeric(12,2),
                    sale_price numeric(12,2),
                    expiry_date date,
                    batch text,
                    supplier text,
                    barcode text,
                    notes text,
                    active boolean not null default true,
                    created_at timestamptz not null default now(),
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.petshop_stock_moves (
                    id uuid primary key default gen_random_uuid(),
                    product_id uuid not null references public.petshop_products(id) on delete cascade,
                    kind text not null check (kind in ('entrada', 'venda', 'uso', 'perda', 'ajuste')),
                    quantity numeric(12,3) not null,
                    balance numeric(12,3) not null,
                    unit_price numeric(12,2),
                    notes text,
                    created_by text,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.petshop_services (
                    id uuid primary key default gen_random_uuid(),
                    service_date date not null,
                    start_time time,
                    client_id uuid references public.clients(id) on delete set null,
                    animal_id uuid references public.animals(id) on delete set null,
                    pet_name text not null,
                    tutor_name text,
                    phone text,
                    services text[] not null default '{}',
                    price numeric(12,2),
                    status text not null default 'agendado'
                        check (status in ('agendado', 'andamento', 'pronto', 'entregue', 'cancelado')),
                    paid_at date,
                    payment_method text,
                    notes text,
                    created_by text,
                    created_at timestamptz not null default now(),
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("create index if not exists idx_petshop_products_name on public.petshop_products (lower(name))")
            cur.execute("create index if not exists idx_petshop_moves_product on public.petshop_stock_moves (product_id, created_at desc)")
            cur.execute("create index if not exists idx_petshop_moves_created on public.petshop_stock_moves (created_at)")
            cur.execute("create index if not exists idx_petshop_services_date on public.petshop_services (service_date)")
            # Loja: cada venda (vários itens) baixa o estoque com movimentações 'venda'.
            cur.execute("""
                create table if not exists public.petshop_sales (
                    id uuid primary key default gen_random_uuid(),
                    number bigserial,
                    sold_at timestamptz not null default now(),
                    client_id uuid references public.clients(id) on delete set null,
                    customer_name text,
                    customer_phone text,
                    subtotal numeric(12,2) not null,
                    discount numeric(12,2) not null default 0,
                    total numeric(12,2) not null,
                    payment_method text,
                    status text not null default 'paga' check (status in ('paga', 'cancelada')),
                    notes text,
                    created_by text,
                    cancelled_at timestamptz,
                    is_sample boolean not null default false
                )
            """)
            cur.execute("""
                create table if not exists public.petshop_sale_items (
                    id uuid primary key default gen_random_uuid(),
                    sale_id uuid not null references public.petshop_sales(id) on delete cascade,
                    product_id uuid references public.petshop_products(id) on delete set null,
                    product_name text not null,
                    unit text,
                    quantity numeric(12,3) not null,
                    unit_price numeric(12,2) not null,
                    total numeric(12,2) not null
                )
            """)
            cur.execute("alter table public.petshop_stock_moves add column if not exists "
                        "sale_id uuid references public.petshop_sales(id) on delete set null")
            cur.execute("create index if not exists idx_petshop_sales_sold_at on public.petshop_sales (sold_at)")
            cur.execute("create index if not exists idx_petshop_sale_items_sale on public.petshop_sale_items (sale_id)")
            cur.execute("alter table public.petshop_sales enable row level security")
            cur.execute("alter table public.petshop_sale_items enable row level security")
            # Dados de exemplo (para conhecer o módulo); some com "Apagar exemplos".
            cur.execute("alter table public.petshop_products add column if not exists is_sample boolean not null default false")
            cur.execute("alter table public.petshop_services add column if not exists is_sample boolean not null default false")
            # Setor do produto: 'petshop' (Acesso Pet) ou 'clinica' (estoque do veterinário).
            cur.execute("alter table public.petshop_products add column if not exists "
                        "setor text not null default 'petshop'")
            cur.execute("create index if not exists idx_petshop_products_setor on public.petshop_products (setor)")
            # Banho e tosa pedido pelo portal do tutor: origem ('equipe' | 'portal')
            # e se o pedido ainda espera a equipe confirmar.
            cur.execute("alter table public.petshop_services add column if not exists "
                        "source text not null default 'equipe'")
            cur.execute("alter table public.petshop_services add column if not exists "
                        "pending boolean not null default false")
            cur.execute("create index if not exists idx_petshop_services_pending "
                        "on public.petshop_services (service_date) where pending")
            # Dias sem banho e tosa (feriados, folgas). A grade semanal fica em app_settings.
            cur.execute("""
                create table if not exists public.petshop_closed_days (
                    day date primary key,
                    reason text,
                    created_by text,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.app_settings (
                    key text primary key,
                    value jsonb not null default '{}'::jsonb,
                    updated_at timestamptz not null default now()
                )
            """)
            # Apresentação: o item chega em embalagens (ex.: frasco de 20 ml) e o saldo
            # fica na unidade de uso (ml). Só ajuda a lançar a entrada.
            cur.execute("alter table public.petshop_products add column if not exists pack_size numeric(12,3)")
            cur.execute("alter table public.petshop_products add column if not exists pack_name text")
            # Origem da movimentação quando ela vem de outra tela (ticket, consulta, vacina).
            cur.execute("alter table public.petshop_stock_moves add column if not exists ref_kind text")
            cur.execute("alter table public.petshop_stock_moves add column if not exists ref_id text")
            # Vínculo das baixas automáticas com o atendimento: permite ajustar na
            # edição, devolver ao apagar e auditar quem usou o quê.
            cur.execute("""
                create table if not exists public.stock_usage (
                    id uuid primary key default gen_random_uuid(),
                    origin text not null check (origin in ('ticket', 'consulta', 'vacina')),
                    origin_id text not null,
                    product_id uuid not null references public.petshop_products(id) on delete cascade,
                    quantity numeric(12,3) not null check (quantity > 0),
                    client_ref text,
                    animal_ref text,
                    pet_name text,
                    move_id uuid references public.petshop_stock_moves(id) on delete set null,
                    return_move_id uuid references public.petshop_stock_moves(id) on delete set null,
                    created_by text,
                    created_at timestamptz not null default now(),
                    reversed_at timestamptz,
                    reversed_by text,
                    reverse_reason text
                )
            """)
            cur.execute("create index if not exists idx_stock_usage_origin on public.stock_usage (origin, origin_id) "
                        "where reversed_at is null")
            cur.execute("create index if not exists idx_stock_usage_product on public.stock_usage (product_id)")
            cur.execute("create index if not exists idx_stock_usage_move on public.stock_usage (move_id)")
            cur.execute("create index if not exists idx_stock_usage_return on public.stock_usage (return_move_id)")
            for t in ("petshop_products", "petshop_stock_moves", "petshop_services",
                      "petshop_closed_days", "app_settings", "stock_usage"):
                cur.execute(f"alter table public.{t} enable row level security")
        conn.commit()
    _PRONTO = True


# ─── Conversões ──────────────────────────────────────────────────────────────

def _numero(texto, campo, obrigatorio=False, positivo=False):
    """'1.234,5' / '1234.5' / '2' -> Decimal. Vazio -> None (ou erro se obrigatório)."""
    t = (texto or "").strip().replace("R$", "").replace(" ", "")
    if not t:
        if obrigatorio:
            raise ValueError(f"Informe {campo}.")
        return None
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        v = Decimal(t)
    except InvalidOperation:
        raise ValueError(f"{campo[0].upper() + campo[1:]} inválido(a). Ex.: 12,50")
    if v < 0 or (positivo and v == 0):
        raise ValueError(f"{campo[0].upper() + campo[1:]} precisa ser maior que zero.")
    return v


def _hora(texto):
    texto = (texto or "").strip()
    if not texto:
        return None
    m = re.fullmatch(r"([01]?\d|2[0-3]):?([0-5]\d)", texto)
    if not m:
        raise ValueError("Horário inválido. Use o formato 24h, ex.: 14:30.")
    return f"{int(m.group(1)):02d}:{m.group(2)}"


def _brt(dt):
    """timestamptz do banco (UTC) -> horário de Brasília (UTC−3)."""
    from datetime import timezone
    if dt is None or not hasattr(dt, "astimezone"):
        return dt
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone(timedelta(hours=-3)))


def fmt_qtd(v):
    """3.000 -> '3'; 2.500 -> '2,5'."""
    if v is None:
        return ""
    d = Decimal(v).normalize()
    txt = f"{d:f}"
    if "." in txt:
        txt = txt.rstrip("0").rstrip(".")
    return txt.replace(".", ",")


def fmt_brl(v):
    if v is None:
        return ""
    return f"{float(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _txt(dados, chave, limite=200):
    return (dados.get(chave) or "").strip()[:limite] or None


# ─── Produtos ────────────────────────────────────────────────────────────────

def _map_produto(r):
    hoje = date.today()
    venc = r.get("expiry_date")
    qtd, minimo = r["quantity"], r["min_quantity"]
    situacao = "ok"
    if qtd <= 0:
        situacao = "zerado"
    elif minimo and qtd <= minimo:
        situacao = "baixo"
    validade = ""
    if venc:
        if venc < hoje:
            validade = "vencido"
        elif venc <= hoje + timedelta(days=DIAS_VALIDADE_ALERTA):
            validade = "vencendo"
    setor = r.get("setor") or "petshop"
    cat = _cat(r.get("category"), setor)
    return {
        "id": str(r["id"]),
        "setor": setor,
        "nome": r["name"],
        "categoria": r.get("category") or "outros",
        "categoria_rotulo": cat["rotulo"], "categoria_icone": cat["icone"],
        "marca": r.get("brand") or "",
        "unidade": r.get("unit") or "un",
        "qtd": qtd, "qtd_txt": fmt_qtd(qtd),
        "emb_qtd": r.get("pack_size"), "emb_qtd_txt": fmt_qtd(r.get("pack_size")) if r.get("pack_size") else "",
        "emb_nome": r.get("pack_name") or "",
        "emb_txt": (f"{(r.get('pack_name') or 'embalagem')} de {fmt_qtd(r['pack_size'])} {r.get('unit') or 'un'}"
                    if r.get("pack_size") else ""),
        "emb_saldo_txt": (fmt_qtd((qtd / r["pack_size"]).quantize(Decimal("0.1")))
                          if r.get("pack_size") and qtd > 0 else ""),
        "minimo": minimo, "minimo_txt": fmt_qtd(minimo) if minimo else "",
        "custo": r.get("cost_price"), "custo_txt": fmt_brl(r.get("cost_price")),
        "preco": r.get("sale_price"), "preco_txt": fmt_brl(r.get("sale_price")),
        "validade_iso": venc.isoformat() if venc else "",
        "validade_txt": venc.strftime("%d/%m/%Y") if venc else "",
        "dias_validade": (venc - hoje).days if venc else None,
        "lote": r.get("batch") or "",
        "fornecedor": r.get("supplier") or "",
        "codigo": r.get("barcode") or "",
        "obs": r.get("notes") or "",
        "ativo": r.get("active", True),
        "situacao": situacao,     # ok | baixo | zerado
        "validade": validade,     # '' | vencendo | vencido
        "exemplo": bool(r.get("is_sample")),
    }


def listar_produtos(q="", categoria="", filtro="", setor="petshop"):
    _init()
    where, params = ["active", "setor = %s"], [_setor(setor)]
    if q:
        where.append("(lower(name) like lower(%s) or lower(coalesce(brand, '')) like lower(%s) "
                     "or coalesce(barcode, '') = %s)")
        params += [f"%{q}%", f"%{q}%", q]
    if categoria in CATEGORIA:
        where.append("category = %s")
        params.append(categoria)
    if filtro == "baixo":
        where.append("quantity > 0 and min_quantity > 0 and quantity <= min_quantity")
    elif filtro == "zerado":
        where.append("quantity <= 0")
    elif filtro == "repor":
        where.append("(quantity <= 0 or (min_quantity > 0 and quantity <= min_quantity))")
    elif filtro == "vencendo":
        where.append("expiry_date between current_date and current_date + %s")
        params.append(DIAS_VALIDADE_ALERTA)
    elif filtro == "vencido":
        where.append("expiry_date < current_date")
    rows = db._pg_fetchall(
        f"select * from public.petshop_products where {' and '.join(where)} order by lower(name)",
        tuple(params),
    )
    return [_map_produto(r) for r in rows]


def contagem_categorias(setor="petshop"):
    _init()
    rows = db._pg_fetchall(
        "select category, count(*) as n from public.petshop_products where active and setor = %s group by 1",
        (_setor(setor),))
    return {r["category"]: r["n"] for r in rows}


def get_produto(produto_id, setor=None):
    """Produto pelo id. Com `setor`, só devolve se for daquele estoque."""
    _init()
    if not db._uuid_or_none(produto_id):
        return None
    r = db._pg_fetchone("select * from public.petshop_products where id = %s::uuid", (produto_id,))
    if r and setor and (r.get("setor") or "petshop") != setor:
        return None
    return _map_produto(r) if r else None


def _campos_produto(dados, setor="petshop"):
    nome = _txt(dados, "nome", 160)
    if not nome:
        raise ValueError("Informe o nome do produto.")
    categoria = dados.get("categoria") if dados.get("categoria") in _CAT_SETOR[_setor(setor)] else "outros"
    unidade = _txt(dados, "unidade", 20) or "un"
    emb_qtd = _numero(dados.get("emb_qtd"), "o conteúdo da embalagem")
    emb_nome = _txt(dados, "emb_nome", 30)
    if emb_qtd == 0:
        emb_qtd = None
    venc_txt = (dados.get("validade") or "").strip()
    venc = db._parse_date(venc_txt)
    if venc_txt and not venc:
        raise ValueError("Validade inválida. Use dd/mm/aaaa.")
    return {
        "name": nome, "category": categoria, "brand": _txt(dados, "marca", 120),
        "unit": unidade,
        "min_quantity": _numero(dados.get("minimo"), "o estoque mínimo") or Decimal(0),
        "cost_price": _numero(dados.get("custo"), "o custo"),
        "sale_price": _numero(dados.get("preco"), "o preço de venda"),
        "expiry_date": venc.isoformat() if venc else None,
        "batch": _txt(dados, "lote", 60), "supplier": _txt(dados, "fornecedor", 120),
        "barcode": _txt(dados, "codigo", 60), "notes": _txt(dados, "obs", 1000),
        "pack_size": emb_qtd, "pack_name": (emb_nome or "frasco") if emb_qtd else None,
    }


def criar_produto(dados, usuario="", exemplo=False, setor="petshop"):
    """Cria o produto; a quantidade inicial entra como movimentação 'Estoque inicial'."""
    _init()
    setor = _setor(setor)
    campos = _campos_produto(dados, setor)
    campos["is_sample"] = bool(exemplo)
    campos["setor"] = setor
    inicial = _numero(dados.get("quantidade"), "a quantidade inicial") or Decimal(0)
    cols = list(campos)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"insert into public.petshop_products ({', '.join(cols)}, quantity) "
                f"values ({', '.join(['%s'] * len(cols))}, %s) returning id",
                tuple(campos[c] for c in cols) + (inicial,),
            )
            novo_id = cur.fetchone()[0]
            if inicial > 0:
                cur.execute(
                    """insert into public.petshop_stock_moves
                         (product_id, kind, quantity, balance, unit_price, notes, created_by)
                       values (%s, 'entrada', %s, %s, %s, 'Estoque inicial', %s)""",
                    (novo_id, inicial, inicial, campos["cost_price"], usuario or None),
                )
        conn.commit()
    return str(novo_id)


def atualizar_produto(produto_id, dados, setor="petshop"):
    """Edita os dados do produto. A quantidade só muda por movimentação."""
    _init()
    if not db._uuid_or_none(produto_id):
        raise ValueError("Produto não encontrado.")
    campos = _campos_produto(dados, setor)
    sets = ", ".join(f"{c} = %s" for c in campos)
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"update public.petshop_products set {sets}, updated_at = now() "
                f"where id = %s::uuid and setor = %s",
                tuple(campos.values()) + (produto_id, _setor(setor)),
            )
        conn.commit()


def arquivar_produto(produto_id):
    """Some das listas mas mantém o histórico (vendas antigas continuam contando)."""
    _init()
    if not db._uuid_or_none(produto_id):
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.petshop_products set active = false, updated_at = now() "
                        "where id = %s::uuid", (produto_id,))
        conn.commit()


def movimentar(produto_id, tipo, quantidade, preco=None, obs="", usuario=""):
    """Registra a movimentação e atualiza o saldo na mesma transação.

    entrada/venda/uso/perda: `quantidade` é quanto entra ou sai.
    ajuste: `quantidade` é o saldo contado na prateleira.
    """
    _init()
    if tipo not in TIPOS_MOV:
        raise ValueError("Tipo de movimentação inválido.")
    if not db._uuid_or_none(produto_id):
        raise ValueError("Produto não encontrado.")
    ajuste = tipo == "ajuste"
    qtd = _numero(quantidade, "a quantidade", obrigatorio=True, positivo=not ajuste)
    valor = _numero(preco, "o valor unitário")
    preco_informado = valor is not None
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("select quantity, unit, sale_price, cost_price from public.petshop_products "
                        "where id = %s::uuid for update", (produto_id,))
            row = cur.fetchone()
            if not row:
                raise ValueError("Produto não encontrado.")
            saldo, unidade, preco_venda, custo = row
            if ajuste:
                delta = qtd - saldo
                if delta == 0:
                    raise ValueError("A contagem é igual ao saldo atual; nada a ajustar.")
            else:
                delta = qtd * TIPOS_MOV[tipo][1]
                if saldo + delta < 0:
                    raise ValueError(f"Só há {fmt_qtd(saldo)} {unidade} em estoque.")
            if valor is None:
                valor = preco_venda if tipo == "venda" else custo if tipo == "entrada" else None
            novo = saldo + delta
            cur.execute(
                """insert into public.petshop_stock_moves
                     (product_id, kind, quantity, balance, unit_price, notes, created_by)
                   values (%s::uuid, %s, %s, %s, %s, %s, %s)""",
                (produto_id, tipo, delta, novo, valor, (obs or "").strip()[:300] or None, usuario or None),
            )
            # Na entrada com custo informado, o custo do produto passa a ser o da última compra.
            if tipo == "entrada" and preco_informado:
                cur.execute("update public.petshop_products set quantity = %s, cost_price = %s, "
                            "updated_at = now() where id = %s::uuid", (novo, valor, produto_id))
            else:
                cur.execute("update public.petshop_products set quantity = %s, updated_at = now() "
                            "where id = %s::uuid", (novo, produto_id))
        conn.commit()
    return novo


def mover_na_transacao(cur, produto_id, tipo, qtd, obs="", usuario="", ref_kind=None, ref_id=None,
                       permitir_negativo=False):
    """Entrada/uso/perda/venda dentro de uma transação já aberta (quem chama dá o commit).

    `qtd` é Decimal > 0. Com `permitir_negativo`, a saída é gravada mesmo sem saldo
    (o procedimento já aconteceu; o saldo negativo avisa que a contagem está errada).
    Devolve {"move_id", "saldo", "nome", "unidade"}.
    """
    if tipo not in TIPOS_MOV or tipo == "ajuste":
        raise ValueError("Tipo de movimentação inválido.")
    if qtd is None or qtd <= 0:
        raise ValueError("A quantidade precisa ser maior que zero.")
    cur.execute("select quantity, unit, name from public.petshop_products where id = %s::uuid for update",
                (str(produto_id),))
    row = cur.fetchone()
    if not row:
        raise ValueError("Produto não encontrado.")
    saldo, unidade, nome = row[0], row[1], row[2]
    delta = qtd * TIPOS_MOV[tipo][1]
    if saldo + delta < 0 and not permitir_negativo:
        raise ValueError(f"Só há {fmt_qtd(saldo)} {unidade} de {nome} em estoque.")
    novo = saldo + delta
    cur.execute(
        """insert into public.petshop_stock_moves
             (product_id, kind, quantity, balance, notes, created_by, ref_kind, ref_id)
           values (%s::uuid, %s, %s, %s, %s, %s, %s, %s) returning id""",
        (str(produto_id), tipo, delta, novo, (obs or "").strip()[:300] or None, usuario or None,
         ref_kind, str(ref_id) if ref_id else None),
    )
    move_id = cur.fetchone()[0]
    cur.execute("update public.petshop_products set quantity = %s, updated_at = now() where id = %s::uuid",
                (novo, str(produto_id)))
    return {"move_id": move_id, "saldo": novo, "nome": nome, "unidade": unidade}


def _map_mov(r):
    rotulo, _, classe, icone = TIPOS_MOV.get(r["kind"], ("?", 0, "pill-gray", "bi-dot"))
    qtd = r["quantity"]
    total = abs(qtd) * r["unit_price"] if r.get("unit_price") is not None else None
    return {
        "id": str(r["id"]),
        "tipo": r["kind"], "tipo_rotulo": rotulo, "classe": classe, "icone": icone,
        "qtd": qtd, "qtd_txt": ("+" if qtd > 0 else "−") + fmt_qtd(abs(qtd)),
        "saldo_txt": fmt_qtd(r["balance"]),
        "preco_txt": fmt_brl(r.get("unit_price")),
        "total_txt": fmt_brl(total) if total is not None else "",
        "obs": r.get("notes") or "",
        "por": r.get("created_by") or "",
        "quando": _brt(r["created_at"]).strftime("%d/%m/%Y %H:%M"),
        "produto": r.get("product_name") or "", "id_produto": str(r["product_id"]),
        "unidade": r.get("unit") or "",
        # De onde veio (ticket/consulta/vacina): a tela monta o link.
        "ref_kind": r.get("ref_kind") or "", "ref_id": r.get("ref_id") or "",
        "ref_rotulo": ORIGENS_USO.get(r.get("ref_kind") or "", ("", ""))[0],
        "ref_cliente": r.get("u_client") or "", "ref_animal": r.get("u_animal") or "",
        "ref_pet": (r.get("u_pet") or "").title(),
    }


def movimentos_produto(produto_id, limite=60):
    _init()
    if not db._uuid_or_none(produto_id):
        return []
    rows = db._pg_fetchall(
        """select m.*, p.unit, u.client_ref as u_client, u.animal_ref as u_animal, u.pet_name as u_pet
             from public.petshop_stock_moves m
             join public.petshop_products p on p.id = m.product_id
             left join lateral (
                   select su.client_ref, su.animal_ref, su.pet_name from public.stock_usage su
                    where m.ref_kind is not null and (su.move_id = m.id or su.return_move_id = m.id)
                    limit 1) u on true
            where m.product_id = %s::uuid order by m.created_at desc limit %s""",
        (produto_id, limite),
    )
    return [_map_mov(r) for r in rows]


def movimentos_recentes(limite=12, setor="petshop"):
    _init()
    rows = db._pg_fetchall(
        """select m.*, p.name as product_name, p.unit from public.petshop_stock_moves m
             join public.petshop_products p on p.id = m.product_id
            where p.setor = %s
            order by m.created_at desc limit %s""",
        (_setor(setor), limite),
    )
    return [_map_mov(r) for r in rows]


# ─── Banho e tosa ────────────────────────────────────────────────────────────

def _contato(r):
    """Telefone do tutor + link de WhatsApp com aviso de 'pronto para buscar'."""
    from urllib.parse import quote
    from .aparencia import nome_clinica
    fone = (r.get("phone") or "").strip()
    d = re.sub(r"\D", "", fone)
    if len(d) in (10, 11):
        d = "55" + d
    if len(d) < 12:
        return {"fone": fone, "zap": ""}
    primeiro = (r.get("tutor_name") or "").split(" ")[0].title()
    msg = (f"Olá{', ' + primeiro if primeiro else ''}! Aqui é da {nome_clinica()}. "
           f"O(a) {(r.get('pet_name') or 'seu pet').title()} já está prontinho(a) para buscar. 🐾")
    return {"fone": fone, "zap": f"https://wa.me/{d}?text={quote(msg)}"}


def _zap_confirmacao(r):
    """WhatsApp para a equipe confirmar com o tutor um pedido feito pelo portal."""
    from urllib.parse import quote
    from .aparencia import nome_clinica
    d = re.sub(r"\D", "", r.get("phone") or "")
    if len(d) in (10, 11):
        d = "55" + d
    if len(d) < 12:
        return ""
    primeiro = (r.get("tutor_name") or "").split(" ")[0].title()
    quando = r["service_date"].strftime("%d/%m")
    if r.get("start_time"):
        quando += " às " + r["start_time"].strftime("%H:%M")
    msg = (f"Olá{', ' + primeiro if primeiro else ''}! Aqui é da {nome_clinica()}. "
           f"Confirmamos o banho/tosa do(a) {(r.get('pet_name') or 'seu pet').title()} "
           f"no dia {quando}. Até lá! 🐾")
    return f"https://wa.me/{d}?text={quote(msg)}"


def _map_servico(r):
    rotulo, classe = STATUS_SERVICO.get(r["status"], ("?", "pill-gray"))
    pendente = bool(r.get("pending")) and r["status"] == "agendado"
    if pendente:
        rotulo, classe = "Aguardando confirmação", "pill-amber"
    origem = r.get("source") or "equipe"
    return {
        **_contato(r),
        "origem": origem, "pelo_portal": origem == "portal", "pendente": pendente,
        "zap_confirmar": _zap_confirmacao(r) if origem == "portal" and r["status"] == "agendado" else "",
        "id": str(r["id"]),
        "data": r["service_date"].strftime("%d/%m/%Y"),
        "data_iso": r["service_date"].isoformat(),
        "dia_semana": ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"][r["service_date"].weekday()],
        "hora": r["start_time"].strftime("%H:%M") if r.get("start_time") else "",
        "pet": r["pet_name"], "tutor": r.get("tutor_name") or "",
        "id_cliente": str(r["client_id"]) if r.get("client_id") else "",
        "id_animal": str(r["animal_id"]) if r.get("animal_id") else "",
        "servicos": list(r.get("services") or []),
        "preco": r.get("price"), "preco_txt": fmt_brl(r.get("price")),
        "status": r["status"], "status_rotulo": rotulo, "status_classe": classe,
        "pago": r.get("paid_at") is not None,
        "forma": r.get("payment_method") or "",
        "obs": r.get("notes") or "",
        "exemplo": bool(r.get("is_sample")),
        # Quem fez (comissões; coluna criada por comissoes_db._init).
        "profissional_id": str(r["staff_member_id"]) if r.get("staff_member_id") else "",
        # Pacote de banho e tosa usado (colunas criadas por pacotes_db._init).
        "pacote_id": str(r["package_id"]) if r.get("package_id") else "",
        "pacote_valor_txt": fmt_brl(r.get("package_value")),
    }


def servicos_do_dia(dia):
    _init()
    rows = db._pg_fetchall(
        """select * from public.petshop_services where service_date = %s
            order by (status = 'cancelado'), start_time nulls last, created_at""",
        (dia,),
    )
    return [_map_servico(r) for r in rows]


def servicos_proximos(dias=7):
    _init()
    rows = db._pg_fetchall(
        """select * from public.petshop_services
            where service_date > current_date and service_date <= current_date + %s
              and status <> 'cancelado'
            order by service_date, start_time nulls last""",
        (dias,),
    )
    return [_map_servico(r) for r in rows]


def criar_servico(dados, id_cliente="", id_animal="", usuario="", exemplo=False):
    _init()
    client = db._resolve_client_pg(id_cliente) if id_cliente else None
    animal = db._resolve_animal_pg(id_animal) if id_animal else None
    pet = (animal or {}).get("name") or _txt(dados, "pet", 120)
    if not pet:
        raise ValueError("Informe o nome do pet.")
    tutor = (client or {}).get("name") or _txt(dados, "tutor", 160)
    fone = ((client or {}).get("mobile") or (client or {}).get("phone") or _txt(dados, "telefone", 30))
    dia = db._parse_date(dados.get("data"))
    if not dia:
        raise ValueError("Informe o dia do serviço.")
    servicos = [s for s in (dados.getlist("servicos") if hasattr(dados, "getlist") else dados.get("servicos") or [])
                if s in SERVICOS]
    extra = _txt(dados, "servico_extra", 80)
    if extra:
        servicos.append(extra)
    if not servicos:
        raise ValueError("Marque pelo menos um serviço.")
    preco = _numero(dados.get("preco"), "o valor")
    ja_pago = dados.get("ja_pago") == "1"
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.petshop_services
                     (service_date, start_time, client_id, animal_id, pet_name, tutor_name, phone,
                      services, price, paid_at, payment_method, notes, created_by, is_sample)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id""",
                (dia.isoformat(), _hora(dados.get("hora")),
                 client["id"] if client else None, animal["id"] if animal else None,
                 pet, tutor, fone, servicos, preco,
                 date.today().isoformat() if ja_pago else None,
                 _txt(dados, "forma", 40) if ja_pago else None,
                 _txt(dados, "obs", 1000), usuario or None, bool(exemplo)),
            )
            novo_id = str(cur.fetchone()[0])
            # "Usar pacote": desconta 1 sessão; o valor digitado vira o extra fora do pacote.
            if dados.get("usar_pacote") == "1" and animal:
                from . import pacotes_db
                pacotes_db.usar_no_servico(cur, novo_id, dados.get("pacote_id") or None, usuario,
                                           valor_extra=preco, guardar_preco=False)
        conn.commit()
    if exemplo:
        return novo_id
    return dia


def mudar_status_servico(servico_id, status):
    _init()
    if status not in STATUS_SERVICO or not db._uuid_or_none(servico_id):
        raise ValueError("Status inválido.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            # Qualquer mudança feita pela equipe resolve o pedido do portal.
            cur.execute("update public.petshop_services set status = %s, pending = false, updated_at = now() "
                        "where id = %s::uuid", (status, servico_id))
            if status == "cancelado":
                _devolver_pacote(cur, servico_id, "Serviço cancelado")
        conn.commit()


def pagar_servico(servico_id, forma, desfazer=False):
    _init()
    if not db._uuid_or_none(servico_id):
        raise ValueError("Serviço não encontrado.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            if desfazer:
                cur.execute("update public.petshop_services set paid_at = null, payment_method = null, "
                            "updated_at = now() where id = %s::uuid", (servico_id,))
            else:
                cur.execute("update public.petshop_services set paid_at = current_date, payment_method = %s, "
                            "updated_at = now() where id = %s::uuid",
                            ((forma or "").strip()[:40] or None, servico_id))
        conn.commit()


def apagar_servico(servico_id):
    _init()
    if not db._uuid_or_none(servico_id):
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            _devolver_pacote(cur, servico_id, "Serviço apagado")
            cur.execute("delete from public.petshop_services where id = %s::uuid", (servico_id,))
        conn.commit()


def _devolver_pacote(cur, servico_id, motivo):
    """Devolve a sessão do pacote usada pelo serviço (se a tabela de pacotes existir)."""
    from . import pacotes_db
    pacotes_db._init()
    return pacotes_db.devolver_na_transacao(cur, servico_id, motivo)


def confirmar_servico(servico_id, preco=None):
    """A equipe confirma o pedido do portal (e, se quiser, acerta o valor)."""
    _init()
    if not db._uuid_or_none(servico_id):
        raise ValueError("Serviço não encontrado.")
    valor = _numero(preco, "o valor")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.petshop_services set pending = false, price = coalesce(%s, price), "
                        "updated_at = now() where id = %s::uuid and status = 'agendado'",
                        (valor, servico_id))
            if cur.rowcount == 0:
                raise ValueError("Este pedido não está mais aguardando confirmação.")
        conn.commit()


def pedidos_pendentes():
    """Pedidos do portal que ainda esperam a equipe confirmar (de hoje em diante)."""
    _init()
    rows = db._pg_fetchall(
        """select * from public.petshop_services
            where pending and status = 'agendado' and service_date >= %s
            order by service_date, start_time nulls last, created_at""",
        (agora_local().date().isoformat(),),
    )
    return [_map_servico(r) for r in rows]


# ─── Vagas do banho e tosa (capacidade) ──────────────────────────────────────
#
# A grade semanal e as regras do portal ficam em app_settings (key 'petshop_banho');
# os dias fechados ficam em petshop_closed_days. Cada horário comporta N pets;
# qualquer serviço não cancelado ocupa uma vaga no horário em que começa.

CHAVE_CONFIG_BANHO = "petshop_banho"
DIAS_SEMANA = ["Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo"]
DIAS_CURTOS = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
INTERVALOS = [15, 20, 30, 40, 45, 60, 90, 120]
ANTECEDENCIAS = [3, 7, 14, 21, 30, 45, 60, 90]
PRAZOS_MINIMOS = [(0, "Sem prazo mínimo"), (1, "Até 1 hora antes"), (2, "Até 2 horas antes"),
                  (3, "Até 3 horas antes"), (4, "Até 4 horas antes"), (6, "Até 6 horas antes"),
                  (12, "Até 12 horas antes"), (24, "Até 1 dia antes"), (48, "Até 2 dias antes")]
VAGAS_MAX_HORARIO = 50

_CFG_CACHE = None          # (instante, config) — usado só para o menu do portal
_CFG_CACHE_SEG = 30


def agora_local():
    """Agora no horário de Brasília (sem fuso), independente do fuso do servidor."""
    from datetime import datetime, timezone
    return datetime.now(timezone(timedelta(hours=-3))).replace(tzinfo=None)


def _dia_padrao(aberto=True, inicio="08:00", fim="18:00", pausa_ini="12:00", pausa_fim="13:00"):
    return {"aberto": aberto, "inicio": inicio, "fim": fim, "intervalo": 60, "vagas": 2,
            "pausa_ini": pausa_ini, "pausa_fim": pausa_fim}


def config_banho_padrao():
    return {
        "configurado": False,
        "grade": [_dia_padrao() for _ in range(5)]
                 + [_dia_padrao(True, "08:00", "12:00", "", ""), _dia_padrao(False, "08:00", "12:00", "", "")],
        "portal_ativo": False,       # tutor pode agendar pelo portal
        "exige_aprovacao": True,     # pedido entra aguardando a equipe confirmar
        "mostrar_precos": False,
        "mostrar_vagas": "numero",   # 'numero' (quantas restam) | 'status' (só disponível/lotado)
        "antecedencia_dias": 30,     # até quantos dias à frente o tutor pode agendar
        "prazo_min_horas": 2,        # até quantas horas antes do horário
        "servicos_portal": list(SERVICOS),
        "precos": {},                # serviço -> 'a partir de' (texto '50,00')
        "aviso_portal": "",
    }


def _min(hhmm):
    h, m = str(hhmm).split(":")
    return int(h) * 60 + int(m)


def _hhmm(minutos):
    return f"{minutos // 60:02d}:{minutos % 60:02d}"


def _hora_ok(valor, padrao=""):
    try:
        return _hora(valor) or padrao
    except ValueError:
        return padrao


def _int_em(valor, opcoes, padrao):
    try:
        v = int(valor)
    except (TypeError, ValueError):
        return padrao
    return v if v in opcoes else padrao


def _normalizar_config(v):
    """Junta o que está salvo com o padrão, descartando valores inválidos."""
    cfg = config_banho_padrao()
    v = v if isinstance(v, dict) else {}
    grade = v.get("grade") if isinstance(v.get("grade"), list) else []
    for i in range(7):
        g = grade[i] if i < len(grade) and isinstance(grade[i], dict) else {}
        p = cfg["grade"][i]
        try:
            vagas = max(1, min(VAGAS_MAX_HORARIO, int(g.get("vagas", p["vagas"]))))
        except (TypeError, ValueError):
            vagas = p["vagas"]
        cfg["grade"][i] = {
            "aberto": bool(g.get("aberto", p["aberto"])),
            "inicio": _hora_ok(g.get("inicio"), p["inicio"]),
            "fim": _hora_ok(g.get("fim"), p["fim"]),
            "intervalo": _int_em(g.get("intervalo"), INTERVALOS, p["intervalo"]),
            "vagas": vagas,
            "pausa_ini": _hora_ok(g.get("pausa_ini"), p["pausa_ini"] if "pausa_ini" not in g else ""),
            "pausa_fim": _hora_ok(g.get("pausa_fim"), p["pausa_fim"] if "pausa_fim" not in g else ""),
        }
    for k in ("configurado", "portal_ativo", "exige_aprovacao", "mostrar_precos"):
        if k in v:
            cfg[k] = bool(v[k])
    if v.get("mostrar_vagas") in ("numero", "status"):
        cfg["mostrar_vagas"] = v["mostrar_vagas"]
    cfg["antecedencia_dias"] = _int_em(v.get("antecedencia_dias"), ANTECEDENCIAS, cfg["antecedencia_dias"])
    cfg["prazo_min_horas"] = _int_em(v.get("prazo_min_horas"), [p for p, _ in PRAZOS_MINIMOS], cfg["prazo_min_horas"])
    if isinstance(v.get("servicos_portal"), list):
        cfg["servicos_portal"] = [s for s in SERVICOS if s in v["servicos_portal"]]
    if isinstance(v.get("precos"), dict):
        cfg["precos"] = {s: str(p) for s, p in v["precos"].items() if s in SERVICOS and p}
    cfg["aviso_portal"] = str(v.get("aviso_portal") or "")[:300]
    return cfg


def config_banho(cache=False):
    """Grade de vagas + regras do portal. `cache=True` aceita uma cópia de até 30 s."""
    global _CFG_CACHE
    import copy
    import time
    if cache and _CFG_CACHE and time.monotonic() - _CFG_CACHE[0] < _CFG_CACHE_SEG:
        return copy.deepcopy(_CFG_CACHE[1])
    _init()
    row = db._pg_fetchone("select value from public.app_settings where key = %s", (CHAVE_CONFIG_BANHO,))
    cfg = _normalizar_config((row or {}).get("value"))
    _CFG_CACHE = (time.monotonic(), cfg)
    return copy.deepcopy(cfg)


def salvar_config_banho(form):
    """Grava a grade semanal e as regras do portal a partir do formulário."""
    _init()
    grade = []
    for i, nome in enumerate(DIAS_SEMANA):
        aberto = form.get(f"aberto_{i}") == "1"
        inicio = _hora_ok(form.get(f"inicio_{i}"))
        fim = _hora_ok(form.get(f"fim_{i}"))
        pausa_ini = _hora_ok(form.get(f"pausa_ini_{i}"))
        pausa_fim = _hora_ok(form.get(f"pausa_fim_{i}"))
        intervalo = _int_em(form.get(f"intervalo_{i}"), INTERVALOS, 60)
        try:
            vagas = int(form.get(f"vagas_{i}") or 0)
        except ValueError:
            vagas = 0
        if aberto:
            if not inicio or not fim or _min(fim) <= _min(inicio):
                raise ValueError(f"{nome}: o horário de término precisa ser depois do início.")
            if not 1 <= vagas <= VAGAS_MAX_HORARIO:
                raise ValueError(f"{nome}: informe de 1 a {VAGAS_MAX_HORARIO} pets por horário.")
            if bool(pausa_ini) != bool(pausa_fim):
                raise ValueError(f"{nome}: informe o começo e o fim da pausa (ou deixe os dois sem pausa).")
            if pausa_ini and _min(pausa_fim) <= _min(pausa_ini):
                raise ValueError(f"{nome}: o fim da pausa precisa ser depois do começo.")
        grade.append({"aberto": aberto, "inicio": inicio or "08:00", "fim": fim or "18:00",
                      "intervalo": intervalo, "vagas": max(1, min(VAGAS_MAX_HORARIO, vagas or 1)),
                      "pausa_ini": pausa_ini, "pausa_fim": pausa_fim})
        if aberto and not horarios_grade(grade[-1]):
            raise ValueError(f"{nome}: nenhum horário cabe entre {inicio} e {fim}.")
    getlist = form.getlist if hasattr(form, "getlist") else (lambda k: form.get(k) or [])
    precos = {}
    for i, s in enumerate(SERVICOS):
        valor = _numero(form.get(f"preco_{i}"), f"o preço de {s.lower()}")
        if valor is not None:
            precos[s] = fmt_brl(valor)
    servicos_portal = [s for s in SERVICOS if s in getlist("servicos_portal")]
    portal_ativo = form.get("portal_ativo") == "1"
    if portal_ativo and not servicos_portal:
        raise ValueError("Marque pelo menos um serviço que o tutor pode agendar pelo portal.")
    cfg = _normalizar_config({
        "configurado": True, "grade": grade,
        "portal_ativo": portal_ativo,
        "exige_aprovacao": form.get("exige_aprovacao") == "1",
        "mostrar_precos": form.get("mostrar_precos") == "1",
        "mostrar_vagas": form.get("mostrar_vagas"),
        "antecedencia_dias": form.get("antecedencia_dias"),
        "prazo_min_horas": form.get("prazo_min_horas"),
        "servicos_portal": servicos_portal, "precos": precos,
        "aviso_portal": (form.get("aviso_portal") or "").strip(),
    })
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.app_settings (key, value, updated_at) values (%s, %s, now())
                   on conflict (key) do update set value = excluded.value, updated_at = now()""",
                (CHAVE_CONFIG_BANHO, db.Json(cfg)),
            )
        conn.commit()
    global _CFG_CACHE
    _CFG_CACHE = None
    return cfg


def horarios_grade(g):
    """Minutos de início de cada horário do dia (pula a pausa)."""
    if not g.get("aberto"):
        return []
    ini, fim, passo = _min(g["inicio"]), _min(g["fim"]), int(g["intervalo"])
    pausa = (_min(g["pausa_ini"]), _min(g["pausa_fim"])) if g.get("pausa_ini") and g.get("pausa_fim") else None
    return [t for t in range(ini, fim, passo) if not (pausa and pausa[0] <= t < pausa[1])]


def vagas_por_dia_semana(cfg):
    """Capacidade total de cada dia da semana (para a tela de configuração)."""
    return [len(horarios_grade(g)) * g["vagas"] for g in cfg["grade"]]


def _montar_dia(cfg, dia, motivo_fechado, ocupacao, limite=None):
    """Vagas de um dia. `ocupacao`: [(minuto de início ou None, nº de pets)].
    Horários antes de `limite` (datetime) contam como encerrados."""
    from datetime import datetime, time as dtime
    g = cfg["grade"][dia.weekday()]
    slots = [] if motivo_fechado is not None else horarios_grade(g)
    passo, cap = int(g["intervalo"]), int(g["vagas"])
    ocup = {s: 0 for s in slots}
    extras = 0                      # sem horário ou fora da grade: só contam no total do dia
    for t, n in ocupacao:
        alvo = next((s for s in slots if s <= t < s + passo), None) if t is not None else None
        if alvo is None:
            extras += n
        else:
            ocup[alvo] += n
    horarios = []
    for s in slots:
        passou = limite is not None and datetime.combine(dia, dtime(s // 60, s % 60)) < limite
        horarios.append({"hora": _hhmm(s), "capacidade": cap, "ocupados": ocup[s],
                         "livres": 0 if passou else max(0, cap - ocup[s]), "passou": passou})
    livres = max(0, sum(h["livres"] for h in horarios) - extras)
    for h in horarios:
        h["livres"] = min(h["livres"], livres)
        h["lotado"] = not h["passou"] and h["livres"] == 0
    capacidade = cap * len(slots)
    ocupados = sum(n for _, n in ocupacao)
    fechado = motivo_fechado is not None or not slots
    return {
        "data": dia, "iso": dia.isoformat(), "rotulo": dia.strftime("%d/%m"),
        "dia_semana": DIAS_CURTOS[dia.weekday()], "dia_semana_longo": DIAS_SEMANA[dia.weekday()],
        "fechado": fechado, "motivo": (motivo_fechado or "Fechado") if fechado else "",
        "capacidade": capacidade, "ocupados": ocupados, "livres": livres,
        "encerrado": not fechado and livres == 0 and all(h["passou"] for h in horarios),
        "pct": min(100, round(ocupados * 100 / capacidade)) if capacidade else 0,
        "horarios": horarios,
    }


def _minuto(t):
    return t.hour * 60 + t.minute if t is not None else None


def dias_fechados(inicio, fim=None):
    _init()
    rows = db._pg_fetchall(
        "select day, reason from public.petshop_closed_days where day >= %s"
        + (" and day <= %s" if fim else "") + " order by day",
        (inicio.isoformat(), fim.isoformat()) if fim else (inicio.isoformat(),),
    )
    return [{"data": r["day"], "iso": r["day"].isoformat(), "rotulo": r["day"].strftime("%d/%m/%Y"),
             "dia_semana": DIAS_CURTOS[r["day"].weekday()], "motivo": r.get("reason") or ""} for r in rows]


def vagas_periodo(inicio=None, dias=7, prazo_horas=0, cfg=None):
    """Vagas de `dias` dias a partir de `inicio` (padrão: hoje). Horários que já
    passaram (ou dentro do prazo mínimo, em horas) não contam como livres."""
    _init()
    cfg = cfg or config_banho()
    agora = agora_local()
    inicio = inicio or agora.date()
    fim = inicio + timedelta(days=max(1, dias) - 1)
    fechados = {f["data"]: f["motivo"] or "Fechado" for f in dias_fechados(inicio, fim)}
    rows = db._pg_fetchall(
        """select service_date, start_time, count(*) as n from public.petshop_services
            where service_date between %s and %s and status <> 'cancelado' group by 1, 2""",
        (inicio.isoformat(), fim.isoformat()),
    )
    ocupacao = {}
    for r in rows:
        ocupacao.setdefault(r["service_date"], []).append((_minuto(r["start_time"]), r["n"]))
    limite = agora + timedelta(hours=prazo_horas)
    return [_montar_dia(cfg, d, fechados.get(d), ocupacao.get(d, []), limite)
            for d in (inicio + timedelta(days=i) for i in range((fim - inicio).days + 1))]


def fechar_dia(dia_txt, motivo="", usuario=""):
    _init()
    dia = db._parse_date(dia_txt)
    if not dia:
        raise ValueError("Informe o dia que o banho e tosa não vai abrir.")
    if dia < agora_local().date():
        raise ValueError("Escolha um dia de hoje em diante.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.petshop_closed_days (day, reason, created_by) values (%s, %s, %s)
                   on conflict (day) do update set reason = excluded.reason""",
                (dia.isoformat(), (motivo or "").strip()[:120] or None, usuario or None),
            )
        conn.commit()
    return dia


def abrir_dia(dia_txt):
    _init()
    dia = db._parse_date(dia_txt)
    if not dia:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.petshop_closed_days where day = %s", (dia.isoformat(),))
        conn.commit()


# ─── Agendamento pelo portal do tutor ────────────────────────────────────────

def _preco_estimado(cfg, servicos):
    """Soma dos preços 'a partir de' — só quando todos os serviços têm preço."""
    if not servicos or any(s not in cfg["precos"] for s in servicos):
        return None
    return sum((_numero(cfg["precos"][s], "o preço") or Decimal(0)) for s in servicos)


def agendar_pelo_portal(id_cliente, id_animal, data_txt, hora_txt, servicos, obs=""):
    """Reserva o horário para o pet do tutor. Quem chama já conferiu que o pet
    é do tutor logado. Devolve o serviço criado (dict de _map_servico)."""
    _init()
    cfg = config_banho()
    if not cfg["portal_ativo"]:
        raise ValueError("O agendamento de banho e tosa pelo portal não está disponível no momento.")
    agora = agora_local()
    dia = db._parse_date(data_txt)
    if not dia or dia < agora.date() or dia > agora.date() + timedelta(days=cfg["antecedencia_dias"]):
        raise ValueError("Escolha um dia dentro do período disponível.")
    hora = _hora_ok(hora_txt)
    if not hora:
        raise ValueError("Escolha um horário livre.")
    escolhidos = [s for s in SERVICOS if s in (servicos or []) and s in cfg["servicos_portal"]]
    if not escolhidos:
        raise ValueError("Escolha pelo menos um serviço.")
    client = db._resolve_client_pg(id_cliente)
    animal = db._resolve_animal_pg(id_animal)
    if not client or not animal or str(animal.get("client_id")) != str(client["id"]):
        raise ValueError("Pet não encontrado.")
    pet = animal.get("name") or "Pet"
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            # Um pedido por vez em cada dia: evita que dois tutores peguem a última vaga juntos.
            cur.execute("select pg_advisory_xact_lock(hashtext(%s))", (f"petshop_banho:{dia.isoformat()}",))
            cur.execute("select 1 from public.petshop_services where animal_id = %s and service_date = %s "
                        "and status <> 'cancelado' limit 1", (animal["id"], dia.isoformat()))
            if cur.fetchone():
                raise ValueError(f"{pet.title()} já tem banho/tosa marcado neste dia.")
            cur.execute("select reason from public.petshop_closed_days where day = %s", (dia.isoformat(),))
            fechado = cur.fetchone()
            cur.execute("select start_time, count(*) from public.petshop_services where service_date = %s "
                        "and status <> 'cancelado' group by 1", (dia.isoformat(),))
            ocupacao = [(_minuto(t), n) for t, n in cur.fetchall()]
            info = _montar_dia(cfg, dia, (fechado[0] or "Fechado") if fechado else None, ocupacao,
                               agora + timedelta(hours=cfg["prazo_min_horas"]))
            h = next((x for x in info["horarios"] if x["hora"] == hora), None)
            if not h or h["passou"]:
                raise ValueError("Este horário não está disponível. Escolha outro.")
            if h["livres"] <= 0:
                raise ValueError("Este horário acabou de lotar. Escolha outro.")
            cur.execute(
                """insert into public.petshop_services
                     (service_date, start_time, client_id, animal_id, pet_name, tutor_name, phone,
                      services, price, notes, created_by, source, pending)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'Portal do tutor', 'portal', %s)
                   returning *""",
                (dia.isoformat(), hora, client["id"], animal["id"], pet, client.get("name"),
                 client.get("mobile") or client.get("phone"), escolhidos, _preco_estimado(cfg, escolhidos),
                 (obs or "").strip()[:500] or None, bool(cfg["exige_aprovacao"])),
            )
            cols = [c.name for c in cur.description]
            novo = dict(zip(cols, cur.fetchone()))
            # Pet com pacote que cobre o serviço: já desconta a sessão (volta se desmarcar).
            from . import pacotes_db
            pacotes_db._init()
            if pacotes_db.melhor_pacote(animal["id"], escolhidos, dia, cur):
                pacotes_db.usar_no_servico(cur, str(novo["id"]), None, "Portal do tutor")
                cur.execute("select * from public.petshop_services where id = %s", (novo["id"],))
                novo = dict(zip([c.name for c in cur.description], cur.fetchone()))
        conn.commit()
    return _map_servico(novo)


def servicos_do_tutor(ids_clientes, id_servico=None):
    """Banhos/tosas do tutor de hoje em diante (ou um só, se `id_servico`)."""
    _init()
    ids = [i for i in (db._uuid_or_none(c) for c in ids_clientes) if i]
    if not ids:
        return []
    if id_servico:
        if not db._uuid_or_none(id_servico):
            return []
        rows = db._pg_fetchall("select * from public.petshop_services where id = %s::uuid "
                               "and client_id = any(%s::uuid[])", (id_servico, ids))
    else:
        rows = db._pg_fetchall(
            """select * from public.petshop_services
                where client_id = any(%s::uuid[]) and service_date >= %s
                  and status in ('agendado', 'andamento', 'pronto', 'cancelado')
                order by service_date, start_time nulls last limit 20""",
            (ids, agora_local().date().isoformat()))
    return [_map_servico(r) for r in rows]


def cancelar_pelo_portal(servico_id, ids_clientes):
    """O tutor desmarca: só o que ainda está agendado e dentro do prazo mínimo."""
    _init()
    s = (servicos_do_tutor(ids_clientes, servico_id) or [None])[0]
    if not s or s["status"] != "agendado":
        raise ValueError("Este agendamento não pode mais ser desmarcado pelo portal.")
    cfg = config_banho()
    from datetime import datetime
    quando = datetime.fromisoformat(s["data_iso"] + "T" + (s["hora"] or "00:00"))
    if not s["pendente"] and quando < agora_local() + timedelta(hours=cfg["prazo_min_horas"]):
        raise ValueError("Está muito em cima da hora para desmarcar pelo portal. Fale com a clínica.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.petshop_services set status = 'cancelado', pending = false, "
                        "notes = concat_ws(' · ', notes, 'Desmarcado pelo tutor no portal'), updated_at = now() "
                        "where id = %s::uuid and status = 'agendado'", (servico_id,))
            if cur.rowcount:
                _devolver_pacote(cur, servico_id, "Desmarcado pelo tutor no portal")
        conn.commit()
    return s


# ─── Painel ──────────────────────────────────────────────────────────────────

def resumo_estoque(setor="petshop"):
    _init()
    est = db._pg_fetchone(
        f"""select count(*) as itens,
                   count(*) filter (where quantity <= 0) as zerados,
                   count(*) filter (where quantity > 0 and min_quantity > 0 and quantity <= min_quantity) as baixos,
                   count(*) filter (where expiry_date < current_date and quantity > 0) as vencidos,
                   count(*) filter (where expiry_date between current_date and current_date + {DIAS_VALIDADE_ALERTA}
                                     and quantity > 0) as vencendo,
                   coalesce(sum(quantity * coalesce(cost_price, 0)) filter (where quantity > 0), 0) as valor_custo,
                   coalesce(sum(quantity * coalesce(sale_price, 0)) filter (where quantity > 0), 0) as valor_venda
              from public.petshop_products where active and setor = %s""",
        (_setor(setor),),
    )
    return {k: (float(v) if isinstance(v, Decimal) else v) for k, v in est.items()}


def painel():
    _init()
    hoje = date.today()
    ini_mes = hoje.replace(day=1)
    est = resumo_estoque("petshop")
    # Vendas da loja + vendas rápidas feitas direto no estoque do pet shop (sem venda da loja).
    vendas = db._pg_fetchone(
        """select (select count(*) from public.petshop_sales where status = 'paga' and sold_at >= %s)
                + (select count(*) from public.petshop_stock_moves m
                     join public.petshop_products p on p.id = m.product_id
                    where m.kind = 'venda' and m.sale_id is null and p.setor = 'petshop'
                      and m.created_at >= %s) as n,
                  (select coalesce(sum(total), 0) from public.petshop_sales where status = 'paga' and sold_at >= %s)
                + (select coalesce(sum(-m.quantity * coalesce(m.unit_price, 0)), 0)
                     from public.petshop_stock_moves m
                     join public.petshop_products p on p.id = m.product_id
                    where m.kind = 'venda' and m.sale_id is null and p.setor = 'petshop'
                      and m.created_at >= %s) as total""",
        (ini_mes.isoformat(),) * 4,
    )
    serv = db._pg_fetchone(
        """select count(*) filter (where status <> 'cancelado') as n,
                  coalesce(sum(price) filter (where status <> 'cancelado'), 0) as total,
                  coalesce(sum(price) filter (where paid_at is not null), 0) as recebido
             from public.petshop_services where service_date >= %s and service_date <= %s""",
        (ini_mes.isoformat(), hoje.isoformat()),
    )
    repor = db._pg_fetchall(
        """select * from public.petshop_products
            where active and setor = 'petshop' and (quantity <= 0 or (min_quantity > 0 and quantity <= min_quantity))
            order by (quantity <= 0) desc, quantity / nullif(min_quantity, 0) nulls first, lower(name) limit 12""")
    validade = db._pg_fetchall(
        f"""select * from public.petshop_products
             where active and setor = 'petshop' and quantity > 0
               and expiry_date <= current_date + {DIAS_VALIDADE_ALERTA}
             order by expiry_date limit 12""")
    por_cat = db._pg_fetchall(
        """select category, count(*) as n, coalesce(sum(quantity * coalesce(cost_price, 0))
                  filter (where quantity > 0), 0) as valor
             from public.petshop_products where active and setor = 'petshop' group by 1 order by 2 desc""")
    return {
        "est": est,
        "vendas": {"n": vendas["n"], "total": float(vendas["total"])},
        "servicos": {"n": serv["n"], "total": float(serv["total"]), "recebido": float(serv["recebido"])},
        "repor": [_map_produto(r) for r in repor],
        "validade": [_map_produto(r) for r in validade],
        "por_categoria": [{"chave": r["category"], **(CATEGORIA.get(r["category"]) or CATEGORIA["outros"]),
                           "n": r["n"], "valor": float(r["valor"])} for r in por_cat],
        "hoje": servicos_do_dia(hoje.isoformat()),
        "movimentos": movimentos_recentes(8),
        "vendas_recentes": listar_vendas_recentes(6),
        "tem_exemplos": tem_exemplos(),
    }


# ─── Loja (vendas com vários itens) ──────────────────────────────────────────

def produtos_para_venda():
    """Catálogo da loja: produtos ativos com saldo, para a tela de caixa
    (material de uso interno fica de fora)."""
    _init()
    rows = db._pg_fetchall(
        "select * from public.petshop_products where active and setor = 'petshop' and quantity > 0 "
        "and category <> 'materiais' "
        "order by lower(name)")
    return [{
        "id": p["id"], "nome": p["nome"], "marca": p["marca"], "codigo": p["codigo"],
        "categoria": p["categoria"], "categoria_rotulo": p["categoria_rotulo"], "icone": p["categoria_icone"],
        "unidade": p["unidade"], "saldo": float(p["qtd"]),
        "preco": float(p["preco"]) if p["preco"] is not None else None,
        "validade": p["validade"], "exemplo": p["exemplo"],
    } for p in (_map_produto(r) for r in rows)]


def registrar_venda(itens, desconto="", forma="", cliente_nome="", cliente_fone="", id_cliente="",
                    obs="", usuario="", exemplo=False, quando=None):
    """Grava a venda, os itens e baixa o estoque, tudo na mesma transação.

    `itens`: lista de (produto_id, quantidade, preco_unitario) como vieram do formulário.
    """
    _init()
    linhas = {}
    for pid, qtd, preco in itens:
        if not db._uuid_or_none(pid):
            continue
        q = _numero(str(qtd), "a quantidade", obrigatorio=True, positivo=True)
        p = _numero(str(preco), "o preço", obrigatorio=True)
        if pid in linhas:                       # mesmo produto duas vezes: soma
            linhas[pid] = (linhas[pid][0] + q, p)
        else:
            linhas[pid] = (q, p)
    if not linhas:
        raise ValueError("Adicione pelo menos um produto à venda.")
    desc = _numero(desconto, "o desconto") or Decimal(0)
    client = db._resolve_client_pg(id_cliente) if id_cliente else None

    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            produtos = {}
            for pid in sorted(linhas):          # ordem fixa evita travas cruzadas
                cur.execute("select id, name, unit, quantity from public.petshop_products "
                            "where id = %s::uuid and active and setor = 'petshop' for update", (pid,))
                row = cur.fetchone()
                if not row:
                    raise ValueError("Um dos produtos não está mais no estoque.")
                produtos[pid] = row
            subtotal = Decimal(0)
            for pid, (q, p) in linhas.items():
                _, nome, unidade, saldo = produtos[pid]
                if q > saldo:
                    raise ValueError(f"{nome}: só há {fmt_qtd(saldo)} {unidade} em estoque.")
                subtotal += (q * p).quantize(Decimal("0.01"))
            if desc > subtotal:
                raise ValueError("O desconto é maior que o valor da venda.")
            total = subtotal - desc
            cur.execute(
                """insert into public.petshop_sales
                     (sold_at, client_id, customer_name, customer_phone, subtotal, discount, total,
                      payment_method, notes, created_by, is_sample)
                   values (coalesce(%s, now()), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) returning id, number""",
                (quando, client["id"] if client else None,
                 (client or {}).get("name") or (cliente_nome or "").strip()[:160] or None,
                 (cliente_fone or "").strip()[:30] or None,
                 subtotal, desc, total, (forma or "").strip()[:40] or None,
                 (obs or "").strip()[:500] or None, usuario or None, bool(exemplo)),
            )
            venda_id, numero = cur.fetchone()
            for pid, (q, p) in linhas.items():
                _, nome, unidade, saldo = produtos[pid]
                novo = saldo - q
                cur.execute(
                    """insert into public.petshop_sale_items
                         (sale_id, product_id, product_name, unit, quantity, unit_price, total)
                       values (%s, %s::uuid, %s, %s, %s, %s, %s)""",
                    (venda_id, pid, nome, unidade, q, p, (q * p).quantize(Decimal("0.01"))),
                )
                cur.execute(
                    """insert into public.petshop_stock_moves
                         (product_id, kind, quantity, balance, unit_price, notes, created_by, sale_id, created_at)
                       values (%s::uuid, 'venda', %s, %s, %s, %s, %s, %s, coalesce(%s, now()))""",
                    (pid, -q, novo, p, f"Loja · venda nº {numero}", usuario or None, venda_id, quando),
                )
                cur.execute("update public.petshop_products set quantity = %s, updated_at = now() "
                            "where id = %s::uuid", (novo, pid))
        conn.commit()
    return str(venda_id)


def cancelar_venda(venda_id, usuario=""):
    """Cancela a venda e devolve os itens ao estoque (fica no histórico como entrada)."""
    _init()
    if not db._uuid_or_none(venda_id):
        raise ValueError("Venda não encontrada.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("select number, status from public.petshop_sales where id = %s::uuid for update", (venda_id,))
            row = cur.fetchone()
            if not row:
                raise ValueError("Venda não encontrada.")
            numero, status = row
            if status == "cancelada":
                raise ValueError("Esta venda já foi cancelada.")
            cur.execute("select product_id, quantity, unit_price from public.petshop_sale_items "
                        "where sale_id = %s::uuid and product_id is not null order by product_id", (venda_id,))
            for pid, q, p in cur.fetchall():
                cur.execute("update public.petshop_products set quantity = quantity + %s, updated_at = now() "
                            "where id = %s returning quantity", (q, pid))
                novo = cur.fetchone()[0]
                cur.execute(
                    """insert into public.petshop_stock_moves
                         (product_id, kind, quantity, balance, unit_price, notes, created_by, sale_id)
                       values (%s, 'entrada', %s, %s, %s, %s, %s, %s::uuid)""",
                    (pid, q, novo, p, f"Devolução · venda nº {numero} cancelada", usuario or None, venda_id),
                )
            cur.execute("update public.petshop_sales set status = 'cancelada', cancelled_at = now() "
                        "where id = %s::uuid", (venda_id,))
        conn.commit()


def _map_venda(r):
    quando = _brt(r["sold_at"])
    return {
        "id": str(r["id"]), "numero": r["number"],
        "data": quando.strftime("%d/%m/%Y"), "hora": quando.strftime("%H:%M"),
        "cliente": r.get("customer_name") or "", "fone": r.get("customer_phone") or "",
        "id_cliente": str(r["client_id"]) if r.get("client_id") else "",
        "subtotal_txt": fmt_brl(r["subtotal"]), "desconto": float(r["discount"] or 0),
        "desconto_txt": fmt_brl(r["discount"]), "total": float(r["total"]), "total_txt": fmt_brl(r["total"]),
        "forma": r.get("payment_method") or "", "status": r["status"],
        "cancelada": r["status"] == "cancelada", "obs": r.get("notes") or "",
        "por": r.get("created_by") or "", "exemplo": bool(r.get("is_sample")),
        "itens_txt": r.get("itens_txt") or "", "n_itens": r.get("n_itens") or 0,
    }


_SQL_VENDAS = """
    select s.*, i.itens_txt, i.n_itens
      from public.petshop_sales s
 left join lateral (
        select string_agg(product_name || case when quantity <> 1 then ' ×' || trim(trailing '.' from
                          trim(trailing '0' from quantity::text)) else '' end, ', ' order by product_name) as itens_txt,
               count(*) as n_itens
          from public.petshop_sale_items where sale_id = s.id
      ) i on true
"""


def listar_vendas_recentes(limite=6):
    _init()
    return [_map_venda(r) for r in db._pg_fetchall(_SQL_VENDAS + " order by s.sold_at desc limit %s", (limite,))]


def vendas_periodo(inicio, fim):
    """Vendas da loja no período + resumo (total, ticket médio, formas, mais vendidos, por dia)."""
    _init()
    vendas = [_map_venda(r) for r in db._pg_fetchall(
        _SQL_VENDAS + " where s.sold_at::date between %s and %s order by s.sold_at desc", (inicio, fim))]
    pagas = [v for v in vendas if not v["cancelada"]]
    total = sum(v["total"] for v in pagas)
    formas = {}
    for v in pagas:
        formas[v["forma"] or "Não informado"] = formas.get(v["forma"] or "Não informado", 0) + v["total"]
    mais = db._pg_fetchall(
        """select i.product_name as nome, i.unit as unidade, sum(i.quantity) as qtd, sum(i.total) as total
             from public.petshop_sale_items i join public.petshop_sales s on s.id = i.sale_id
            where s.status = 'paga' and s.sold_at::date between %s and %s
            group by 1, 2 order by 4 desc limit 8""",
        (inicio, fim),
    )
    ini, fi = date.fromisoformat(inicio), date.fromisoformat(fim)
    por_dia = {}
    for v in pagas:
        por_dia[v["data"]] = por_dia.get(v["data"], 0) + v["total"]
    dias = [ini + timedelta(days=i) for i in range((fi - ini).days + 1)]
    grafico = [{"label": d.strftime("%d"), "titulo": d.strftime("%d/%m"),
                "valor": por_dia.get(d.strftime("%d/%m/%Y"), 0), "hoje": d == date.today()} for d in dias]
    return {
        "vendas": vendas,
        "resumo": {"n": len(pagas), "total": total, "ticket": total / len(pagas) if pagas else 0,
                   "canceladas": len(vendas) - len(pagas),
                   "descontos": sum(v["desconto"] for v in pagas)},
        "formas": sorted(({"forma": k, "total": t, "pct": round(t / total * 100) if total else 0}
                          for k, t in formas.items()), key=lambda x: -x["total"]),
        "mais_vendidos": [{"nome": r["nome"], "unidade": r["unidade"] or "", "qtd_txt": fmt_qtd(r["qtd"]),
                           "total": float(r["total"])} for r in mais],
        "grafico": grafico, "grafico_max": max([g["valor"] for g in grafico] + [1]),
    }


def get_venda(venda_id):
    _init()
    if not db._uuid_or_none(venda_id):
        return None
    r = db._pg_fetchone(_SQL_VENDAS + " where s.id = %s::uuid", (venda_id,))
    if not r:
        return None
    venda = _map_venda(r)
    venda["itens"] = [{
        "nome": i["product_name"], "unidade": i.get("unit") or "", "qtd_txt": fmt_qtd(i["quantity"]),
        "preco_txt": fmt_brl(i["unit_price"]), "total_txt": fmt_brl(i["total"]),
        "id_produto": str(i["product_id"]) if i.get("product_id") else "",
    } for i in db._pg_fetchall(
        "select * from public.petshop_sale_items where sale_id = %s::uuid order by product_name", (venda_id,))]
    return venda


# ─── Dados de exemplo ────────────────────────────────────────────────────────

def tem_exemplos():
    _init()
    r = db._pg_fetchone(
        """select exists(select 1 from public.petshop_products where is_sample)
               or exists(select 1 from public.petshop_services where is_sample)
               or exists(select 1 from public.petshop_sales where is_sample) as tem""")
    return bool(r and r["tem"])


_EXEMPLO_PRODUTOS = [
    # nome, categoria, marca, unidade, qtd, mínimo, custo, venda, validade (dias a partir de hoje), lote
    ("Dipirona gotas 20ml", "medicamentos", "Genérico", "frasco", "6", "3", "6,00", "15,00", 210, "DP2291"),
    ("Meloxicam 2mg", "medicamentos", "Ourofino", "comprimido", "40", "20", "0,80", "2,50", 300, "MX0412"),
    ("Amoxicilina + clavulanato 250mg", "medicamentos", "Agener", "comprimido", "8", "14", "2,10", "5,00", 160, "AC7781"),
    ("Prednisolona 20mg", "medicamentos", "Genérico", "comprimido", "30", "10", "0,60", "1,80", 12, "PR5510"),
    ("Pomada otológica", "medicamentos", "Ourofino", "un", "2", "1", "19,00", "42,00", -5, "OT1180"),
    ("Vacina V10", "vacinas", "Zoetis", "dose", "12", "5", "38,00", "90,00", 45, "V10-889"),
    ("Vacina antirrábica", "vacinas", "Boehringer", "dose", "3", "5", "15,00", "60,00", 20, "AR-302"),
    ("Vacina V4 felina", "vacinas", "Zoetis", "dose", "6", "2", "45,00", "110,00", 120, "V4F-117"),
    ("Antipulgas 10-25kg (comprimido)", "antiparasitarios", "Boehringer", "comprimido", "0", "4", "55,00", "95,00", 400, ""),
    ("Vermífugo 10kg", "antiparasitarios", "Bayer", "comprimido", "10", "4", "9,00", "22,00", 500, "VM9921"),
    ("Coleira antipulgas pequena", "antiparasitarios", "Bayer", "un", "4", "2", "180,00", "279,00", 700, ""),
    ("Shampoo neutro (galão)", "higiene", "Pet Clean", "L", "3,5", "1", "18,00", "", 365, ""),
    ("Shampoo hipoalergênico 500ml", "higiene", "Vetnil", "frasco", "2", "4", "18,00", "39,90", 300, ""),
    ("Condicionador hidratante 500ml", "higiene", "Vetnil", "frasco", "5", "2", "22,00", "45,00", 280, ""),
    ("Perfume pet 120ml", "higiene", "Pet Society", "frasco", "7", "2", "12,00", "29,90", 500, ""),
    ("Ração Premium Adulto 15kg", "racoes", "Premier", "saco", "4", "2", "160,00", "229,90", 200, ""),
    ("Petisco bifinho 65g", "racoes", "Keldog", "pacote", "25", "10", "4,50", "9,90", 150, ""),
    ("Coleira de nylon M", "acessorios", "Pet Shop", "un", "6", "2", "14,00", "34,90", None, ""),
    ("Guia retrátil 5m", "acessorios", "Flexi", "un", "3", "1", "35,00", "69,90", None, ""),
    ("Brinquedo mordedor", "acessorios", "Chalesco", "un", "9", "3", "8,00", "19,90", None, ""),
    ("Luva de procedimento (caixa)", "materiais", "Descarpack", "caixa", "2", "2", "28,00", "", 600, ""),
    ("Seringa 3ml", "materiais", "BD", "un", "120", "50", "0,45", "", 900, ""),
]

_EXEMPLO_SERVICOS = [
    # dia (relativo a hoje), hora, pet, tutor, serviços, valor, status, pago (forma)
    (-1, "09:00", "Pipoca", "Carla Mendes", ["Banho", "Tosa completa"], "95", "entregue", "Pix"),
    (-1, "11:00", "Fred", "Rafael Costa", ["Banho", "Corte de unhas"], "60", "entregue", "Dinheiro"),
    (0, "08:30", "Thor", "Maria Silva", ["Banho", "Corte de unhas", "Limpeza de ouvidos"], "70", "pronto", ""),
    (0, "10:00", "Mel", "João Souza", ["Banho", "Tosa higiênica"], "85", "andamento", ""),
    (0, "13:30", "Bidu", "Ana Lima", ["Banho", "Hidratação"], "75", "agendado", ""),
    (0, "15:00", "Luna", "Paula Ribeiro", ["Banho"], "50", "agendado", "Pix"),
    (1, "09:30", "Nina", "Beatriz Alves", ["Banho", "Tosa completa", "Hidratação"], "120", "agendado", ""),
    (2, "14:00", "Bolt", "Lucas Martins", ["Banho", "Escovação de dentes"], "70", "agendado", ""),
]

_EXEMPLO_VENDAS = [
    # dias atrás, hora, cliente, forma, desconto, itens [(nome do produto, qtd)]
    (1, "10:15", "Carla Mendes", "Pix", "", [("Petisco bifinho 65g", 3), ("Brinquedo mordedor", 1)]),
    (1, "16:40", "", "Dinheiro", "", [("Vermífugo 10kg", 2)]),
    (0, "09:05", "Maria Silva", "Cartão de crédito", "10,00", [("Ração Premium Adulto 15kg", 1), ("Perfume pet 120ml", 1)]),
    (0, "11:20", "Rafael Costa", "Pix", "", [("Coleira de nylon M", 1), ("Shampoo hipoalergênico 500ml", 1)]),
    (0, "14:45", "", "Cartão de débito", "", [("Dipirona gotas 20ml", 1), ("Meloxicam 2mg", 10)]),
]


def criar_exemplos(usuario="Exemplo"):
    """Carrega um pet shop de exemplo (marcado como exemplo, para apagar depois)."""
    _init()
    if tem_exemplos():
        return False
    from datetime import datetime
    hoje = date.today()
    ids = {}
    for nome, cat, marca, un, qtd, minimo, custo, preco, dias_val, lote in _EXEMPLO_PRODUTOS:
        val = (hoje + timedelta(days=dias_val)).isoformat() if dias_val is not None else ""
        ids[nome] = criar_produto({"nome": nome, "categoria": cat, "marca": marca, "unidade": un,
                                   "quantidade": qtd, "minimo": minimo, "custo": custo, "preco": preco,
                                   "validade": val, "lote": lote}, usuario, exemplo=True)
    movimentar(ids["Shampoo neutro (galão)"], "uso", "0,5", None, "Banhos do dia", usuario)
    movimentar(ids["Vacina V10"], "uso", "1", None, "Vacinação do Bob", usuario)
    movimentar(ids["Luva de procedimento (caixa)"], "uso", "1", None, "", usuario)
    for dias, hora, cliente, forma, desconto, itens in _EXEMPLO_VENDAS:
        quando = datetime.combine(hoje - timedelta(days=dias), datetime.strptime(hora, "%H:%M").time())
        preco_de = {n: p for n, _, _, _, _, _, _, p, _, _ in _EXEMPLO_PRODUTOS}
        registrar_venda([(ids[n], str(q), preco_de[n]) for n, q in itens], desconto, forma, cliente,
                        "", "", "", usuario, exemplo=True, quando=quando.isoformat())
    for dias, hora, pet, tutor, servicos, preco, status, pago in _EXEMPLO_SERVICOS:
        dados = {"pet": pet, "tutor": tutor, "telefone": "(83) 90000-0000" if status == "pronto" else "",
                 "data": (hoje + timedelta(days=dias)).isoformat(), "hora": hora, "servicos": servicos,
                 "preco": preco, "ja_pago": "1" if pago else "", "forma": pago}
        sid = criar_servico(dados, usuario=usuario, exemplo=True)
        if status != "agendado":
            mudar_status_servico(sid, status)
    return True


def apagar_exemplos():
    """Remove tudo o que foi carregado como exemplo (vendas, banhos, produtos e o histórico deles)."""
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.petshop_sales where is_sample")
            cur.execute("delete from public.petshop_services where is_sample")
            cur.execute("delete from public.petshop_products where is_sample")
            # Sem nenhuma venda de verdade, a numeração volta para o nº 1.
            cur.execute("select count(*) from public.petshop_sales")
            if cur.fetchone()[0] == 0:
                cur.execute("select setval(pg_get_serial_sequence('public.petshop_sales', 'number'), 1, false)")
        conn.commit()
