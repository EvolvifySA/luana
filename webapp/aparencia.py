"""
webapp/aparencia.py — Cores e logos configuráveis pela clínica.

  * Sistema: cor principal, cor do menu lateral, logo do topo do menu.
  * Portal do Tutor (e pré-cadastro): cor principal, cor do topo ou foto
    do topo, cor de fundo da página, logo.

As imagens ficam no próprio banco (tabela app_assets) e são servidas pela
rota /marca/<chave>; assim não dependem de storage externo.
"""

import re
import threading
import time

import config
from . import db

PADRAO = {
    # Sistema: identidade Atrator (Sinal #BEF264, Vácuo #0B0C0E, Luz #F2F3EE).
    "sistema_primaria":     "#bef264",
    "sistema_menu":         "#0b0c0e",
    "sistema_fundo":        "#f2f3ee",
    "sistema_fundo_escuro": "#0b0c0e",
    # Portal do tutor e pré-cadastro: padrão Atrator (títulos em Vácuo, detalhes em verde
    # escuro, fundo Luz e botão Sinal). Cada clínica troca em Ajustes → Aparência.
    "portal_primaria":  "#0b0c0e",
    "portal_topo":      "#4d7c0f",
    "portal_fundo":     "#f2f3ee",
}
CORES = list(PADRAO)

# Nomes: o do sistema (menu, login, aba do navegador) e o da clínica (portal
# do tutor, mensagem do convite e e-mail do código).
NOMES_PADRAO = {
    "nome_sistema": config.APP_MARCA,
    "nome_clinica": config.CLINICA.get("nome") or config.APP_MARCA,
}
NOME_MAX = 80

IMAGENS = {
    # chave: (rótulo, tamanho máximo em bytes)
    "logo_sistema": ("Logo do sistema", 2 * 1024 * 1024),
    "logo_portal":  ("Logo do portal", 2 * 1024 * 1024),
    "foto_portal":  ("Foto do topo do portal", 5 * 1024 * 1024),
}

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_PRONTO = False
_CACHE = {"em": 0.0, "tema": None}
_CACHE_LOCK = threading.Lock()
_CACHE_SEG = 30   # vários workers: cada um relê o tema no máximo a cada 30s


def _init():
    global _PRONTO
    if _PRONTO:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.app_settings (
                    key text primary key,
                    value jsonb not null default '{}'::jsonb,
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.app_assets (
                    key text primary key,
                    mime_type text not null,
                    data bytea not null,
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("alter table public.app_settings enable row level security")
            cur.execute("alter table public.app_assets enable row level security")
        conn.commit()
    _PRONTO = True


# ─── Cores ───────────────────────────────────────────────────────────────────

def _rgb(hexcor):
    h = hexcor.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _hex(rgb):
    return "#" + "".join(f"{max(0, min(255, round(c))):02x}" for c in rgb)


def _misturar(hexcor, alvo, t):
    """Mistura a cor com `alvo` (0..1). Escurecer: alvo preto; clarear: branco."""
    a, b = _rgb(hexcor), _rgb(alvo)
    return _hex(tuple(x + (y - x) * t for x, y in zip(a, b)))


def _rgb_txt(hexcor):
    return ", ".join(str(c) for c in _rgb(hexcor))


def _luminancia(hexcor):
    def canal(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (canal(c) for c in _rgb(hexcor))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _texto_sobre(hexcor):
    """Preto ou branco, o que tiver mais contraste sobre a cor."""
    return "#0b0c0e" if _luminancia(hexcor) > 0.35 else "#ffffff"


def _destaque_texto(hexcor, fundo):
    """Versão da cor que dá para ler como texto/link sobre o fundo: o verde-limão
    sobre fundo claro vira o 'Sinal escuro' do kit (#3F6212); sobre o escuro, o contrário."""
    claro = _luminancia(fundo) > 0.5
    cor = hexcor
    for _ in range(12):
        lc, lf = _luminancia(cor), _luminancia(fundo)
        contraste = (max(lc, lf) + 0.05) / (min(lc, lf) + 0.05)
        if contraste >= 4.5:
            break
        cor = _misturar(cor, "#000000" if claro else "#ffffff", .18)
    return cor


def _cor_valida(valor, padrao):
    valor = (valor or "").strip()
    return valor.lower() if _HEX_RE.match(valor) else padrao


# ─── Leitura (com cache curto) ───────────────────────────────────────────────

def _carregar():
    _init()
    row = db._pg_fetchone("select value from public.app_settings where key = 'aparencia'")
    val = (row or {}).get("value") or {}
    cores = {k: _cor_valida(val.get(k), PADRAO[k]) for k in CORES}
    nomes = {k: (val.get(k) or "").strip()[:NOME_MAX] or NOMES_PADRAO[k] for k in NOMES_PADRAO}
    versoes = {
        r["key"]: int(r["v"])
        for r in db._pg_fetchall(
            "select key, extract(epoch from updated_at)::bigint as v from public.app_assets")
    }
    return {"cores": cores, "nomes": nomes, "imagens": versoes}


def get_tema(forcar=False):
    """Tema pronto para os templates. Nunca derruba a página: em erro, usa o padrão."""
    agora = time.monotonic()
    with _CACHE_LOCK:
        if not forcar and _CACHE["tema"] and agora - _CACHE["em"] < _CACHE_SEG:
            return _CACHE["tema"]
    try:
        bruto = _carregar() if db._pg_enabled() else None
    except Exception:
        db.log.exception("aparência: falha ao carregar — usando o padrão")
        bruto = None
    bruto = bruto or {"cores": dict(PADRAO), "nomes": dict(NOMES_PADRAO), "imagens": {}}
    tema = _montar(bruto)
    with _CACHE_LOCK:
        _CACHE.update(em=agora, tema=tema)
    return tema


def _montar(bruto):
    c = bruto["cores"]
    sp, sm = c["sistema_primaria"], c["sistema_menu"]
    sf, sfe = c["sistema_fundo"], c["sistema_fundo_escuro"]
    pp, pt, pf = c["portal_primaria"], c["portal_topo"], c["portal_fundo"]
    return {
        "cores": c,
        "nomes": bruto["nomes"],
        "imagens": bruto["imagens"],          # {chave: versão} das imagens enviadas
        "personalizado": c != PADRAO or bool(bruto["imagens"]),
        "sistema": {
            "primaria": sp,
            "primaria_d": _misturar(sp, "#000000", .12),
            "primaria_rgb": _rgb_txt(sp),
            "primaria_fg": _texto_sobre(sp),
            "texto_claro": "#3f6212" if sp == PADRAO["sistema_primaria"] else _destaque_texto(sp, sf),  # links no modo claro
            "texto_escuro": _destaque_texto(sp, sfe),   # links/ênfase no modo escuro
            "menu_1": sm,
            "menu_2": _misturar(sm, "#ffffff", .06),
            "menu_fg": _texto_sobre(sm),
            "fundo": sf,
            "fundo_escuro": sfe,
            "card_escuro": _misturar(sfe, "#ffffff", .05),
            "linha_escuro": _misturar(sfe, "#ffffff", .13),
        },
        "portal": {
            "primaria": pp,
            "primaria_d": _misturar(pp, "#000000", .15),
            "primaria_rgb": _rgb_txt(pp),
            "topo": pt,
            "topo_2": _misturar(pt, pp, .55),
            "fundo": pf,
        },
    }


# ─── Gravação ────────────────────────────────────────────────────────────────

def nome_clinica():
    return get_tema()["nomes"]["nome_clinica"]


def salvar_cores(form):
    """Grava cores e nomes (o nome vazio volta ao padrão)."""
    _init()
    cores = {k: _cor_valida(form.get(k), PADRAO[k]) for k in CORES}
    for k in NOMES_PADRAO:
        nome = (form.get(k) or "").strip()[:NOME_MAX]
        if nome and nome != NOMES_PADRAO[k]:
            cores[k] = nome
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.app_settings (key, value, updated_at)
                   values ('aparencia', %s, now())
                   on conflict (key) do update set value = excluded.value, updated_at = now()""",
                (db.Json(cores),),
            )
        conn.commit()
    get_tema(forcar=True)


def _tipo_imagem(dados):
    """Confere pelo conteúdo (não pela extensão). SVG fica de fora de propósito:
    ele pode carregar script."""
    if dados.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if dados.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if dados[:4] == b"RIFF" and dados[8:12] == b"WEBP":
        return "image/webp"
    return None


def salvar_imagem(chave, arquivo):
    """Grava a imagem enviada. Levanta ValueError com mensagem amigável."""
    if chave not in IMAGENS:
        raise ValueError("Imagem desconhecida.")
    rotulo, limite = IMAGENS[chave]
    dados = arquivo.read(limite + 1)
    if not dados:
        return
    if len(dados) > limite:
        raise ValueError(f"{rotulo}: a imagem passa de {limite // (1024 * 1024)} MB.")
    mime = _tipo_imagem(dados)
    if not mime:
        raise ValueError(f"{rotulo}: envie uma imagem PNG, JPG ou WEBP.")
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.app_assets (key, mime_type, data, updated_at)
                   values (%s, %s, %s, now())
                   on conflict (key) do update
                      set mime_type = excluded.mime_type, data = excluded.data, updated_at = now()""",
                (chave, mime, db.psycopg2.Binary(dados)),
            )
        conn.commit()
    get_tema(forcar=True)


def remover_imagem(chave):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.app_assets where key = %s", (chave,))
        conn.commit()
    get_tema(forcar=True)


def restaurar_padrao():
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.app_settings where key = 'aparencia'")
            cur.execute("delete from public.app_assets")
        conn.commit()
    get_tema(forcar=True)


def get_imagem(chave):
    if chave not in IMAGENS:
        return None
    _init()
    row = db._pg_fetchone("select mime_type, data from public.app_assets where key = %s", (chave,))
    if not row:
        return None
    return row["mime_type"], bytes(row["data"])
