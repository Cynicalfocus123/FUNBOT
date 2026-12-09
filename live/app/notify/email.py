"""Notification email delivery through the standard-library ``smtplib``.

Blocking SMTP work is pushed onto a worker thread with
``asyncio.to_thread`` so one slow relay can never stall the event loop. An
empty ``SMM_SMTP_HOST`` is not an error condition: the outbox row is simply
marked ``failed`` with "smtp not configured".
"""

from __future__ import annotations

import asyncio
import smtplib
from email.message import EmailMessage
from typing import Any, Mapping

from ..config import Settings
from .errors import DeliveryError, PermanentDeliveryError
from .templates import render

#: Give up on a relay that does not answer in this many seconds.
SMTP_TIMEOUT_SECONDS = 20.0


def build_message(
    settings: Settings,
    *,
    recipient: str,
    subject: str,
    text_body: str,
    html_body: str,
) -> EmailMessage:
    """Construct the MIME message (plain text plus an HTML alternative)."""
    message = EmailMessage()
    sender = settings.smtp_from or settings.smtp_user or "no-reply@localhost"
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")
    return message


def _send_sync(settings: Settings, message: EmailMessage) -> None:
    try:
        with smtplib.SMTP(
            settings.smtp_host, settings.smtp_port, timeout=SMTP_TIMEOUT_SECONDS
        ) as smtp:
            smtp.ehlo()
            if settings.smtp_starttls:
                smtp.starttls()
                smtp.ehlo()
            if settings.smtp_user:
                smtp.login(settings.smtp_user, settings.smtp_password)
            smtp.send_message(message)
    except smtplib.SMTPRecipientsRefused as exc:
        raise PermanentDeliveryError(f"recipient refused: {exc}") from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise DeliveryError(f"smtp delivery failed: {exc}") from exc


async def send(
    settings: Settings,
    recipient: str,
    event: str,
    payload: Mapping[str, Any],
) -> None:
    """Render and send one notification email.

    Raises :class:`PermanentDeliveryError` when SMTP is not configured and
    :class:`DeliveryError` for transient relay problems.
    """
    if not settings.smtp_host:
        raise PermanentDeliveryError("smtp not configured")
    subject, text_body, html_body = render(event, payload)
    message = build_message(
        settings,
        recipient=recipient,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )
    await asyncio.to_thread(_send_sync, settings, message)
