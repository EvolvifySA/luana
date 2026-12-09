"""
webapp/laudos.py — Laudo de exame escrito no próprio sistema.

O exame continua em public.exams (data, tipo, solicitante, observação, PDF anexo).
O laudo fica em public.exam_reports (1 por exame), com os valores em jsonb:
  * valores  {chave_do_parametro: "texto digitado"}  (hemograma, bioquímico, urinálise...)
  * textos   {chave_da_secao: "texto"}               (ultrassom, raio-X, laudo livre)
Status: 'rascunho' (só a equipe vê) ou 'liberado' (vai para o portal do tutor,
se a seção Exames estiver liberada lá).

Imagens e PDFs do laudo: public.exam_report_files (bytea, como os anexos da cirurgia).
Modelos próprios da clínica: public.exam_report_templates.

──────────────────────────────────────────────────────────────────────────────
COMO EDITAR OS MODELOS
  Tudo está no dicionário MODELOS, logo abaixo. Cada parâmetro numérico é
      P("chave", "Rótulo", "unidade", (mín cão, máx cão), (mín gato, máx gato))
  e cada parâmetro de texto é
      T("chave", "Rótulo", "valor normal", "outro valor normal", ...)
  Seções de texto livre (ultrassom, raio-X) são
      S("chave", "Rótulo", "texto padrão (normal)")
  Valores de referência são APROXIMADOS (literatura veterinária); ajuste para os
  do laboratório/equipamento da clínica. Não mude a "chave" de um parâmetro que
  já tem laudo salvo (o valor antigo fica guardado por ela).
──────────────────────────────────────────────────────────────────────────────
"""

import logging
import re
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation

from . import db

log = logging.getLogger(__name__)

BRT = timezone(timedelta(hours=-3))


# ─── Construtores dos modelos ────────────────────────────────────────────────

def P(chave, rotulo, unidade, cao=None, gato=None, milhar=False, casas=None):
    """Parâmetro numérico com faixa de referência por espécie.
    milhar=True: o ponto é separador de milhar (12.500 leucócitos/µL)."""
    return {"tipo": "num", "chave": chave, "rotulo": rotulo, "unidade": unidade,
            "ref": {"cao": cao, "gato": gato}, "milhar": milhar, "casas": casas}


def T(chave, rotulo, *normais, sugestoes=None):
    """Parâmetro de texto. `normais` = respostas esperadas (fora delas = alterado).
    Sem `normais`, o campo é só descritivo (nunca marca alterado)."""
    return {"tipo": "txt", "chave": chave, "rotulo": rotulo, "normais": list(normais),
            "sugestoes": list(sugestoes or normais)}


def S(chave, rotulo, padrao=""):
    """Seção de texto (laudo descritivo)."""
    return {"chave": chave, "rotulo": rotulo, "padrao": padrao}


_NEG = ("Negativo", "Ausente", "Ausentes", "Não observado", "Não observados", "Não observadas")

MODELOS = {
    "hemograma": {
        "nome": "Hemograma completo",
        "icone": "bi-droplet-half",
        "material": "Sangue total com EDTA",
        "metodo": "Contagem automatizada (impedância) e revisão de esfregaço em microscopia óptica",
        "grupos": [
            ("Eritrograma", [
                P("hemacias", "Hemácias", "milhões/µL", (5.5, 8.5), (5.0, 10.0)),
                P("hemoglobina", "Hemoglobina", "g/dL", (12.0, 18.0), (8.0, 15.0)),
                P("hematocrito", "Hematócrito", "%", (37, 55), (24, 45)),
                P("vcm", "VCM", "fL", (60, 77), (39, 55)),
                P("chcm", "CHCM", "g/dL", (32, 36), (30, 36)),
                T("morf_eritro", "Morfologia eritrocitária", "Sem alterações", "Normal",
                  sugestoes=["Sem alterações", "Anisocitose discreta", "Policromasia discreta",
                             "Hipocromia", "Corpúsculos de Howell-Jolly", "Esferócitos"]),
            ]),
            ("Leucograma", [
                P("leucocitos", "Leucócitos totais", "/µL", (6000, 17000), (5500, 19500), milhar=True),
                P("bastonetes", "Neutrófilos bastonetes", "/µL", (0, 300), (0, 300), milhar=True),
                P("segmentados", "Neutrófilos segmentados", "/µL", (3000, 11500), (2500, 12500), milhar=True),
                P("linfocitos", "Linfócitos", "/µL", (1000, 4800), (1500, 7000), milhar=True),
                P("monocitos", "Monócitos", "/µL", (150, 1350), (0, 850), milhar=True),
                P("eosinofilos", "Eosinófilos", "/µL", (100, 1250), (0, 1500), milhar=True),
                P("basofilos", "Basófilos", "/µL", (0, 100), (0, 100), milhar=True),
            ]),
            ("Plaquetas e proteína", [
                P("plaquetas", "Plaquetas", "mil/µL", (200, 500), (300, 800)),
                P("ppt", "Proteína plasmática total", "g/dL", (6.0, 8.0), (6.0, 8.0)),
                T("hemoparasitas", "Pesquisa de hemoparasitas", "Negativo", "Não observados",
                  sugestoes=["Não observados", "Mórula de Ehrlichia sp.", "Babesia sp.", "Mycoplasma sp."]),
            ]),
        ],
        "conclusao": "",
    },
    "bioquimico": {
        "nome": "Bioquímico sérico",
        "icone": "bi-eyedropper",
        "material": "Soro",
        "metodo": "Espectrofotometria (analisador bioquímico)",
        "grupos": [
            ("Função hepática", [
                P("alt", "ALT (TGP)", "U/L", (21, 102), (6, 83)),
                P("ast", "AST (TGO)", "U/L", (23, 66), (26, 43)),
                P("fa", "Fosfatase alcalina (FA)", "U/L", (20, 156), (25, 93)),
                P("ggt", "GGT", "U/L", (1.2, 6.4), (1.3, 5.1)),
            ]),
            ("Função renal", [
                P("ureia", "Ureia", "mg/dL", (21, 60), (42, 64)),
                P("creatinina", "Creatinina", "mg/dL", (0.5, 1.5), (0.8, 1.8)),
            ]),
            ("Metabolismo e proteínas", [
                P("glicose", "Glicose", "mg/dL", (65, 118), (73, 134)),
                P("albumina", "Albumina", "g/dL", (2.6, 3.3), (2.1, 3.3)),
                P("proteinas", "Proteínas totais", "g/dL", (5.4, 7.1), (5.4, 7.8)),
                P("colesterol", "Colesterol total", "mg/dL", (135, 270), (95, 130)),
                P("triglicerideos", "Triglicerídeos", "mg/dL", (20, 112), (10, 114)),
            ]),
        ],
        "conclusao": "",
    },
    "urinalise": {
        "nome": "Urinálise (EAS)",
        "icone": "bi-cup-straw",
        "material": "Urina",
        "metodo": "Exame físico, tira reagente e sedimentoscopia",
        "grupos": [
            ("Exame físico", [
                T("coleta_urina", "Forma de coleta", sugestoes=["Cistocentese", "Micção espontânea", "Sondagem"]),
                T("cor", "Cor", "Amarelo citrino", "Amarelo claro", "Amarelo",
                  sugestoes=["Amarelo citrino", "Amarelo claro", "Amarelo escuro", "Âmbar", "Avermelhada"]),
                T("aspecto", "Aspecto", "Límpido", sugestoes=["Límpido", "Ligeiramente turvo", "Turvo"]),
                P("densidade", "Densidade", "", (1.015, 1.045), (1.035, 1.060), casas=3),
            ]),
            ("Exame químico", [
                P("ph", "pH", "", (5.5, 7.5), (5.5, 7.5)),
                T("proteina_u", "Proteínas", "Negativo", "Traços", sugestoes=["Negativo", "Traços", "+", "++", "+++"]),
                T("glicose_u", "Glicose", "Negativo", sugestoes=["Negativo", "+", "++", "+++"]),
                T("cetonas", "Corpos cetônicos", "Negativo", sugestoes=["Negativo", "+", "++"]),
                T("bilirrubina_u", "Bilirrubina", "Negativo", "Traços", sugestoes=["Negativo", "Traços", "+", "++"]),
                T("sangue_oculto", "Sangue oculto", "Negativo", sugestoes=["Negativo", "Traços", "+", "++", "+++"]),
            ]),
            ("Sedimentoscopia", [
                P("hemacias_u", "Hemácias", "/campo", (0, 5), (0, 5)),
                P("leucocitos_u", "Leucócitos", "/campo", (0, 5), (0, 5)),
                T("celulas_epiteliais", "Células epiteliais", "Raras", "Ausentes", "Algumas",
                  sugestoes=["Raras", "Algumas", "Numerosas"]),
                T("cilindros", "Cilindros", "Ausentes", sugestoes=["Ausentes", "Hialinos raros", "Granulosos"]),
                T("cristais", "Cristais", "Ausentes",
                  sugestoes=["Ausentes", "Estruvita", "Oxalato de cálcio", "Bilirrubina", "Urato amorfo"]),
                T("bacterias", "Bactérias", "Ausentes", "Raras", sugestoes=["Ausentes", "Raras", "Moderadas", "Numerosas"]),
            ]),
        ],
        "conclusao": "",
    },
    "parasitologico": {
        # Formato do laudo da Luana (LF – Diagnóstico Veterinário).
        "nome": "Parasitológico de Fezes",
        "icone": "bi-bug",
        "material": "Fezes frescas",
        "metodo": "Direto, Willis e Sedimentação natural",
        "secoes": [
            S("coloracao", "Coloração", "Marrom"),
            S("odor", "Odor", "Sui generis"),
            S("aspecto", "Aspecto", "Consistente"),
            S("macroscopia", "Descrição macroscópica de elementos anormais", "-"),
            S("microscopia", "Resultado microscópico", "Negativo para pesquisa de endoparasitas."),
            S("observacao_lab", "Observação", ""),
            S("diagnostico", "Diagnóstico descritivo", "Os achados são sugestivos de:\n1 – "),
            S("comentarios", "Comentários", "O resultado negativo não significa ausência de endoparasitas, devido ao ciclo "
              "parasitário.\nSe necessário, realizar nova coleta para análise."),
        ],
        "curtos": ["coloracao", "odor", "aspecto"],
        "conclusao": "",
    },
    "ultrassom": {
        "nome": "Ultrassonografia abdominal",
        "icone": "bi-soundwave",
        "material": "Abdômen (exame de imagem)",
        "metodo": "Ultrassonografia em modo B, transdutor microconvexo e linear",
        "secoes": [
            S("figado", "Fígado", "Dimensões preservadas, contornos regulares, bordos finos, ecotextura homogênea e "
              "ecogenicidade preservada. Vasos hepáticos e portais de calibre e trajeto habituais."),
            S("vesicula", "Vesícula biliar", "Repleta por conteúdo anecogênico, paredes finas e regulares. "
              "Ductos biliares não dilatados."),
            S("baco", "Baço", "Dimensões preservadas, contornos regulares, ecotextura homogênea e ecogenicidade preservada."),
            S("estomago", "Estômago", "Paredes de espessura preservada, estratificação parietal mantida, "
              "conteúdo gasoso/mucoso em pequena quantidade."),
            S("intestinos", "Alças intestinais", "Paredes de espessura preservada, estratificação parietal mantida, "
              "peristaltismo presente."),
            S("pancreas", "Pâncreas", "Dimensões e ecogenicidade preservadas, sem alterações em gordura peripancreática."),
            S("rim_esq", "Rim esquerdo", "Dimensões preservadas, contornos regulares, relação e definição "
              "corticomedular mantidas. Pelve não dilatada."),
            S("rim_dir", "Rim direito", "Dimensões preservadas, contornos regulares, relação e definição "
              "corticomedular mantidas. Pelve não dilatada."),
            S("adrenais", "Adrenais", "Forma e dimensões preservadas."),
            S("bexiga", "Vesícula urinária", "Moderada repleção, conteúdo anecogênico, paredes finas e regulares."),
            S("reprodutor", "Órgãos reprodutores", ""),
            S("linfonodos", "Linfonodos e cavidade", "Linfonodos abdominais não evidenciados. Ausência de líquido livre."),
        ],
        "conclusao": "Exame ultrassonográfico abdominal sem alterações dignas de nota.",
    },
    "raiox": {
        "nome": "Raio-X (radiografia)",
        "icone": "bi-radioactive",
        "material": "Exame de imagem",
        "metodo": "Radiografia digital",
        "secoes": [
            S("regiao", "Região e projeções", "Região: \nProjeções: laterolateral direita e ventrodorsal."),
            S("ossos", "Estruturas ósseas", "Radiopacidade, forma e contornos ósseos preservados."),
            S("articulacoes", "Articulações", "Espaços articulares preservados, superfícies articulares regulares."),
            S("tecidos_moles", "Tecidos moles", "Sem alterações radiográficas."),
            S("torax", "Tórax (pulmões, coração, mediastino)", ""),
            S("abdome", "Abdômen", ""),
        ],
        "conclusao": "",
    },
    "livre": {
        "nome": "Laudo livre",
        "icone": "bi-file-earmark-text",
        "material": "",
        "metodo": "",
        "secoes": [S("texto", "Descrição", "")],
        "conclusao": "",
    },
}

ESPECIES = {"cao": "Cão", "gato": "Gato"}
STATUS = {"rascunho": ("Rascunho", "pill-amber", "bi-pencil"),
          "liberado": ("Finalizado", "pill-green", "bi-check2-circle")}

# Palavras no tipo do exame → modelo sugerido ao laudar um exame já cadastrado.
_PISTAS = [("hemograma", "hemograma"), ("bioqu", "bioquimico"), ("urin", "urinalise"), ("eas", "urinalise"),
           ("parasito", "parasitologico"), ("fezes", "parasitologico"), ("copro", "parasitologico"),
           ("ultra", "ultrassom"), ("usg", "ultrassom"), ("ecograf", "ultrassom"),
           ("raio", "raiox"), ("radiog", "raiox"), ("rx", "raiox")]

ANEXO_MAX = 10 * 1024 * 1024
ANEXOS_POR_VEZ = 8


def params_do_modelo(modelo):
    m = MODELOS.get(modelo) or {}
    return [p for _, lista in m.get("grupos", []) for p in lista]


def param(modelo, chave):
    return next((p for p in params_do_modelo(modelo) if p["chave"] == chave), None)


def modelo_sugerido(tipo_exame):
    t = (tipo_exame or "").lower()
    for pista, chave in _PISTAS:
        if pista in t:
            return chave
    return "livre"


def especie_chave(especie):
    e = (especie or "").lower()
    return "gato" if e.startswith(("fel", "gat", "cat")) else "cao"


# ─── Tabelas ─────────────────────────────────────────────────────────────────

_PRONTO = False


def _init():
    global _PRONTO
    if _PRONTO:
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                create table if not exists public.exam_reports (
                    id uuid primary key default gen_random_uuid(),
                    number bigserial,
                    exam_id uuid not null unique references public.exams(id) on delete cascade,
                    client_id uuid,
                    animal_id uuid,
                    model text not null default 'livre',
                    species text not null default 'cao',
                    material text,
                    method text,
                    collected_at date,
                    vet_name text,
                    vet_crmv text,
                    "values" jsonb not null default '{}'::jsonb,
                    texts jsonb not null default '{}'::jsonb,
                    conclusion text,
                    notes text,
                    status text not null default 'rascunho' check (status in ('rascunho', 'liberado')),
                    released_at timestamptz,
                    released_by text,
                    created_by text,
                    updated_by text,
                    created_at timestamptz not null default now(),
                    updated_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.exam_report_files (
                    id uuid primary key default gen_random_uuid(),
                    report_id uuid not null references public.exam_reports(id) on delete cascade,
                    file_name text not null,
                    mime_type text not null,
                    data bytea not null,
                    caption text,
                    created_by text,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("""
                create table if not exists public.exam_report_templates (
                    id uuid primary key default gen_random_uuid(),
                    name text not null,
                    base_model text not null,
                    material text,
                    method text,
                    texts jsonb not null default '{}'::jsonb,
                    conclusion text,
                    created_by text,
                    created_at timestamptz not null default now()
                )
            """)
            cur.execute("create index if not exists idx_exam_reports_animal on public.exam_reports (animal_id, collected_at)")
            cur.execute("create index if not exists idx_exam_report_files_report on public.exam_report_files (report_id)")
            for t in ("exam_reports", "exam_report_files", "exam_report_templates"):
                cur.execute(f"alter table public.{t} enable row level security")
            cur.execute("alter table public.exam_reports add column if not exists portal_visible boolean not null default false")
        conn.commit()
    _PRONTO = True


# ─── Números ─────────────────────────────────────────────────────────────────

def ler_numero(texto, milhar=False):
    """'12.500' (milhar) / '1,5' / '1.045' / '2,1' → Decimal. Não deu → None."""
    t = (str(texto or "")).strip().replace(" ", "")
    t = re.sub(r"[^\d,.\-]", "", t)
    if not t or not re.search(r"\d", t):
        return None
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".")
    elif "," in t:
        t = t.replace(",", ".")
    elif milhar and re.fullmatch(r"-?\d{1,3}(\.\d{3})+", t):
        t = t.replace(".", "")
    try:
        return Decimal(t)
    except InvalidOperation:
        return None


def fmt_num(v, casas=None):
    """Decimal → texto brasileiro (12.500 · 2,1 · 1,045)."""
    if v is None:
        return ""
    v = Decimal(str(v))
    txt = f"{v:,.{casas}f}" if casas is not None else f"{v.normalize():,f}"
    return txt.replace(",", "X").replace(".", ",").replace("X", ".")


def ref_texto(p, especie):
    if p["tipo"] == "txt":
        return p["normais"][0] if p["normais"] else ""
    faixa = p["ref"].get(especie)
    if not faixa:
        return ""
    return f"{fmt_num(faixa[0], p.get('casas'))} a {fmt_num(faixa[1], p.get('casas'))}"


def _norm(t):
    import unicodedata
    t = unicodedata.normalize("NFKD", str(t or "").strip().lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def avaliar(p, valor, especie):
    """'' (normal ou sem valor) | 'alto' | 'baixo' | 'alterado'."""
    if valor is None or str(valor).strip() == "":
        return ""
    if p["tipo"] == "txt":
        if not p["normais"]:
            return ""
        return "" if _norm(valor) in {_norm(n) for n in p["normais"]} else "alterado"
    faixa = p["ref"].get(especie)
    n = ler_numero(valor, p.get("milhar"))
    if n is None or not faixa:
        return ""
    if n < Decimal(str(faixa[0])):
        return "baixo"
    if n > Decimal(str(faixa[1])):
        return "alto"
    return ""


SETAS = {"alto": "↑", "baixo": "↓", "alterado": "!"}
ROTULO_FLAG = {"alto": "acima", "baixo": "abaixo", "alterado": "alterado"}


def tabela(modelo, valores, especie):
    """Grupos com as linhas prontas para a tela e o PDF."""
    m = MODELOS.get(modelo) or {}
    grupos = []
    for titulo, lista in m.get("grupos", []):
        linhas = []
        for p in lista:
            v = (valores or {}).get(p["chave"], "")
            flag = avaliar(p, v, especie)
            linhas.append({"chave": p["chave"], "rotulo": p["rotulo"], "unidade": p.get("unidade", ""),
                           "valor": v, "ref": ref_texto(p, especie), "flag": flag, "seta": SETAS.get(flag, ""),
                           "tipo": p["tipo"]})
        grupos.append({"titulo": titulo, "linhas": linhas, "preenchidos": sum(1 for l in linhas if l["valor"])})
    return grupos


def alterados(modelo, valores, especie):
    return [l for g in tabela(modelo, valores, especie) for l in g["linhas"] if l["flag"]]


def resumo_alterados(modelo, valores, especie, limite=4):
    """'Ureia 112 ↑ · Creatinina 2,4 ↑' (para o histórico do pet)."""
    alt = alterados(modelo, valores, especie)
    partes = [f"{l['rotulo']} {l['valor']}{(' ' + l['seta']) if l['seta'] != '!' else ''}" for l in alt[:limite]]
    if len(alt) > limite:
        partes.append(f"+{len(alt) - limite}")
    return partes


# ─── Leitura ─────────────────────────────────────────────────────────────────

def _fmt_data(d):
    return d.strftime("%d/%m/%Y") if d else ""


def _fmt_dh(dt):
    return dt.astimezone(BRT).strftime("%d/%m/%Y %H:%M") if dt else ""


def _map_laudo(r):
    if not r:
        return None
    modelo = r["model"] if r["model"] in MODELOS else "livre"
    st = STATUS.get(r["status"], STATUS["rascunho"])
    valores = r.get("values") or {}
    especie = r.get("species") or "cao"
    return {
        "id": str(r["id"]), "numero": r.get("number"), "exam_id": str(r["exam_id"]),
        "client_id": str(r["client_id"]) if r.get("client_id") else "",
        "animal_id": str(r["animal_id"]) if r.get("animal_id") else "",
        "modelo": modelo, "modelo_nome": MODELOS[modelo]["nome"], "modelo_icone": MODELOS[modelo]["icone"],
        "especie": especie, "especie_nome": ESPECIES.get(especie, ""),
        "material": r.get("material") or "", "metodo": r.get("method") or "",
        "coleta_iso": r["collected_at"].isoformat() if r.get("collected_at") else "",
        "coleta": _fmt_data(r.get("collected_at")),
        "vet_nome": r.get("vet_name") or "", "vet_crmv": r.get("vet_crmv") or "",
        "valores": valores, "textos": r.get("texts") or {},
        "conclusao": r.get("conclusion") or "", "obs": r.get("notes") or "",
        "status": r["status"], "status_rotulo": st[0], "status_classe": st[1], "status_icone": st[2],
        "liberado": r["status"] == "liberado",
        "no_portal": r["status"] == "liberado" and bool(r.get("portal_visible")),
        "liberado_em": _fmt_dh(r.get("released_at")), "liberado_por": r.get("released_by") or "",
        "criado_por": r.get("created_by") or "", "atualizado_por": r.get("updated_by") or "",
        "atualizado_em": _fmt_dh(r.get("updated_at")),
    }


def get_exame(exam_id):
    if not db._uuid_or_none(exam_id):
        return None
    r = db._pg_fetchone(
        """select e.*, a.name as animal_name, a.species, a.breed, a.sex, a.birth_date, c.name as client_name
             from public.exams e
             left join public.animals a on a.id = e.animal_id
             left join public.clients c on c.id = e.client_id
            where e.id = %s::uuid""", (exam_id,))
    if not r:
        return None
    animal = db._map_animal_row({"id": r["animal_id"], "client_id": r["client_id"], "name": r.get("animal_name"),
                                 "species": r.get("species"), "breed": r.get("breed"), "sex": r.get("sex"),
                                 "birth_date": r.get("birth_date")}) if r.get("animal_id") else {}
    return {
        "id": str(r["id"]), "id_cliente": str(r["client_id"]) if r.get("client_id") else "",
        "id_animal": str(r["animal_id"]) if r.get("animal_id") else "",
        "data_iso": r["exam_date"].isoformat() if r.get("exam_date") else "",
        "data": _fmt_data(r.get("exam_date")),
        "tipo": r.get("exam_type") or "Exame", "solicitante": r.get("requester") or "",
        "obs": r.get("notes") or "",
        "arquivo": r.get("file_path") if r.get("file_path") and r.get("file_path") != "requer_navegador"
        else (r.get("source_url") or ""),
        "pet": r.get("animal_name") or "", "tutor": r.get("client_name") or "",
        "animal": animal,
    }


def get_laudo(exam_id):
    _init()
    if not db._uuid_or_none(exam_id):
        return None
    return _map_laudo(db._pg_fetchone("select * from public.exam_reports where exam_id = %s::uuid", (exam_id,)))


def exames_do_animal(id_cliente, id_animal):
    """Exames do pet com o laudo (se houver) e os alterados — para o histórico do cliente."""
    _init()
    animal = db._resolve_animal_pg(id_animal)
    if not animal:
        return []
    rows = db._pg_fetchall(
        """select e.id, e.exam_date, e.exam_type, e.requester, e.notes,
                  coalesce(nullif(e.file_path, 'requer_navegador'), e.source_url) as arquivo,
                  e.file_path,
                  r.id as r_id, r.status as r_status, r.model as r_model, r.species as r_species,
                  r."values" as r_values, r.conclusion as r_conclusion, r.vet_name as r_vet
             from public.exams e
             left join public.exam_reports r on r.exam_id = e.id
            where e.animal_id = %s
            order by e.exam_date desc nulls last, e.created_at desc""", (animal["id"],))
    out = []
    for r in rows:
        item = {"id": str(r["id"]), "data": _fmt_data(r.get("exam_date")), "tipo": r.get("exam_type") or "Exame",
                "veterinario": r.get("r_vet") or r.get("requester") or "", "obs": r.get("notes") or "",
                "arquivo": r.get("arquivo") or "", "requer_navegador": r.get("file_path") == "requer_navegador",
                "laudo": None}
        if r.get("r_id"):
            modelo = r["r_model"] if r["r_model"] in MODELOS else "livre"
            st = STATUS.get(r["r_status"], STATUS["rascunho"])
            item["laudo"] = {"status": r["r_status"], "status_rotulo": st[0], "status_classe": st[1],
                             "status_icone": st[2],
                             "alterados": resumo_alterados(modelo, r.get("r_values") or {}, r.get("r_species") or "cao"),
                             "conclusao": (r.get("r_conclusion") or "").strip()}
        out.append(item)
    return out


def laudos_do_animal(animal_id):
    _init()
    rows = db._pg_fetchall(
        """select r.*, e.exam_date, e.exam_type from public.exam_reports r
             join public.exams e on e.id = r.exam_id
            where r.animal_id = %s::uuid
            order by coalesce(r.collected_at, e.exam_date) nulls last""", (animal_id,))
    return rows


def evolucao(animal_id, chave):
    """Pontos de um parâmetro (ex.: creatinina) em todos os laudos do pet, do mais antigo ao mais novo."""
    if not db._uuid_or_none(animal_id):
        return []
    pontos = []
    for r in laudos_do_animal(animal_id):
        p = param(r["model"], chave)
        if not p or p["tipo"] != "num":
            continue
        bruto = (r.get("values") or {}).get(chave)
        n = ler_numero(bruto, p.get("milhar"))
        if n is None:
            continue
        d = r.get("collected_at") or r.get("exam_date")
        pontos.append({"data": _fmt_data(d), "valor": n, "valor_txt": bruto, "exam_id": str(r["exam_id"]),
                       "flag": avaliar(p, bruto, r.get("species") or "cao"), "status": r["status"]})
    return pontos


def parametros_com_historico(animal_id, minimo=2):
    """[(chave, rótulo, n)] dos parâmetros numéricos com pelo menos `minimo` valores."""
    if not db._uuid_or_none(animal_id):
        return []
    conta = {}
    for r in laudos_do_animal(animal_id):
        for p in params_do_modelo(r["model"]):
            if p["tipo"] == "num" and ler_numero((r.get("values") or {}).get(p["chave"]), p.get("milhar")) is not None:
                rot, n = conta.get(p["chave"], (p["rotulo"], 0))
                conta[p["chave"]] = (rot, n + 1)
    return [(k, v[0], v[1]) for k, v in conta.items() if v[1] >= minimo]


def grafico(pontos, p, especie, largura=560, altura=190):
    """Coordenadas para um gráfico de linha em SVG (com a faixa de referência sombreada)."""
    if len(pontos) < 2:
        return None
    faixa = p["ref"].get(especie) if p else None
    vals = [float(x["valor"]) for x in pontos]
    lo, hi = min(vals), max(vals)
    if faixa:
        lo, hi = min(lo, float(faixa[0])), max(hi, float(faixa[1]))
    if hi == lo:
        hi = lo + 1
    folga = (hi - lo) * 0.12
    lo, hi = lo - folga, hi + folga
    if lo < 0 <= min(vals):
        lo = 0
    m_esq, m_dir, m_top, m_base = 52, 18, 24, 34
    w, h = largura - m_esq - m_dir, altura - m_top - m_base

    def y(v):
        return round(m_top + h - (float(v) - lo) / (hi - lo) * h, 1)

    n = len(pontos)
    pts = []
    for i, x in enumerate(pontos):
        px = round(m_esq + (w * i / (n - 1)), 1)
        pts.append({**x, "x": px, "y": y(x["valor"])})
    marcas = []
    for k in range(5):
        v = lo + (hi - lo) * k / 4
        marcas.append({"y": y(v), "txt": fmt_num(Decimal(str(round(v, 2 if hi - lo < 10 else 0))))})
    return {
        "largura": largura, "altura": altura, "esq": m_esq, "dir": largura - m_dir, "topo": m_top,
        "base": m_top + h, "pontos": pts, "linha": " ".join(f"{q['x']},{q['y']}" for q in pts),
        "faixa": ({"y1": y(faixa[1]), "y2": y(faixa[0]), "txt": f"{fmt_num(faixa[0])} a {fmt_num(faixa[1])}"}
                  if faixa else None),
        "marcas": marcas,
    }


# ─── Gravação ────────────────────────────────────────────────────────────────

def _txt(form, chave, limite=4000):
    return (form.get(chave) or "").strip()[:limite]


def _dados_form(form, modelo):
    """Lê o formulário do laudo → colunas de exam_reports."""
    if modelo not in MODELOS:
        raise ValueError("Escolha um modelo de laudo.")
    m = MODELOS[modelo]
    valores = {}
    for p in params_do_modelo(modelo):
        v = _txt(form, f"v_{p['chave']}", 200)
        if v:
            if p["tipo"] == "num" and ler_numero(v, p.get("milhar")) is None:
                raise ValueError(f"{p['rotulo']}: valor “{v}” não é um número.")
            valores[p["chave"]] = v
    textos = {}
    for s in m.get("secoes", []):
        v = _txt(form, f"t_{s['chave']}", 8000)
        if v:
            textos[s["chave"]] = v
    coleta_txt = _txt(form, "coleta", 20)
    coleta = db._parse_date(coleta_txt)
    if coleta_txt and not coleta:
        raise ValueError("Data da coleta inválida. Use dd/mm/aaaa.")
    if coleta and coleta > date.today() + timedelta(days=1):
        raise ValueError("A data da coleta está no futuro.")
    especie = form.get("especie") if form.get("especie") in ESPECIES else "cao"
    return {
        "model": modelo, "species": especie,
        "material": _txt(form, "material", 200) or None, "method": _txt(form, "metodo", 300) or None,
        "collected_at": coleta, "vet_name": _txt(form, "vet_nome", 120) or None,
        "vet_crmv": _txt(form, "vet_crmv", 40) or None,
        "values": valores, "texts": textos,
        "conclusion": _txt(form, "conclusao", 6000) or None, "notes": _txt(form, "obs", 4000) or None,
    }


def _vazio(d):
    return not (d["values"] or d["texts"] or d["conclusion"])


def salvar(exam_id, form, usuario="", liberar=False):
    """Cria ou atualiza o laudo do exame. Devolve o laudo."""
    _init()
    exame = get_exame(exam_id)
    if not exame:
        raise ValueError("Exame não encontrado.")
    atual = get_laudo(exam_id)
    if atual and atual["liberado"]:
        raise ValueError("Este laudo já foi liberado. Volte para rascunho antes de editar.")
    d = _dados_form(form, form.get("modelo") or (atual or {}).get("modelo") or "livre")
    if liberar:
        if _vazio(d):
            raise ValueError("Preencha os resultados ou a conclusão antes de liberar.")
        if not d["vet_name"]:
            raise ValueError("Informe o veterinário responsável antes de liberar.")
    from psycopg2.extras import Json
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cols = ["model", "species", "material", "method", "collected_at", "vet_name", "vet_crmv",
                    "values", "texts", "conclusion", "notes"]
            vals = [Json(d[c]) if c in ("values", "texts") else d[c] for c in cols]
            cols_sql = [f'"{c}"' for c in cols]
            if atual:
                sets = ", ".join(f"{c} = %s" for c in cols_sql)
                cur.execute(f"update public.exam_reports set {sets}, updated_by = %s, updated_at = now() "
                            f"where exam_id = %s::uuid", vals + [usuario or None, exam_id])
            else:
                cur.execute(
                    f"insert into public.exam_reports (exam_id, client_id, animal_id, {', '.join(cols_sql)}, "
                    f"created_by, updated_by) values (%s::uuid, %s, %s, {', '.join(['%s'] * len(cols))}, %s, %s)",
                    [exam_id, exame["id_cliente"] or None, exame["id_animal"] or None] + vals
                    + [usuario or None, usuario or None])
            if liberar:
                cur.execute("update public.exam_reports set status = 'liberado', released_at = now(), "
                            "released_by = %s where exam_id = %s::uuid", (usuario or None, exam_id))
            # O exame acompanha: data da coleta, quem assina e um resumo na observação (se estava vazia).
            if d["collected_at"]:
                cur.execute("update public.exams set exam_date = %s, updated_at = now() where id = %s::uuid",
                            (d["collected_at"], exam_id))
            if d["vet_name"] and not exame["solicitante"]:
                cur.execute("update public.exams set requester = %s where id = %s::uuid", (d["vet_name"], exam_id))
        conn.commit()
    return get_laudo(exam_id)


def mudar_status(exam_id, status, usuario=""):
    _init()
    laudo = get_laudo(exam_id)
    if not laudo:
        raise ValueError("Laudo não encontrado.")
    if status == "liberado":
        if not laudo["vet_nome"]:
            raise ValueError("Informe o veterinário responsável antes de liberar.")
        if not (laudo["valores"] or laudo["textos"] or laudo["conclusao"]):
            raise ValueError("Preencha os resultados ou a conclusão antes de liberar.")
        sql = ("update public.exam_reports set status = 'liberado', released_at = now(), released_by = %s, "
               "updated_at = now() where exam_id = %s::uuid")
    else:
        sql = ("update public.exam_reports set status = 'rascunho', released_at = null, released_by = null, "
               "portal_visible = false, updated_by = %s, updated_at = now() where exam_id = %s::uuid")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (usuario or None, exam_id))
        conn.commit()


def no_portal(exam_id, mostrar):
    """Mostra (ou esconde) o laudo finalizado no portal do tutor. Só a clínica decide."""
    _init()
    laudo = get_laudo(exam_id)
    if not laudo:
        raise ValueError("Laudo não encontrado.")
    if mostrar and not laudo["liberado"]:
        raise ValueError("Finalize o laudo antes de liberar para o tutor.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("update public.exam_reports set portal_visible = %s, updated_at = now() where exam_id = %s::uuid",
                        (bool(mostrar), exam_id))
        conn.commit()


def apagar(exam_id):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.exam_reports where exam_id = %s::uuid", (exam_id,))
        conn.commit()


def criar_exame(id_cliente, id_animal, modelo, form, usuario=""):
    """'Novo exame com laudo': cria o exame (public.exams) e o rascunho do laudo."""
    _init()
    client = db._resolve_client_pg(id_cliente)
    animal = db._resolve_animal_pg(id_animal)
    if not client or not animal or str(animal["client_id"]) != str(client["id"]):
        raise ValueError("Cliente ou pet não encontrado.")
    if modelo not in MODELOS:
        raise ValueError("Escolha um modelo de laudo.")
    tipo = _txt(form, "tipo_exame", 160) or MODELOS[modelo]["nome"]
    coleta = db._parse_date(_txt(form, "coleta", 20)) or date.today()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """insert into public.exams (client_id, animal_id, exam_date, exam_type, requester, notes,
                                             source, requires_browser)
                   values (%s, %s, %s, %s, %s, %s, 'manual', false) returning id""",
                (client["id"], animal["id"], coleta, tipo, _txt(form, "vet_nome", 120) or None, None))
            exam_id = str(cur.fetchone()[0])
        conn.commit()
    try:
        salvar(exam_id, form, usuario)
    except Exception:
        with db._pg_conn() as conn:          # não deixa exame vazio para trás
            with conn.cursor() as cur:
                cur.execute("delete from public.exams where id = %s::uuid", (exam_id,))
            conn.commit()
        raise
    return exam_id


# ─── Anexos (imagens/PDF do laudo) ───────────────────────────────────────────

def _tipo_arquivo(dados, nome):
    if dados[:4] == b"%PDF":
        return "application/pdf"
    if dados[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if dados[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if dados[:4] == b"RIFF" and dados[8:12] == b"WEBP":
        return "image/webp"
    return None


def anexar(exam_id, arquivos, legenda="", usuario=""):
    _init()
    laudo = get_laudo(exam_id)
    if not laudo:
        raise ValueError("Salve o laudo antes de anexar arquivos.")
    arquivos = [a for a in (arquivos or []) if a and a.filename]
    if not arquivos:
        raise ValueError("Escolha pelo menos um arquivo.")
    if len(arquivos) > ANEXOS_POR_VEZ:
        raise ValueError(f"Envie no máximo {ANEXOS_POR_VEZ} arquivos por vez.")
    lidos = []
    for a in arquivos:
        dados = a.read(ANEXO_MAX + 1)
        if len(dados) > ANEXO_MAX:
            raise ValueError(f"“{a.filename}” é muito grande (máximo 10 MB).")
        mime = _tipo_arquivo(dados, a.filename)
        if not mime:
            raise ValueError(f"“{a.filename}”: envie PDF ou imagem (JPG, PNG, WEBP).")
        lidos.append((a.filename[:200], mime, dados))
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            for nome, mime, dados in lidos:
                cur.execute("""insert into public.exam_report_files (report_id, file_name, mime_type, data, caption,
                                                                     created_by)
                               values (%s::uuid, %s, %s, %s, %s, %s)""",
                            (laudo["id"], nome, mime, db.psycopg2.Binary(dados),
                             (legenda or "").strip()[:200] or None, usuario or None))
        conn.commit()
    return len(lidos)


def anexos(report_id, com_dados=False):
    _init()
    if not report_id:
        return []
    extra = ", data" if com_dados else ""
    rows = db._pg_fetchall(
        f"""select id, file_name, mime_type, caption, created_at, length(data) as tamanho{extra}
              from public.exam_report_files where report_id = %s::uuid order by created_at""", (report_id,))
    out = []
    for r in rows:
        a = {"id": str(r["id"]), "nome": r["file_name"], "mime": r["mime_type"],
             "imagem": r["mime_type"].startswith("image/"), "pdf": r["mime_type"] == "application/pdf",
             "legenda": r.get("caption") or "", "quando": _fmt_dh(r["created_at"]),
             "tamanho": f"{(r['tamanho'] or 0) / 1024:.0f} KB" if (r["tamanho"] or 0) < 1024 * 1024
             else f"{r['tamanho'] / 1024 / 1024:.1f} MB".replace(".", ",")}
        if com_dados and a["imagem"]:
            import base64
            a["src"] = f"data:{r['mime_type']};base64,{base64.b64encode(bytes(r['data'])).decode('ascii')}"
        out.append(a)
    return out


def get_anexo(anexo_id):
    _init()
    if not db._uuid_or_none(anexo_id):
        return None
    return db._pg_fetchone(
        """select f.file_name, f.mime_type, f.data, r.exam_id, r.client_id, r.status
             from public.exam_report_files f join public.exam_reports r on r.id = f.report_id
            where f.id = %s::uuid""", (anexo_id,))


def apagar_anexo(anexo_id):
    a = get_anexo(anexo_id)
    if not a:
        raise ValueError("Anexo não encontrado.")
    if a["status"] == "liberado":
        raise ValueError("Volte o laudo para rascunho antes de apagar anexos.")
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.exam_report_files where id = %s::uuid", (anexo_id,))
        conn.commit()
    return str(a["exam_id"])


# ─── Modelos próprios da clínica ─────────────────────────────────────────────

def modelos_clinica(base=None):
    _init()
    where, params = "", ()
    if base:
        where, params = "where base_model = %s", (base,)
    rows = db._pg_fetchall(f"select * from public.exam_report_templates {where} order by lower(name)", params)
    return [{"id": str(r["id"]), "nome": r["name"], "base": r["base_model"],
             "base_nome": MODELOS.get(r["base_model"], {}).get("nome", ""),
             "material": r.get("material") or "", "metodo": r.get("method") or "",
             "textos": r.get("texts") or {}, "conclusao": r.get("conclusion") or "",
             "por": r.get("created_by") or "", "quando": _fmt_dh(r.get("created_at"))} for r in rows]


def get_modelo_clinica(modelo_id):
    if not db._uuid_or_none(modelo_id):
        return None
    return next((m for m in modelos_clinica() if m["id"] == modelo_id), None)


def salvar_modelo_clinica(nome, form, modelo, usuario=""):
    _init()
    nome = (nome or "").strip()[:120]
    if not nome:
        raise ValueError("Dê um nome ao modelo.")
    d = _dados_form(form, modelo)
    from psycopg2.extras import Json
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("""insert into public.exam_report_templates (name, base_model, material, method, texts,
                                                                     conclusion, created_by)
                           values (%s, %s, %s, %s, %s, %s, %s)""",
                        (nome, modelo, d["material"], d["method"], Json(d["texts"]), d["conclusion"], usuario or None))
        conn.commit()


def apagar_modelo_clinica(modelo_id):
    _init()
    if not db._uuid_or_none(modelo_id):
        return
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("delete from public.exam_report_templates where id = %s::uuid", (modelo_id,))
        conn.commit()


# ─── Portal do tutor ─────────────────────────────────────────────────────────

def liberados(exam_ids):
    """{exam_id: número do laudo} só dos laudos liberados."""
    ids = [i for i in (exam_ids or []) if db._uuid_or_none(i)]
    if not ids:
        return {}
    try:
        _init()
        rows = db._pg_fetchall("select exam_id, number from public.exam_reports "
                               "where status = 'liberado' and portal_visible and exam_id = any(%s::uuid[])", (ids,))
    except Exception:
        log.exception("laudos: falha ao listar liberados")
        return {}
    return {str(r["exam_id"]): r["number"] for r in rows}


# ─── Dados para o PDF / tela ─────────────────────────────────────────────────

def montar(exam_id, com_imagens=False):
    exame = get_exame(exam_id)
    if not exame:
        return None
    laudo = get_laudo(exam_id)
    if not laudo:
        return {"exame": exame, "laudo": None}
    m = MODELOS[laudo["modelo"]]
    grupos = tabela(laudo["modelo"], laudo["valores"], laudo["especie"])
    secoes = [{"chave": s["chave"], "rotulo": s["rotulo"], "texto": laudo["textos"].get(s["chave"], "")}
              for s in m.get("secoes", [])]
    return {"exame": exame, "laudo": laudo, "modelo": m, "grupos": grupos, "secoes": secoes,
            "alterados": [l for g in grupos for l in g["linhas"] if l["flag"]],
            "anexos": anexos(laudo["id"], com_dados=com_imagens)}
