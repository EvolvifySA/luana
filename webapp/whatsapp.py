"""
webapp/whatsapp.py — Links e avisos de WhatsApp da clínica.

  * link_clinica(texto): abre o WhatsApp da clínica com a mensagem pronta
    (o próprio tutor envia, então chega no WhatsApp da Luana).
  * avisar_clinica(texto): aviso automático para o WhatsApp da clínica,
    enviado pelo número da plataforma via uazapi. Só funciona com
    UAZAPI_URL e UAZAPI_TOKEN no .env; sem isso, não faz nada.
"""

import logging
import re
import threading
from urllib.parse import quote

import requests

import config

log = logging.getLogger(__name__)


def _numero(fone):
    d = re.sub(r"\D", "", fone or "")
    if len(d) in (10, 11):
        d = "55" + d
    return d if len(d) >= 12 else ""


def numero_clinica():
    return _numero(config.WHATSAPP_AVISOS or config.CLINICA.get("tel1"))


def link_clinica(texto):
    n = _numero(config.CLINICA.get("tel1"))
    return f"https://wa.me/{n}?text={quote(texto)}" if n else ""


def avisos_configurados():
    return bool(config.UAZAPI_URL and config.UAZAPI_TOKEN and numero_clinica())


def avisar_clinica(texto, assunto="Novo aviso do portal"):
    """Avisa a clínica de um pedido do tutor: e-mail (se o SMTP estiver
    configurado) e WhatsApp automático (se a uazapi estiver configurada).
    Tudo em segundo plano para não travar a tela do tutor."""
    _avisar_por_email(texto, assunto)
    if not avisos_configurados():
        return False

    def enviar():
        try:
            resp = requests.post(
                config.UAZAPI_URL.rstrip("/") + "/send/text",
                headers={"token": config.UAZAPI_TOKEN},
                json={"number": numero_clinica(), "text": texto},
                timeout=15,
            )
            if resp.status_code >= 300:
                log.warning("aviso WhatsApp recusado (%s): %s", resp.status_code, resp.text[:200])
        except Exception:
            log.exception("falha ao enviar aviso de WhatsApp")

    threading.Thread(target=enviar, daemon=True).start()
    return True


def _avisar_por_email(texto, assunto):
    destino = (config.CLINICA.get("email") or "").strip()
    from .email_utils import email_configurado, enviar_email
    if not destino or not email_configurado():
        return

    def enviar():
        import html
        limpo = texto.replace("*", "")
        corpo = ("<div style=\"font-family:Segoe UI,Arial,sans-serif;font-size:15px;color:#1e293b;line-height:1.5\">"
                 + html.escape(limpo).replace("\n", "<br>") + "</div>")
        try:
            enviar_email(destino, assunto, corpo, limpo)
        except Exception:
            log.exception("falha ao enviar aviso por e-mail")

    threading.Thread(target=enviar, daemon=True).start()
