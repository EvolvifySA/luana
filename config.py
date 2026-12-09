"""
config.py — Configuração central, carregada do arquivo .env.

Nenhuma credencial fica hardcoded aqui. Copie .env.example para .env
e preencha com seus valores.
"""

import os

# Carrega o .env, se python-dotenv estiver instalado
# ENV_FILE=.env.teste (opcional) carrega primeiro um arquivo de outra clínica: o que estiver
# nele vale, e o resto vem do .env normal. Assim a mesma pasta roda mais de uma clínica,
# cada uma com o próprio banco, nome e plano (ex.: a Clínica Atrator Teste na porta 5002).
_ENV_EXTRA = os.environ.get("ENV_FILE", "").strip()
if _ENV_EXTRA and not os.path.isabs(_ENV_EXTRA):
    _ENV_EXTRA = os.path.join(os.path.dirname(os.path.abspath(__file__)), _ENV_EXTRA)


def _ler_env_manual(caminho):
    if os.path.exists(caminho):
        with open(caminho, encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if _line and not _line.startswith("#") and "=" in _line:
                    _k, _v = _line.split("=", 1)
                    os.environ.setdefault(_k.strip(), _v.strip())


try:
    from dotenv import load_dotenv
    if _ENV_EXTRA:
        load_dotenv(_ENV_EXTRA)
    load_dotenv()
except ImportError:
    if _ENV_EXTRA:
        _ler_env_manual(_ENV_EXTRA)
    # Fallback: lê o .env manualmente (sem dependência externa)
    _env_path = os.path.join(os.path.dirname(__file__), ".env")
    if os.path.exists(_env_path):
        with open(_env_path, encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if _line and not _line.startswith("#") and "=" in _line:
                    _k, _v = _line.split("=", 1)
                    os.environ.setdefault(_k.strip(), _v.strip())


def _get(chave, padrao=""):
    return os.environ.get(chave, padrao)


# Fuso horário da clínica (padrão Brasília). Vale para o Python (date.today(), datetime.now())
# e para a sessão do banco. Na VPS o sistema roda em UTC, então isto é necessário.
FUSO = _get("FUSO", "America/Sao_Paulo")
import time as _time
if hasattr(_time, "tzset"):
    # Linux/VPS. No Windows não: lá o relógio já é o local e um TZ="America/..." faz o
    # Windows achar que está em UTC (o "hoje" virava o dia seguinte depois das 21h).
    os.environ["TZ"] = FUSO
    _time.tzset()


# ─── NuvemVet (scrapers) ──────────────────────────────────────
EMAIL     = _get("NUVEMVET_EMAIL")
SENHA     = _get("NUVEMVET_SENHA")
BASE_URL  = _get("NUVEMVET_BASE_URL", "https://sistema.nuvemvet.com")
LOGIN_URL = _get("NUVEMVET_LOGIN_URL", "https://www.nuvemvet.com/entrar")

# ─── Dados ────────────────────────────────────────────────────
OUTPUT_DIR = _get("DATA_DIR", "dados_exportados")

# ─── Scraper ──────────────────────────────────────────────────
DELAY = float(_get("SCRAPER_DELAY", "0.8"))
LIMIT = int(_get("SCRAPER_LIMIT", "500"))

# ─── Web app (Evolvify) ───────────────────────────────────────
SECRET_KEY = _get("SECRET_KEY", "dev-secret-trocar")
# Nome do cookie de sessão: cada clínica no mesmo endereço precisa de um diferente,
# senão entrar numa (ex.: localhost:5002) derruba o login da outra (localhost:5001).
SESSAO_COOKIE = _get("SESSAO_COOKIE", "session")
# Módulos contratados (planos). Ligue com 1 no .env de cada clínica.
MODULO_HOTEL = _get("MODULO_HOTEL", "0") == "1"

# Depois de quantas horas o login da equipe expira e pede a senha de novo.
SESSAO_EQUIPE_HORAS = float(_get("SESSAO_EQUIPE_HORAS", "10"))
FLASK_PORT = int(_get("FLASK_PORT", "5001"))
DATABASE_URL = _get("DATABASE_URL", "")
# Máximo de conexões no pool por processo (gunicorn worker). Como cada
# requisição usa 1 conexão e há ~4 threads/worker, 8 cobre com folga.
PG_POOL_MAX = int(_get("PG_POOL_MAX", "8"))
SUPABASE_URL = _get("SUPABASE_URL", "")
SUPABASE_SERVICE_ROLE_KEY = _get("SUPABASE_SERVICE_ROLE_KEY", "")
SUPABASE_STORAGE_BUCKET = _get("SUPABASE_STORAGE_BUCKET", "")
DEFAULT_ADMIN_EMAIL = _get("DEFAULT_ADMIN_EMAIL", "")

# ─── E-mail transacional (SMTP — caixa da Hostinger) ──────────
# Usado pelo Portal do Tutor para mandar o código de acesso. O remetente é da
# plataforma, não da clínica — o nome da clínica vai no texto.
SMTP_HOST = _get("SMTP_HOST", "smtp.hostinger.com")
SMTP_PORT = int(_get("SMTP_PORT", "465"))      # 465 = SSL; 587 = STARTTLS
SMTP_USUARIO = _get("SMTP_USUARIO", "")         # o e-mail completo da caixa
SMTP_SENHA = _get("SMTP_SENHA", "")
EMAIL_REMETENTE_NOME = _get("EMAIL_REMETENTE_NOME", "Evolvify")

# ─── Avisos automáticos no WhatsApp (uazapi) ──────────────────
# Quando configurado, a clínica recebe no WhatsApp um aviso a cada
# pré-cadastro respondido ou consulta pedida pelo portal.
UAZAPI_URL = _get("UAZAPI_URL", "")          # ex.: https://suaempresa.uazapi.com
UAZAPI_TOKEN = _get("UAZAPI_TOKEN", "")      # token da instância que envia
WHATSAPP_AVISOS = _get("WHATSAPP_AVISOS", "")  # número que recebe; vazio = CLINICA_TEL

# ─── Módulos do upgrade ───────────────────────────────────────
# Acesso Pet (pet shop: estoque, medicações, shampoos, banho e tosa).
# Desligado: o item aparece no menu com cadeado e leva à tela de upgrade.
# Ligado (MODULO_PETSHOP=1 no .env): a clínica usa o módulo normalmente.
MODULO_PETSHOP = _get("MODULO_PETSHOP", "0").strip().lower() in ("1", "true", "sim", "on")

APP_NOME  = "Sistema Vet"
APP_MARCA = _get("PLATAFORMA_NOME", "AtraVet")   # marca da plataforma (login, rodapé do portal)

CLINICA = {
    "nome":     _get("CLINICA_NOME", "Luana Feitosa — Atendimento Domiciliar"),
    "tel1":     _get("CLINICA_TEL", ""),
    "tel2":     "",
    "email":    _get("CLINICA_EMAIL", ""),
    "cidade":   _get("CLINICA_CIDADE", ""),
    "estado":   _get("CLINICA_ESTADO", "PB"),
    "endereco": _get("CLINICA_ENDERECO", ""),
    "cep":      "",
    "cnpj":     "",
}
