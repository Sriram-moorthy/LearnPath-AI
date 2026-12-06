"""Email sending interface and SMTP implementation."""

from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage

from backend.core.config import get_settings


@dataclass(frozen=True)
class EmailMessageData:
    to_email: str
    subject: str
    body: str


class EmailSender:
    def send(self, message: EmailMessageData) -> None:
        raise NotImplementedError


class SMTPEmailSender(EmailSender):
    def send(self, message: EmailMessageData) -> None:
        settings = get_settings()
        if not settings.smtp_host or not settings.smtp_from:
            raise RuntimeError("SMTP is not configured")

        email = EmailMessage()
        email["From"] = settings.smtp_from
        email["To"] = message.to_email
        email["Subject"] = message.subject
        email.set_content(message.body)

        try:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as smtp:
                smtp.ehlo()
                if settings.smtp_use_tls:
                    smtp.starttls(context=ssl.create_default_context())
                    smtp.ehlo()  # re-identify under the new TLS session (required by Gmail)
                if settings.smtp_username:
                    smtp.login(settings.smtp_username, settings.smtp_password or "")
                smtp.send_message(email)
        except smtplib.SMTPAuthenticationError as exc:
            raise RuntimeError(
                f"SMTP authentication failed ({exc.smtp_code}): check SMTP_USERNAME and SMTP_PASSWORD"
            ) from exc


class FakeEmailSender(EmailSender):
    def __init__(self) -> None:
        self.messages: list[EmailMessageData] = []
        self.should_fail = False
        self.error_message = "SMTP failure"

    def send(self, message: EmailMessageData) -> None:
        if self.should_fail:
            raise RuntimeError(self.error_message)
        self.messages.append(message)
