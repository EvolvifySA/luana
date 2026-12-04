"""
webapp/automacoes.py — Central de automações (lembretes sem IA: regras + relógio).

Cada automação é uma regra fixa ("vacina vence em N dias", "conta vence amanhã"...)
que a clínica liga/desliga e ajusta na tela Automações: quando dispara, por qual
canal e o texto (com variáveis como {tutor}, {pet}, {data}, {clinica}).

Canais:
  * email ............... e-mail para o tutor (email_utils, SMTP da plataforma)
  * whatsapp_manual ..... "fila do WhatsApp": o lembrete fica pronto na tela e a
                          equipe envia com 1 clique (abre wa.me com o texto)
  * email_senao_whatsapp  e-mail; se o tutor não tiver e-mail, vai para a fila
  * whatsapp_auto ....... FUTURO: envio automático pela uazapi. Hoje está pausado
                          (decisão do dono); escolhido, cai na fila manual.
  * sistema ............. (equipe) aviso no feed de atividades
  * email_equipe ........ (equipe) aviso no feed + e-mail da clínica

O executor rodar_automacoes() é idempotente: cada lembrete tem uma chave única
(automação + alvo + data de referência) em public.automation_log, então rodar
várias vezes (botão, cron a cada 15 min, dois workers ao mesmo tempo) nunca envia
duas vezes a mesma coisa. simular=True não grava nada e não envia nada.
"""

import html
import logging
import os
import re
from datetime import date, datetime, time, timedelta, timezone

import config

from . import planos
from . import atividades, db, email_utils

log = logging.getLogger(__name__)

BRT = timezone(timedelta(hours=-3))
LIMITE_POR_EXECUCAO = 40          # envios por rodada (o cron roda de novo em 15 min)
HORA_LIMITE_TUTOR = "20:00"       # depois disso não manda nada para tutor (retoma no dia seguinte)
MAX_TENTATIVAS = 5                # erro / sem contato: tenta de novo nas próximas rodadas até aqui

# ─── Canais ──────────────────────────────────────────────────────────────────

CANAIS = {
    "email_senao_whatsapp": {"rotulo": "E-mail (sem e-mail, vai para a fila do WhatsApp)", "icone": "bi-envelope-paper",
                             "curto": "E-mail ou WhatsApp", "publico": "tutor"},
    "email":                {"rotulo": "Só e-mail", "icone": "bi-envelope", "curto": "E-mail", "publico": "tutor"},
    "whatsapp_manual":      {"rotulo": "Fila do WhatsApp (a equipe envia com 1 clique)", "icone": "bi-whatsapp",
                             "curto": "Fila do WhatsApp", "publico": "tutor"},
    "whatsapp_auto":        {"rotulo": "WhatsApp automático", "icone": "bi-robot",
                             "curto": "WhatsApp automático", "publico": "tutor"},
    "sistema":              {"rotulo": "Aviso no sistema (tela de atividades)", "icone": "bi-bell",
                             "curto": "Aviso no sistema", "publico": "equipe"},
    "email_equipe":         {"rotulo": "Aviso no sistema + e-mail da clínica", "icone": "bi-envelope-at",
                             "curto": "Sistema + e-mail", "publico": "equipe"},
}

STATUS_LOG = {
    "enviado":     ("Enviado", "pill-green"),
    "pendente":    ("Na fila do WhatsApp", "pill-amber"),
    "enviando":    ("Enviando", "pill-blue"),
    "erro":        ("Erro", "pill-red"),
    "sem_contato": ("Sem contato", "pill-gray"),
    "descartado":  ("Descartado", "pill-gray"),
}


def whatsapp_auto_disponivel():
    """Canal futuro. Só liga com AUTOMACOES_WHATSAPP_AUTO=1 + uazapi configurada.
    Hoje o envio automático por WhatsApp está pausado por decisão do dono."""
    return (os.environ.get("AUTOMACOES_WHATSAPP_AUTO", "0").strip() == "1"
            and bool(config.UAZAPI_URL and config.UAZAPI_TOKEN))


def status_canais():
    return {
        "email": email_utils.email_configurado(),
        "email_clinica": bool((config.CLINICA.get("email") or "").strip()),
        "whatsapp_manual": True,
        "whatsapp_auto": whatsapp_auto_disponivel(),
        "token_cron": bool(os.environ.get("AUTOMACOES_TOKEN", "").strip()),
    }


# ─── Definição das automações ────────────────────────────────────────────────
#
# dias_rotulo: o que o número "dias" significa (None = não usa).
# variaveis: (nome, explicação) — aparecem como "chips" na tela de edição.

_VARS_TUTOR = [("tutor", "primeiro nome do tutor"), ("tutor_completo", "nome completo do tutor"),
               ("pet", "nome do pet"), ("clinica", "nome da clínica")]

AUTOMACOES = [
    {
        "chave": "vacina_vencendo", "nome": "Vacina vencendo", "publico": "tutor", "icone": "bi-shield-plus",
        "descricao": "Avisa o tutor alguns dias antes de a próxima dose de uma vacina vencer.",
        "dias_rotulo": "dias antes do vencimento", "dias_min": 1, "dias_max": 60,
        "padrao": {"ativo": False, "dias": 7, "hora": "09:00", "canal": "email_senao_whatsapp",
                   "assunto": "Vacina do(a) {pet} vence {quando} — {clinica}",
                   "texto": "Olá, {tutor}! Aqui é da {clinica}. 💉 A vacina {vacina} do(a) {pet} vence {quando} "
                            "({data}). Quer agendar a próxima dose? É só responder esta mensagem."},
        "variaveis": _VARS_TUTOR + [("vacina", "nome da vacina"), ("data", "data do vencimento"),
                                    ("quando", "hoje / amanhã / em 5 dias")],
        "exemplo": {"vacina": "V10", "data": "10/12/2026", "quando": "em 7 dias"},
    },
    {
        "chave": "vacina_vencida", "nome": "Vacina vencida", "publico": "tutor", "icone": "bi-shield-exclamation",
        "descricao": "Avisa o tutor quando a vacina já venceu e o pet ainda não voltou para a dose de reforço "
                     "(só vacinas vencidas há até 30 dias além do prazo escolhido).",
        "dias_rotulo": "dias depois de vencer", "dias_min": 1, "dias_max": 60,
        "padrao": {"ativo": False, "dias": 3, "hora": "09:00", "canal": "email_senao_whatsapp",
                   "assunto": "A vacina do(a) {pet} venceu — {clinica}",
                   "texto": "Olá, {tutor}! Aqui é da {clinica}. A vacina {vacina} do(a) {pet} venceu em {data}. "
                            "Para manter o(a) {pet} protegido(a), vamos agendar o reforço?"},
        "variaveis": _VARS_TUTOR + [("vacina", "nome da vacina"), ("data", "data em que venceu")],
        "exemplo": {"vacina": "Antirrábica", "data": "28/11/2026"},
    },
    {
        "chave": "agendamento_vespera", "nome": "Lembrete de agendamento", "publico": "tutor",
        "icone": "bi-calendar-check",
        "descricao": "Lembra o tutor do atendimento marcado na agenda (agendado ou confirmado).",
        "dias_rotulo": "dias antes (1 = na véspera)", "dias_min": 1, "dias_max": 7,
        "padrao": {"ativo": False, "dias": 1, "hora": "10:00", "canal": "whatsapp_manual",
                   "assunto": "Lembrete: atendimento do(a) {pet} {quando} — {clinica}",
                   "texto": "Olá, {tutor}! Aqui é da {clinica}. Lembrete: o atendimento do(a) {pet} ({tipo}) "
                            "está marcado para {quando}, {data} {hora}. Podemos confirmar?"},
        "variaveis": _VARS_TUTOR + [("data", "dia do atendimento"), ("hora", "ex.: às 14:30 (vazio se sem horário)"),
                                    ("tipo", "tipo do atendimento"), ("dia_semana", "segunda, terça…"),
                                    ("quando", "amanhã / em 2 dias")],
        "exemplo": {"data": "04/12/2026", "hora": "às 14:30", "tipo": "Consulta", "dia_semana": "sexta-feira",
                    "quando": "amanhã"},
    },
    {
        "chave": "retorno_consulta", "nome": "Retorno de consulta", "publico": "tutor", "icone": "bi-arrow-repeat",
        "descricao": "Avisa o tutor que o retorno marcado na consulta está chegando "
                     "(se o pet ainda não voltou depois da consulta).",
        "dias_rotulo": "dias antes do retorno", "dias_min": 0, "dias_max": 30,
        "padrao": {"ativo": False, "dias": 2, "hora": "09:00", "canal": "whatsapp_manual",
                   "assunto": "Retorno do(a) {pet} — {clinica}",
                   "texto": "Olá, {tutor}! Aqui é da {clinica}. O retorno do(a) {pet} está previsto para {quando} "
                            "({data}). Quer que a gente agende um horário?"},
        "variaveis": _VARS_TUTOR + [("data", "data do retorno"), ("quando", "hoje / amanhã / em 2 dias")],
        "exemplo": {"data": "05/12/2026", "quando": "em 2 dias"},
    },
    {
        "chave": "banho_pronto", "nome": "Banho e tosa pronto", "publico": "tutor", "icone": "bi-droplet-half",
        "descricao": "Quando o banho/tosa é marcado como \"Pronto p/ buscar\", avisa o tutor.",
        "dias_rotulo": None, "modulo": "petshop",
        "padrao": {"ativo": False, "dias": 0, "hora": "07:00", "canal": "whatsapp_manual",
                   "assunto": "O(a) {pet} está pronto(a) para buscar — {clinica}",
                   "texto": "Olá, {tutor}! Aqui é da {clinica}. O(a) {pet} já está prontinho(a) para buscar. 🐾"},
        "variaveis": _VARS_TUTOR + [("servicos", "serviços feitos (ex.: Banho, Tosa)")],
        "exemplo": {"servicos": "Banho, Corte de unhas"},
    },
    {
        "chave": "pacote_acabando", "nome": "Pacote de banho acabando", "publico": "tutor", "icone": "bi-ticket-perforated",
        "descricao": "Oferece a renovação quando o pacote de banho e tosa do pet está na última sessão "
                     "ou vence nos próximos dias (uma vez por pacote).",
        "dias_rotulo": "dias antes do vencimento", "dias_min": 1, "dias_max": 30, "modulo": "petshop",
        "padrao": {"ativo": False, "dias": 7, "hora": "10:00", "canal": "whatsapp_manual",
                   "assunto": "Pacote de banho do(a) {pet} {situacao} · {clinica}",
                   "texto": "Olá, {tutor}! Aqui é da {clinica}. O pacote \"{pacote}\" do(a) {pet} {situacao} "
                            "(restam {restantes} sessão(ões), válido até {validade}). Quer renovar? 🐾"},
        "variaveis": _VARS_TUTOR + [("pacote", "nome do pacote"), ("restantes", "sessões que faltam"),
                                    ("validade", "último dia do pacote"),
                                    ("situacao", "está acabando / vence em 5 dias")],
        "exemplo": {"pacote": "4 banhos/mês P", "restantes": "1", "validade": "12/01/2027",
                    "situacao": "está acabando"},
    },
    {
        "chave": "conta_vencendo", "nome": "Conta a pagar vencendo", "publico": "equipe", "icone": "bi-wallet2",
        "descricao": "Avisa a equipe das contas a pagar que vencem nos próximos dias e ainda estão em aberto.",
        "dias_rotulo": "dias antes (1 = vence amanhã)", "dias_min": 0, "dias_max": 15,
        "padrao": {"ativo": True, "dias": 1, "hora": "08:00", "canal": "sistema",
                   "assunto": "Conta vence {quando}: {descricao}",
                   "texto": "Conta a pagar vence {quando} ({data}): {descricao} — {valor}."},
        "variaveis": [("descricao", "descrição da conta"), ("valor", "valor (R$)"), ("fornecedor", "fornecedor"),
                      ("data", "vencimento"), ("quando", "hoje / amanhã"), ("clinica", "nome da clínica")],
        "exemplo": {"descricao": "Aluguel", "valor": "R$ 1.200,00", "fornecedor": "Imobiliária", "data": "04/12/2026",
                    "quando": "amanhã"},
    },
    {
        "chave": "hotel_atrasado", "nome": "Cuidado do hotel atrasado", "publico": "equipe", "icone": "bi-house-heart",
        "descricao": "Remédio, comida ou outro cuidado do hotel que passou do horário e não foi marcado como feito.",
        "dias_rotulo": "minutos de tolerância depois do horário", "dias_min": 0, "dias_max": 240, "modulo": "hotel",
        "padrao": {"ativo": True, "dias": 30, "hora": "00:00", "canal": "sistema",
                   "assunto": "Hotel: {tipo} do(a) {pet} atrasado(a)",
                   "texto": "Hotel: {tipo} do(a) {pet} das {horario} ainda não foi marcado(a) — {tarefa}. "
                            "Acomodação: {acomodacao}."},
        "variaveis": [("pet", "nome do pet"), ("tipo", "Medicação, Alimentação…"), ("tarefa", "o que deve ser feito"),
                      ("horario", "horário previsto"), ("acomodacao", "baia / canil"), ("clinica", "nome da clínica")],
        "exemplo": {"pet": "Thor", "tipo": "Medicação", "tarefa": "Dipirona 10 gotas", "horario": "08:00",
                    "acomodacao": "Baia 2"},
    },
    {
        "chave": "estoque_alerta", "nome": "Estoque baixo / validade próxima", "publico": "equipe", "icone": "bi-box-seam",
        "descricao": "Um resumo por dia dos itens no mínimo ou zerados e dos que vencem em breve "
                     "(estoque da clínica e, com o Acesso Pet, o do pet shop).",
        "dias_rotulo": "dias para considerar a validade próxima", "dias_min": 1, "dias_max": 120,
        "padrao": {"ativo": True, "dias": 30, "hora": "08:00", "canal": "sistema",
                   "assunto": "Estoque: {qtd_baixo} para repor, {qtd_validade} vencendo",
                   "texto": "Estoque: {qtd_baixo} item(ns) no mínimo ou zerado(s) e {qtd_validade} vencendo em até "
                            "{dias} dias. {lista}"},
        "variaveis": [("qtd_baixo", "quantos estão no mínimo/zerados"), ("qtd_validade", "quantos vencem em breve"),
                      ("dias", "dias da validade"), ("lista", "nomes dos itens"), ("clinica", "nome da clínica")],
        "exemplo": {"qtd_baixo": "3", "qtd_validade": "2", "dias": "30",
                    "lista": "Repor: Seringa 3ml, Vacina V10. Vencendo: Dipirona (12/12)."},
    },
]
POR_CHAVE = {a["chave"]: a for a in AUTOMACOES}


def canais_permitidos(auto):
    return [k for k, c in CANAIS.items() if c["publico"] == auto["publico"]]


def disponivel(auto):
    """(True, '') ou (False, motivo) — automações de módulos que a clínica não tem."""
    mod = auto.get("modulo")
    if mod == "hotel" and not planos.liberado("hotel"):
        return False, "Módulo Hotel desligado"
    if mod == "petshop" and not planos.liberado("petshop"):
        return False, "Módulo Acesso Pet desligado"
    return True, ""


# ─── Banco ───────────────────────────────────────────────────────────────────

_PRONTO = False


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
                create table if not exists public.automation_log (
                    id uuid primary key default gen_random_uuid(),
                    automation text not null,
                    target_key text not null,
                    ref_date date not null,
                    audience text not null default 'tutor',
                    channel text not null,
                    status text not null,
                    client_id uuid references public.clients(id) on delete set null,
                    animal_id uuid references public.animals(id) on delete set null,
                    recipient_name text,
                    recipient_contact text,
                    subject text,
                    message text,
                    wa_link text,
                    link_endpoint text,
                    link_args jsonb not null default '{}'::jsonb,
                    error text,
                    attempts int not null default 1,
                    run_origin text,
                    created_at timestamptz not null default now(),
                    updated_at timestamptz not null default now(),
                    sent_at timestamptz,
                    sent_by text,
                    unique (automation, target_key, ref_date)
                )
            """)
            cur.execute("create index if not exists idx_automation_log_created on public.automation_log (created_at desc)")
            cur.execute("create index if not exists idx_automation_log_fila on public.automation_log (status) "
                        "where status = 'pendente'")
            cur.execute("""
                create table if not exists public.automation_runs (
                    id uuid primary key default gen_random_uuid(),
                    origin text not null,
                    started_at timestamptz not null default now(),
                    finished_at timestamptz,
                    summary jsonb not null default '{}'::jsonb,
                    error text
                )
            """)
            cur.execute("create index if not exists idx_automation_runs_started on public.automation_runs (started_at desc)")
            for t in ("app_settings", "automation_log", "automation_runs"):
                cur.execute(f"alter table public.{t} enable row level security")
        conn.commit()
    _PRONTO = True


# ─── Configuração (public.app_settings, key 'automacoes') ────────────────────

_HORA_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def carregar_config():
    """{chave: {ativo, dias, hora, canal, assunto, texto}} — padrão + o que a clínica salvou."""
    _init()
    row = db._pg_fetchone("select value from public.app_settings where key = 'automacoes'")
    salvo = (row or {}).get("value") or {}
    cfg = {}
    for a in AUTOMACOES:
        c = dict(a["padrao"])
        s = salvo.get(a["chave"]) or {}
        for k in c:
            if k in s and s[k] is not None:
                c[k] = s[k]
        if c["canal"] not in canais_permitidos(a):
            c["canal"] = a["padrao"]["canal"]
        cfg[a["chave"]] = c
    return cfg


def _validar(auto, dados):
    """Normaliza o formulário de uma automação. Levanta ValueError com mensagem amigável."""
    p = auto["padrao"]
    c = {"ativo": str(dados.get("ativo", "")).lower() in ("1", "on", "true", "sim")}
    if auto.get("dias_rotulo"):
        try:
            dias = int(str(dados.get("dias", p["dias"])).strip())
        except ValueError:
            raise ValueError("Informe um número inteiro em \"" + auto["dias_rotulo"] + "\".")
        if not auto["dias_min"] <= dias <= auto["dias_max"]:
            raise ValueError(f"Use um número entre {auto['dias_min']} e {auto['dias_max']}.")
        c["dias"] = dias
    else:
        c["dias"] = p["dias"]
    hora = (dados.get("hora") or p["hora"]).strip()
    if not _HORA_RE.match(hora):
        raise ValueError("Horário inválido. Use o formato 24h, ex.: 09:00.")
    c["hora"] = hora
    canal = dados.get("canal") or p["canal"]
    if canal not in canais_permitidos(auto):
        raise ValueError("Canal inválido.")
    c["canal"] = canal
    texto = (dados.get("texto") or "").strip()
    if not texto:
        raise ValueError("Escreva o texto da mensagem.")
    c["texto"] = texto[:2000]
    c["assunto"] = ((dados.get("assunto") or "").strip() or p["assunto"])[:200]
    return c


def salvar_config(chave, dados):
    auto = POR_CHAVE.get(chave)
    if not auto:
        raise ValueError("Automação não encontrada.")
    nova = _validar(auto, dados)
    _gravar_parcial(chave, nova)
    return nova


def alternar(chave, ligar):
    if chave not in POR_CHAVE:
        raise ValueError("Automação não encontrada.")
    _gravar_parcial(chave, {"ativo": bool(ligar)})


def restaurar_texto(chave):
    auto = POR_CHAVE.get(chave)
    if not auto:
        raise ValueError("Automação não encontrada.")
    _gravar_parcial(chave, {"texto": auto["padrao"]["texto"], "assunto": auto["padrao"]["assunto"]})


def _gravar_parcial(chave, campos):
    _init()
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            # Mescla só esta automação no JSON (não pisa nas outras, mesmo com duas abas abertas).
            cur.execute(
                """insert into public.app_settings (key, value, updated_at)
                   values ('automacoes', jsonb_build_object(%s::text, %s::jsonb), now())
                   on conflict (key) do update
                      set value = public.app_settings.value || jsonb_build_object(
                              %s::text, coalesce(public.app_settings.value -> %s::text, '{}'::jsonb) || %s::jsonb),
                          updated_at = now()""",
                (chave, db.Json(campos), chave, chave, db.Json(campos)),
            )
        conn.commit()


# ─── Texto: variáveis ────────────────────────────────────────────────────────

_VAR_RE = re.compile(r"\{(\w+)\}")


def preencher(texto, variaveis):
    """Troca {variavel} pelo valor. Variável desconhecida fica como está (não quebra)."""
    def troca(m):
        v = variaveis.get(m.group(1))
        return m.group(0) if v is None else str(v)
    texto = _VAR_RE.sub(troca, texto or "")
    return re.sub(r"[ \t]{2,}", " ", texto).replace(" .", ".").replace(" ,", ",").strip()


def exemplo_variaveis(auto):
    base = {"tutor": "Maria", "tutor_completo": "Maria Silva", "pet": "Thor", "clinica": _nome_clinica_seguro()}
    base.update(auto.get("exemplo") or {})
    return base


def _nome_clinica_seguro():
    try:
        from .aparencia import nome_clinica
        return nome_clinica()
    except Exception:
        return config.CLINICA.get("nome") or ""


# ─── Datas ───────────────────────────────────────────────────────────────────

_SEMANA = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]


def agora_brt():
    """Hora de Brasília sem fuso (o servidor/contêiner costuma estar em UTC)."""
    return datetime.now(timezone.utc).astimezone(BRT).replace(tzinfo=None)


def _quando(dia, hoje):
    n = (dia - hoje).days
    if n == 0:
        return "hoje"
    if n == 1:
        return "amanhã"
    if n == -1:
        return "ontem"
    return f"em {n} dias" if n > 0 else f"há {-n} dias"


def _br(d):
    return d.strftime("%d/%m/%Y") if d else ""


def _primeiro_nome(nome):
    return (nome or "").strip().split(" ")[0].title()


def _brl(v):
    try:
        return "R$ " + f"{float(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (TypeError, ValueError):
        return ""


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _email_valido(e):
    e = (e or "").strip()
    return e if _EMAIL_RE.match(e) else ""


def _numero_whats(fone):
    d = re.sub(r"\D", "", fone or "")
    if len(d) in (10, 11):
        d = "55" + d
    return d if len(d) >= 12 else ""


def link_whatsapp(fone, texto):
    from urllib.parse import quote
    n = _numero_whats(fone)
    return f"https://wa.me/{n}?text={quote(texto)}" if n else ""


# ─── Coletores: quem deve receber cada lembrete agora ────────────────────────
#
# Cada coletor devolve uma lista de "alvos":
#   {target_key, ref_date, client_id, animal_id, nome, email, fone, vars, link: (endpoint, args)}

def _alvo_tutor(r, target, ref, vars_extra, link=None):
    nome = r.get("client_name") or r.get("tutor_name") or ""
    v = {"tutor": _primeiro_nome(nome) or "tudo bem", "tutor_completo": nome.strip(),
         "pet": (r.get("animal_name") or r.get("pet_name") or "seu pet").strip().title()}
    v.update(vars_extra)
    cid = str(r["client_id"]) if r.get("client_id") else None
    return {"target_key": str(target), "ref_date": ref, "client_id": cid,
            "animal_id": str(r["animal_id"]) if r.get("animal_id") else None,
            "nome": nome.strip(), "email": _email_valido(r.get("client_email")),
            "fone": (r.get("fone") or "").strip(), "vars": v,
            "link": link or (("cliente", {"id_cliente": cid}) if cid else None)}


_SQL_VACINAS = """
    select * from (
        select distinct on (coalesce(v.animal_id, v.client_id), lower(trim(coalesce(v.vaccine_name, ''))))
               v.id, v.vaccine_name, (coalesce(v.return_attended, false) or v.return_declined_at is not null) as return_attended,
               coalesce(v.return_at, (v.applied_at + interval '1 year')::date) as due_date,
               c.id as client_id, c.name as client_name, c.email as client_email,
               coalesce(nullif(c.mobile, ''), c.phone) as fone,
               a.id as animal_id, a.name as animal_name, a.deceased_at
          from public.vaccinations v
          join public.clients c on c.id = v.client_id
     left join public.animals a on a.id = v.animal_id
         where v.applied_at is not null or v.return_at is not null
      order by coalesce(v.animal_id, v.client_id), lower(trim(coalesce(v.vaccine_name, ''))),
               v.applied_at desc nulls last, v.created_at desc
    ) x
    where not x.return_attended and x.deceased_at is null
      and x.due_date between %s and %s
    order by x.due_date
"""


def _col_vacina_vencendo(agora, c):
    hoje = agora.date()
    rows = db._pg_fetchall(_SQL_VACINAS, (hoje, hoje + timedelta(days=int(c["dias"]))))
    return [_alvo_tutor(r, r["id"], r["due_date"],
                        {"vacina": r.get("vaccine_name") or "Vacina", "data": _br(r["due_date"]),
                         "quando": _quando(r["due_date"], hoje)}) for r in rows]


def _col_vacina_vencida(agora, c):
    hoje = agora.date()
    dias = max(1, int(c["dias"]))
    rows = db._pg_fetchall(_SQL_VACINAS, (hoje - timedelta(days=dias + 30), hoje - timedelta(days=dias)))
    return [_alvo_tutor(r, r["id"], r["due_date"],
                        {"vacina": r.get("vaccine_name") or "Vacina", "data": _br(r["due_date"]),
                         "quando": _quando(r["due_date"], hoje)}) for r in rows]


def _col_agendamento(agora, c):
    hoje = agora.date()
    rows = db._pg_fetchall(
        """select ap.id, ap.appointment_date, ap.start_time, ap.agenda_type,
                  c.id as client_id, c.name as client_name, c.email as client_email,
                  coalesce(nullif(c.mobile, ''), c.phone) as fone,
                  a.id as animal_id, a.name as animal_name
             from public.appointments ap
             join public.clients c on c.id = ap.client_id
        left join public.animals a on a.id = ap.animal_id
            where ap.appointment_date > %s and ap.appointment_date <= %s
              and coalesce(ap.status, 'scheduled') in ('scheduled', 'waiting')
            order by ap.appointment_date, ap.start_time nulls last""",
        (hoje, hoje + timedelta(days=int(c["dias"]))))
    saida = []
    for r in rows:
        d = r["appointment_date"]
        saida.append(_alvo_tutor(r, r["id"], d, {
            "data": _br(d), "quando": _quando(d, hoje), "dia_semana": _SEMANA[d.weekday()],
            "hora": ("às " + r["start_time"].strftime("%H:%M")) if r.get("start_time") else "",
            "tipo": (r.get("agenda_type") or "atendimento"),
        }))
    return saida


def _col_retorno(agora, c):
    hoje = agora.date()
    rows = db._pg_fetchall(
        """select co.id, co.return_date,
                  c.id as client_id, c.name as client_name, c.email as client_email,
                  coalesce(nullif(c.mobile, ''), c.phone) as fone,
                  a.id as animal_id, a.name as animal_name
             from public.consultations co
             join public.clients c on c.id = co.client_id
        left join public.animals a on a.id = co.animal_id
            where co.return_date is not null
              and co.return_date between %s and %s
              and (a.id is null or a.deceased_at is null)
              and not exists (select 1 from public.consultations co2
                               where co2.animal_id = co.animal_id and co2.id <> co.id
                                 and co2.consultation_date > co.consultation_date)
            order by co.return_date""",
        (hoje, hoje + timedelta(days=int(c["dias"]))))
    return [_alvo_tutor(r, r["id"], r["return_date"],
                        {"data": _br(r["return_date"]), "quando": _quando(r["return_date"], hoje)},
                        link=("ver_consulta", {"consulta_id": str(r["id"])})) for r in rows]


def _col_banho_pronto(agora, c):
    from . import petshop_db
    petshop_db._init()
    hoje = agora.date()
    rows = db._pg_fetchall(
        """select s.id, s.service_date, s.pet_name, s.tutor_name, s.phone as fone, s.services,
                  s.client_id, s.animal_id, c.name as client_name, c.email as client_email,
                  a.name as animal_name
             from public.petshop_services s
        left join public.clients c on c.id = s.client_id
        left join public.animals a on a.id = s.animal_id
            where s.status = 'pronto' and not coalesce(s.is_sample, false)
              and s.service_date between %s and %s
            order by s.service_date, s.start_time nulls last""",
        (hoje - timedelta(days=1), hoje))
    return [_alvo_tutor(r, r["id"], r["service_date"], {"servicos": ", ".join(r.get("services") or [])},
                        link=("petshop_servicos", {})) for r in rows]


def _col_pacote(agora, c):
    from . import pacotes_db
    pacotes_db._init()
    hoje = agora.date()
    rows = db._pg_fetchall(
        """select * from (
             select p.id, p.name, p.sessions, p.expires_on, p.pet_name, p.tutor_name, p.phone as fone,
                    p.client_id, p.animal_id, c.name as client_name, c.email as client_email,
                    a.name as animal_name,
                    p.sessions - (select count(*) from public.petshop_package_uses u
                                   where u.package_id = p.id and u.reversed_at is null) as restantes
               from public.petshop_packages p
          left join public.tickets t on t.id = p.ticket_id
          left join public.clients c on c.id = p.client_id
          left join public.animals a on a.id = p.animal_id
              where p.status = 'ativo' and coalesce(t.status, '') <> 'cancelled'
                and p.start_date <= %s and p.expires_on >= %s
           ) x
           where x.restantes > 0 and (x.restantes = 1 or x.expires_on <= %s)
           order by x.expires_on""",
        (hoje, hoje, hoje + timedelta(days=int(c["dias"]))))
    saida = []
    for r in rows:
        dias = (r["expires_on"] - hoje).days
        if r["restantes"] == 1:
            situacao = "está na última sessão"
        else:
            situacao = "vence " + _quando(r["expires_on"], hoje)
        # Uma oferta por pacote (chave = pacote + vencimento).
        saida.append(_alvo_tutor(r, r["id"], r["expires_on"], {
            "pacote": r["name"], "restantes": str(r["restantes"]), "validade": _br(r["expires_on"]),
            "situacao": situacao, "dias": str(dias)},
            link=("petshop_pacote", {"pacote_id": str(r["id"])})))
    return saida


def _col_conta(agora, c):
    from . import gestao_db
    gestao_db._init_contas()
    hoje = agora.date()
    rows = db._pg_fetchall(
        """select id, description, supplier, amount, due_date from public.payables
            where paid_at is null and due_date between %s and %s order by due_date, description""",
        (hoje, hoje + timedelta(days=int(c["dias"]))))
    return [{"target_key": str(r["id"]), "ref_date": r["due_date"], "client_id": None, "animal_id": None,
             "nome": "Equipe", "email": "", "fone": "",
             "vars": {"descricao": r["description"], "valor": _brl(r["amount"]), "fornecedor": r.get("supplier") or "",
                      "data": _br(r["due_date"]), "quando": _quando(r["due_date"], hoje)},
             "link": ("financeiro", {})} for r in rows]


def _col_hotel(agora, c):
    from . import hotel_db
    hoje = agora.date()
    tol = timedelta(minutes=int(c["dias"]))
    saida = []
    for t in hotel_db.tarefas_do_dia(dia=hoje):
        if t["feito"]:
            continue
        try:
            previsto = datetime.combine(hoje, time.fromisoformat(t["horario"]))
        except ValueError:
            continue
        if previsto + tol > agora:
            continue
        saida.append({
            "target_key": f"{t['item_id']}:{t['horario']}", "ref_date": hoje, "client_id": None, "animal_id": None,
            "nome": "Equipe", "email": "", "fone": "",
            "vars": {"pet": t["animal"], "tipo": t["tipo_label"], "tarefa": t["descricao"], "horario": t["horario"],
                     "acomodacao": t["acomodacao"] or "—"},
            "link": ("hotel_estadia", {"estadia_id": t["estadia_id"]}),
        })
    return saida


def _col_estoque(agora, c):
    from . import petshop_db
    petshop_db._init()
    hoje = agora.date()
    dias = int(c["dias"])
    setores = ["clinica"] + (["petshop"] if planos.liberado("petshop") else [])
    baixos = db._pg_fetchall(
        """select name, setor from public.petshop_products
            where active and not coalesce(is_sample, false) and setor = any(%s)
              and (quantity <= 0 or (min_quantity > 0 and quantity <= min_quantity))
            order by (quantity <= 0) desc, lower(name)""", (setores,))
    vencendo = db._pg_fetchall(
        """select name, setor, expiry_date from public.petshop_products
            where active and not coalesce(is_sample, false) and setor = any(%s)
              and quantity > 0 and expiry_date is not null and expiry_date <= %s
            order by expiry_date, lower(name)""", (setores, hoje + timedelta(days=dias)))
    if not baixos and not vencendo:
        return []

    def nomes(lista, com_data=False):
        partes = [(r["name"] + (f" ({r['expiry_date'].strftime('%d/%m')})" if com_data else "")) for r in lista[:8]]
        return ", ".join(partes) + (f" e mais {len(lista) - 8}" if len(lista) > 8 else "")

    lista = []
    if baixos:
        lista.append("Repor: " + nomes(baixos) + ".")
    if vencendo:
        lista.append("Vencendo: " + nomes(vencendo, True) + ".")
    return [{"target_key": "estoque", "ref_date": hoje, "client_id": None, "animal_id": None,
             "nome": "Equipe", "email": "", "fone": "",
             "vars": {"qtd_baixo": str(len(baixos)), "qtd_validade": str(len(vencendo)), "dias": str(dias),
                      "lista": " ".join(lista)},
             "link": ("estoque", {})}]


COLETORES = {
    "vacina_vencendo": _col_vacina_vencendo,
    "vacina_vencida": _col_vacina_vencida,
    "agendamento_vespera": _col_agendamento,
    "retorno_consulta": _col_retorno,
    "banho_pronto": _col_banho_pronto,
    "pacote_acabando": _col_pacote,
    "conta_vencendo": _col_conta,
    "hotel_atrasado": _col_hotel,
    "estoque_alerta": _col_estoque,
}


# ─── Envio ───────────────────────────────────────────────────────────────────

def _corpo_email(texto, clinica):
    limpo = texto.replace("*", "")
    c = html.escape(clinica)
    corpo = html.escape(limpo).replace("\n", "<br>")
    return limpo, f"""\
<div style="font-family:Segoe UI,Arial,sans-serif;max-width:520px;margin:0 auto;padding:24px;color:#1e293b">
  <p style="margin:0 0 12px;color:#64748b;font-size:13px">{c}</p>
  <div style="font-size:15px;line-height:1.55">{corpo}</div>
  <p style="font-size:12px;color:#94a3b8;margin:24px 0 0">Mensagem automática de {c}.</p>
</div>"""


def _enviar_whatsapp_auto(numero, texto):
    """FUTURO: envio automático pela uazapi (mesmo endpoint de whatsapp.avisar_clinica).
    Só é chamado se whatsapp_auto_disponivel(). Levanta exceção se a API recusar."""
    import requests
    resp = requests.post(config.UAZAPI_URL.rstrip("/") + "/send/text", headers={"token": config.UAZAPI_TOKEN},
                         json={"number": numero, "text": texto}, timeout=15)
    if resp.status_code >= 300:
        raise RuntimeError(f"uazapi recusou ({resp.status_code}): {resp.text[:200]}")


def _plano_canal(auto, canal, alvo):
    """Decide o canal efetivo: ('email'|'whatsapp_manual'|'whatsapp_auto'|'sistema'|'email_equipe'|None, motivo)."""
    if auto["publico"] == "equipe":
        return canal, ""
    tem_email = bool(alvo["email"]) and email_utils.email_configurado()
    tem_fone = bool(_numero_whats(alvo["fone"]))
    if canal == "email":
        if tem_email:
            return "email", ""
        return None, "Tutor sem e-mail" if not alvo["email"] else "E-mail da plataforma não configurado"
    if canal == "email_senao_whatsapp":
        if tem_email:
            return "email", ""
        return ("whatsapp_manual", "") if tem_fone else (None, "Tutor sem e-mail nem WhatsApp")
    if canal == "whatsapp_auto":
        if not tem_fone:
            return None, "Tutor sem WhatsApp"
        if whatsapp_auto_disponivel():
            return "whatsapp_auto", ""
        return "whatsapp_manual", "WhatsApp automático pausado: foi para a fila"
    # whatsapp_manual
    return ("whatsapp_manual", "") if tem_fone else (None, "Tutor sem WhatsApp")


def _ja_registrados(chave):
    """Chaves (target, ref_date) que NÃO devem ser processadas de novo."""
    rows = db._pg_fetchall(
        """select target_key, ref_date from public.automation_log
            where automation = %s and ref_date >= %s
              and not (status in ('erro', 'sem_contato') and attempts < %s)""",
        (chave, date.today() - timedelta(days=120), MAX_TENTATIVAS))
    return {(r["target_key"], r["ref_date"]) for r in rows}


def _reservar(auto, alvo, canal, assunto, texto, origem):
    """Reserva a chave única. Devolve o id da linha, ou None se outro processo já cuidou dela."""
    endpoint, args = alvo.get("link") or (None, {})
    row = db._pg_fetchone(
        """insert into public.automation_log
             (automation, target_key, ref_date, audience, channel, status, client_id, animal_id,
              recipient_name, recipient_contact, subject, message, link_endpoint, link_args, run_origin)
           values (%s, %s, %s, %s, %s, 'enviando', %s, %s, %s, %s, %s, %s, %s, %s, %s)
           on conflict (automation, target_key, ref_date) do update
              set attempts = public.automation_log.attempts + 1, status = 'enviando', channel = excluded.channel,
                  recipient_contact = excluded.recipient_contact, subject = excluded.subject,
                  message = excluded.message, error = null, run_origin = excluded.run_origin, updated_at = now()
            where public.automation_log.status in ('erro', 'sem_contato')
              and public.automation_log.attempts < %s
           returning id""",
        (auto["chave"], alvo["target_key"], alvo["ref_date"], auto["publico"], canal or "nenhum",
         alvo.get("client_id"), alvo.get("animal_id"), alvo.get("nome") or None, None, assunto, texto,
         endpoint, db.Json(args or {}), origem, MAX_TENTATIVAS))
    return str(row["id"]) if row else None


def _atualizar(log_id, **campos):
    sets = ", ".join(f"{k} = %s" for k in campos) + ", updated_at = now()"
    with db._pg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(f"update public.automation_log set {sets} where id = %s::uuid",
                        tuple(campos.values()) + (log_id,))
        conn.commit()


def _registrar_feed(auto, alvo, canal_rotulo, texto):
    if auto["publico"] == "equipe":
        atividades.registrar("automacao_alerta", texto[:300], detalhe=auto["nome"],
                             link=alvo.get("link"), origem="sistema")
    else:
        atividades.registrar(
            "automacao_enviada", f"{auto['nome']}: lembrete enviado para {alvo['nome'] or 'o tutor'}",
            detalhe=f"{alvo['vars'].get('pet', '')} · {canal_rotulo} · {texto[:160]}",
            id_cliente=alvo.get("client_id"), id_animal=alvo.get("animal_id"),
            link=alvo.get("link"), origem="sistema")


def _executar_envio(auto, alvo, canal_ef, assunto, texto, log_id, clinica):
    """Faz o envio de verdade e atualiza a linha do log. Devolve o status final."""
    agora_utc = datetime.now(timezone.utc)
    try:
        if canal_ef == "email":
            limpo, corpo = _corpo_email(texto, clinica)
            email_utils.enviar_email(alvo["email"], assunto, corpo, limpo)
            _atualizar(log_id, status="enviado", sent_at=agora_utc, sent_by="automático",
                       recipient_contact=alvo["email"])
            _registrar_feed(auto, alvo, "e-mail", texto)
            return "enviado"
        if canal_ef == "whatsapp_manual":
            link = link_whatsapp(alvo["fone"], texto)
            _atualizar(log_id, status="pendente", wa_link=link, recipient_contact=alvo["fone"])
            return "pendente"
        if canal_ef == "whatsapp_auto":
            _enviar_whatsapp_auto(_numero_whats(alvo["fone"]), texto)
            _atualizar(log_id, status="enviado", sent_at=agora_utc, sent_by="automático",
                       recipient_contact=alvo["fone"])
            _registrar_feed(auto, alvo, "WhatsApp", texto)
            return "enviado"
        if canal_ef in ("sistema", "email_equipe"):
            erro = None
            destino = (config.CLINICA.get("email") or "").strip()
            if canal_ef == "email_equipe":
                if destino and email_utils.email_configurado():
                    try:
                        limpo, corpo = _corpo_email(texto, clinica)
                        email_utils.enviar_email(destino, assunto, corpo, limpo)
                    except Exception as e:
                        log.exception("automacoes: e-mail da equipe falhou")
                        erro = f"Aviso no sistema ok; e-mail falhou: {e}"[:500]
                else:
                    erro = "Aviso no sistema ok; e-mail da clínica (CLINICA_EMAIL/SMTP) não configurado"
            _registrar_feed(auto, alvo, "", texto)
            _atualizar(log_id, status="enviado", sent_at=agora_utc, sent_by="automático", error=erro,
                       recipient_contact=destino if canal_ef == "email_equipe" else "Atividades")
            return "enviado"
        raise RuntimeError(f"Canal desconhecido: {canal_ef}")
    except Exception as e:
        log.exception("automacoes: falha ao enviar %s/%s", auto["chave"], alvo["target_key"])
        try:
            _atualizar(log_id, status="erro", error=str(e)[:500])
        except Exception:
            log.exception("automacoes: falha ao gravar erro")
        return "erro"


def rodar_automacoes(agora=None, simular=False, origem="manual", somente=None):
    """Roda todas as automações ligadas (ou só `somente`, lista de chaves).

    simular=True: não grava e não envia; mostra o que seria enviado (inclusive
    das automações desligadas, marcadas como tal) ignorando o horário.
    Devolve um resumo para a tela/JSON.
    """
    _init()
    agora = agora or agora_brt()
    cfg = carregar_config()
    clinica = _nome_clinica_seguro()
    tot = {"enviados": 0, "fila": 0, "erros": 0, "sem_contato": 0, "candidatos": 0, "adiados": 0}
    res = {"agora": agora, "simulado": simular, "origem": origem, "automacoes": [], "totais": tot}
    run_id = None
    if not simular:
        row = db._pg_fetchone("insert into public.automation_runs (origin) values (%s) returning id", (origem,))
        run_id = str(row["id"])
    restante = LIMITE_POR_EXECUCAO
    hhmm = agora.strftime("%H:%M")

    for auto in AUTOMACOES:
        chave = auto["chave"]
        if somente and chave not in somente:
            continue
        c = cfg[chave]
        item = {"chave": chave, "nome": auto["nome"], "icone": auto["icone"], "publico": auto["publico"],
                "ativo": c["ativo"], "canal": c["canal"], "motivo": "", "itens": []}
        res["automacoes"].append(item)
        ok, motivo = disponivel(auto)
        if not ok:
            item["motivo"] = motivo
            continue
        if not simular:
            if not c["ativo"]:
                item["motivo"] = "Desligada"
                continue
            if hhmm < c["hora"]:
                item["motivo"] = f"Começa às {c['hora']}"
                continue
            if auto["publico"] == "tutor" and hhmm >= HORA_LIMITE_TUTOR:
                item["motivo"] = f"Depois das {HORA_LIMITE_TUTOR} não enviamos para tutores"
                continue
        else:
            if not c["ativo"]:
                item["motivo"] = "Desligada (simulação mostra o que enviaria se estivesse ligada)"
            elif hhmm < c["hora"]:
                item["motivo"] = f"Hoje começa às {c['hora']}"
        try:
            alvos = COLETORES[chave](agora, c)
            ja = _ja_registrados(chave)
        except Exception as e:
            log.exception("automacoes: coletor %s falhou", chave)
            item["motivo"] = f"Erro ao buscar dados: {e}"[:300]
            tot["erros"] += 1
            continue
        for alvo in alvos:
            if (alvo["target_key"], alvo["ref_date"]) in ja:
                continue
            tot["candidatos"] += 1
            v = {"clinica": clinica, **alvo["vars"]}
            texto = preencher(c["texto"], v)
            assunto = preencher(c["assunto"], v)
            canal_ef, nota = _plano_canal(auto, c["canal"], alvo)
            prev = {"destino": alvo["nome"] or "—", "contato": "", "canal": canal_ef, "nota": nota,
                    "texto": texto, "assunto": assunto, "status": "", "ref": _br(alvo["ref_date"]),
                    "id_cliente": alvo.get("client_id") or ""}
            if canal_ef == "email":
                prev["contato"] = alvo["email"]
            elif canal_ef in ("whatsapp_manual", "whatsapp_auto"):
                prev["contato"] = alvo["fone"]
                prev["wa_link"] = link_whatsapp(alvo["fone"], texto)
            item["itens"].append(prev)
            if simular:
                prev["status"] = "simulado"
                continue
            # Envios que demoram (e-mail/WhatsApp automático) têm limite por rodada.
            if canal_ef in ("email", "whatsapp_auto", "email_equipe") and restante <= 0:
                prev["status"] = "adiado"
                tot["adiados"] += 1
                continue
            log_id = _reservar(auto, alvo, canal_ef, assunto, texto, origem)
            if not log_id:
                prev["status"] = "já feito"
                continue
            if canal_ef is None:
                _atualizar(log_id, status="sem_contato", error=nota)
                prev["status"] = "sem_contato"
                tot["sem_contato"] += 1
                continue
            if nota:
                _atualizar(log_id, error=nota)
            st = _executar_envio(auto, alvo, canal_ef, assunto, texto, log_id, clinica)
            prev["status"] = st
            if canal_ef in ("email", "whatsapp_auto", "email_equipe"):
                restante -= 1
            tot.update({"enviados": tot["enviados"] + (st == "enviado"), "fila": tot["fila"] + (st == "pendente"),
                        "erros": tot["erros"] + (st == "erro")})

    if run_id:
        resumo = {**tot, "por_automacao": {a["chave"]: len(a["itens"]) for a in res["automacoes"]}}
        with db._pg_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("update public.automation_runs set finished_at = now(), summary = %s where id = %s::uuid",
                            (db.Json(resumo), run_id))
            conn.commit()
        res["run_id"] = run_id
    return res


# ─── Fila do WhatsApp e histórico ────────────────────────────────────────────

def _brt_dt(dt):
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(BRT)


def _map_log(r):
    auto = POR_CHAVE.get(r["automation"]) or {"nome": r["automation"], "icone": "bi-gear", "publico": r["audience"]}
    rot, classe = STATUS_LOG.get(r["status"], (r["status"], "pill-gray"))
    criado = _brt_dt(r["created_at"])
    enviado = _brt_dt(r.get("sent_at"))
    return {
        "id": str(r["id"]), "automacao": r["automation"], "nome": auto["nome"], "icone": auto["icone"],
        "publico": r["audience"], "canal": r["channel"],
        "canal_rotulo": CANAIS.get(r["channel"], {}).get("curto", r["channel"]),
        "status": r["status"], "status_rotulo": rot, "status_classe": classe,
        "destino": r.get("recipient_name") or "", "contato": r.get("recipient_contact") or "",
        "assunto": r.get("subject") or "", "texto": r.get("message") or "", "wa_link": r.get("wa_link") or "",
        "erro": r.get("error") or "", "tentativas": r.get("attempts") or 1, "origem": r.get("run_origin") or "",
        "ref": _br(r["ref_date"]),
        "criado": criado.strftime("%d/%m/%Y %H:%M") if criado else "",
        "enviado": enviado.strftime("%d/%m/%Y %H:%M") if enviado else "", "enviado_por": r.get("sent_by") or "",
        "id_cliente": str(r["client_id"]) if r.get("client_id") else "",
        "animal": r.get("animal_name") or "",
    }


_SQL_LOG = """select l.*, an.name as animal_name from public.automation_log l
              left join public.animals an on an.id = l.animal_id """


def fila_whatsapp(dias=7):
    _init()
    rows = db._pg_fetchall(
        _SQL_LOG + "where l.status = 'pendente' and l.created_at >= now() - %s * interval '1 day' "
                   "order by l.ref_date, l.created_at", (dias,))
    return [_map_log(r) for r in rows]


def contar_fila(dias=7):
    try:
        _init()
        return db._pg_fetchone("select count(*) as n from public.automation_log where status = 'pendente' "
                               "and created_at >= now() - %s * interval '1 day'", (dias,))["n"]
    except Exception:
        return 0


def marcar_enviado_fila(log_id, usuario=""):
    """A equipe enviou pelo WhatsApp: marca como enviado e registra no feed. True se mudou algo."""
    _init()
    if not db._uuid_or_none(log_id):
        return False
    row = db._pg_fetchone(
        """update public.automation_log set status = 'enviado', sent_at = now(), sent_by = %s, updated_at = now()
            where id = %s::uuid and status = 'pendente' returning *""", ((usuario or "equipe")[:80], log_id))
    if not row:
        return False
    auto = POR_CHAVE.get(row["automation"]) or {"nome": row["automation"], "publico": "tutor"}
    pet = ""
    if row.get("animal_id"):
        a = db._pg_fetchone("select name from public.animals where id = %s", (row["animal_id"],))
        pet = ((a or {}).get("name") or "").title()
    atividades.registrar(
        "automacao_enviada", f"{auto['nome']}: lembrete enviado para {row.get('recipient_name') or 'o tutor'}",
        detalhe=f"{pet} · WhatsApp (por {usuario or 'equipe'}) · {(row.get('message') or '')[:160]}",
        id_cliente=row.get("client_id"), id_animal=row.get("animal_id"),
        link=(row["link_endpoint"], row.get("link_args") or {}) if row.get("link_endpoint") else None,
        origem="sistema")
    return True


def descartar_fila(log_id, usuario=""):
    _init()
    if not db._uuid_or_none(log_id):
        return False
    row = db._pg_fetchone(
        """update public.automation_log set status = 'descartado', sent_by = %s, updated_at = now()
            where id = %s::uuid and status = 'pendente' returning id""", ((usuario or "equipe")[:80], log_id))
    return bool(row)


def historico(automacao="", status="", limite=200):
    _init()
    where, params = [], []
    if automacao in POR_CHAVE:
        where.append("l.automation = %s")
        params.append(automacao)
    if status in STATUS_LOG:
        where.append("l.status = %s")
        params.append(status)
    sql = _SQL_LOG + (("where " + " and ".join(where)) if where else "") + " order by l.updated_at desc limit %s"
    return [_map_log(r) for r in db._pg_fetchall(sql, tuple(params) + (max(1, min(int(limite), 1000)),))]


def ultimas_execucoes(limite=5):
    _init()
    rows = db._pg_fetchall("select * from public.automation_runs order by started_at desc limit %s", (limite,))
    saida = []
    for r in rows:
        ini = _brt_dt(r["started_at"])
        saida.append({"origem": r["origin"], "quando": ini.strftime("%d/%m/%Y %H:%M") if ini else "",
                      "resumo": r.get("summary") or {}, "erro": r.get("error") or "",
                      "terminou": r.get("finished_at") is not None})
    return saida


def resumo_por_automacao():
    """Contagem de envios dos últimos 30 dias por automação (para os cards)."""
    _init()
    rows = db._pg_fetchall(
        """select automation, count(*) filter (where status = 'enviado') as enviados,
                  count(*) filter (where status = 'pendente') as fila,
                  count(*) filter (where status in ('erro', 'sem_contato')) as problemas,
                  max(updated_at) as ultimo
             from public.automation_log where created_at >= now() - interval '30 days' group by 1""")
    saida = {}
    for r in rows:
        u = _brt_dt(r["ultimo"])
        saida[r["automation"]] = {"enviados": r["enviados"], "fila": r["fila"], "problemas": r["problemas"],
                                  "ultimo": u.strftime("%d/%m %H:%M") if u else ""}
    return saida
