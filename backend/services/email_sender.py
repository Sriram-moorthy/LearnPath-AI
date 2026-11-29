"""Email sending interface and SMTP implementation."""

from __future__ import annotations

import smtplib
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

        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as smtp:
            if settings.smtp_use_tls:
                smtp.starttls()
            if settings.smtp_username:
                smtp.login(settings.smtp_username, settings.smtp_password or "")
            smtp.send_message(email)


class FakeEmailSender(EmailSender):
    def __init__(self) -> None:
        self.messages: list[EmailMessageData] = []
        self.should_fail = False
        self.error_message = "SMTP failure"

    def send(self, message: EmailMessageData) -> None:
        if self.should_fail:
            raise RuntimeError(self.error_message)
        self.messages.append(message)
