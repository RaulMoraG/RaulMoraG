"""Envío del informe por SMTP (multipart texto + HTML) con credenciales SOLO en variables de entorno.

Variables: SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, MAIL_FROM, MAIL_TO, SMTP_STARTTLS.
Si faltan o el envío falla, NO se rompe el pipeline: el informe se guarda en out/informe-AAAA-MM-DD.{html,md}.
"""
from __future__ import annotations

import logging
import smtplib
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path
from typing import Callable, Mapping, Optional

from tracker.report import Report

LOG = logging.getLogger("tracker.mailer")
TRUE_WORDS = ("1", "true", "yes", "si", "sí", "on")


@dataclass
class MailSettings:
    """Ajustes SMTP leídos del entorno."""

    host: str
    port: int
    user: str
    password: str
    sender: str
    recipients: list[str]
    starttls: bool = True


@dataclass
class DeliveryResult:
    """Qué pasó con la entrega del informe."""

    sent: bool = False
    saved_paths: list[str] = field(default_factory=list)
    error: str = ""


def missing_settings(env: Mapping[str, str]) -> list[str]:
    """Variables imprescindibles que faltan (SMTP_HOST y MAIL_TO)."""
    return [name for name in ("SMTP_HOST", "MAIL_TO") if not env.get(name)]


def settings_from_env(env: Mapping[str, str]) -> Optional[MailSettings]:
    """Ajustes SMTP desde el entorno, o None si faltan los imprescindibles."""
    if missing_settings(env):
        return None
    recipients = [r.strip() for r in env["MAIL_TO"].replace(";", ",").split(",") if r.strip()]
    user = env.get("SMTP_USER", "")
    return MailSettings(host=env["SMTP_HOST"], port=int(env.get("SMTP_PORT") or 587), user=user,
                        password=env.get("SMTP_PASSWORD", ""), sender=env.get("MAIL_FROM") or user or "macbook-tracker@localhost",
                        recipients=recipients, starttls=env.get("SMTP_STARTTLS", "1").strip().lower() in TRUE_WORDS)


def build_message(report: Report, settings: MailSettings) -> EmailMessage:
    """Mensaje multipart/alternative: texto (Markdown) + HTML."""
    message = EmailMessage()
    message["Subject"], message["From"], message["To"] = report.subject, settings.sender, ", ".join(settings.recipients)
    message.set_content(report.markdown)
    message.add_alternative(report.html, subtype="html")
    return message


def send_message(message: EmailMessage, settings: MailSettings, smtp_factory: Callable[..., smtplib.SMTP] = smtplib.SMTP) -> None:
    """Conecta, autentica (si hay usuario) y envía. Lanza la excepción de smtplib si algo falla."""
    if settings.port == 465:
        client = smtplib.SMTP_SSL(settings.host, settings.port, timeout=30)
    else:
        client = smtp_factory(settings.host, settings.port, timeout=30)
    with client:
        if settings.port != 465 and settings.starttls:
            client.starttls()
        if settings.user:
            client.login(settings.user, settings.password)
        client.send_message(message)


def save_report(report: Report, out_dir: str) -> list[str]:
    """Guarda el informe como out/informe-AAAA-MM-DD.html y .md."""
    folder = Path(out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for suffix, content in (("html", report.html), ("md", report.markdown)):
        path = folder / ("informe-%s.%s" % (report.run_date, suffix))
        path.write_text(content, encoding="utf-8")
        paths.append(str(path))
    return paths


def deliver(report: Report, env: Mapping[str, str], out_dir: str, send: bool = True,
            smtp_factory: Callable[..., smtplib.SMTP] = smtplib.SMTP) -> DeliveryResult:
    """Guarda el informe y, si hay credenciales y `send`, lo envía. Nunca lanza: devuelve el error en el resultado."""
    result = DeliveryResult(saved_paths=save_report(report, out_dir))
    if not send:
        return result
    settings = settings_from_env(env)
    if settings is None:
        result.error = "faltan variables de entorno SMTP (%s): informe guardado, no enviado" % ", ".join(missing_settings(env))
        LOG.warning(result.error)
        return result
    try:
        send_message(build_message(report, settings), settings, smtp_factory)
        result.sent = True
        LOG.info("informe enviado a %s", ", ".join(settings.recipients))
    except Exception as exc:  # smtplib, red, autenticación...
        result.error = "fallo al enviar el correo (%s: %s): informe guardado en %s" % (type(exc).__name__, exc, result.saved_paths[0])
        LOG.error(result.error)
    return result
