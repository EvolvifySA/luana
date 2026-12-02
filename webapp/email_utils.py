"""
webapp/email_utils.py — Envio de e-mail transacional por SMTP (caixa da Hostinger).

Um único remetente da plataforma para todas as clínicas; o nome da clínica
vai no assunto/corpo.
"""

import html
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

import config

log = logging.getLogger(__name__)


def email_configurado():
    return bool(config.SMTP_USUARIO and config.SMTP_SENHA)


def enviar_email(para, assunto, html_corpo, texto):
    """Envia um e-mail (texto + HTML). Levanta exceção se o SMTP recusar."""
    msg = EmailMessage()
    msg["Subject"] = assunto
    msg["From"] = formataddr((config.EMAIL_REMETENTE_NOME, config.SMTP_USUARIO))
    msg["To"] = para
    msg["Message-ID"] = make_msgid(domain=config.SMTP_USUARIO.rsplit("@", 1)[-1])
    msg.set_content(texto)
    msg.add_alternative(html_corpo, subtype="html")

    contexto = ssl.create_default_context()
    if config.SMTP_PORT == 465:
        smtp = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, context=contexto, timeout=20)
    else:
        smtp = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=20)
        smtp.starttls(context=contexto)
    with smtp:
        smtp.login(config.SMTP_USUARIO, config.SMTP_SENHA)
        smtp.send_message(msg)


def enviar_codigo_portal(para, codigo):
    """Manda o código de acesso do Portal do Tutor.

    Sem SMTP configurado (ambiente local), só registra o código no log do
    servidor, para dar para testar o login sem enviar e-mail de verdade.
    """
    from .aparencia import nome_clinica
    clinica = nome_clinica()
    if not email_configurado():
        log.warning("[PORTAL] SMTP não configurado — código para %s: %s", para, codigo)
        return

    assunto = f"{codigo} é seu código de acesso — {clinica}"
    texto = (
        f"Seu código de acesso ao portal do tutor de {clinica} é: {codigo}\n\n"
        "Ele vale por 10 minutos. Se não foi você que pediu, ignore este e-mail."
    )
    c = html.escape(clinica)
    corpo = f"""\
<div style="font-family:Segoe UI,Arial,sans-serif;max-width:460px;margin:0 auto;padding:24px;color:#1e293b">
  <p style="margin:0 0 4px;color:#64748b;font-size:13px">{c}</p>
  <h1 style="margin:0 0 16px;font-size:20px">Seu código de acesso</h1>
  <div style="font-size:34px;font-weight:700;letter-spacing:8px;background:#eef2f7;border-radius:12px;
              padding:16px;text-align:center">{codigo}</div>
  <p style="font-size:14px;color:#475569;margin:16px 0 0">
    Digite esse código no portal para ver as vacinas e o histórico do seu pet.
    Ele vale por <b>10 minutos</b>.</p>
  <p style="font-size:12px;color:#94a3b8;margin:24px 0 0">
    Se não foi você que pediu, pode ignorar este e-mail.</p>
</div>"""
    enviar_email(para, assunto, corpo, texto)
