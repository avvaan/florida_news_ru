"""Два пути отправки.

EmailBackend — письма сайта (коды входа, приглашения, ответы специалистов, подписка): сервис из окружения
(EMAIL_HOST, например Resend), без него — ящик из админки, иначе консоль.
MailboxBackend — письма от лица редакции (почта в админке, приглашения бизнесам): только ящик из админки.
Через сервис их слать нельзя: правила таких сервисов запрещают писать тем, кто не подписывался.
"""

from __future__ import annotations

from django.conf import settings
from django.core.mail import get_connection
from django.core.mail.backends.console import EmailBackend as ConsoleBackend
from django.core.mail.backends.smtp import EmailBackend as SMTPBackend

from . import conf


def smtp_for(ms, **kwargs) -> SMTPBackend:
    # send_mail() всегда передаёт username и password, обычно None: входим в ящик из настроек.
    kwargs.pop("username", None)
    kwargs.pop("password", None)
    return SMTPBackend(
        host=ms.smtp_host, port=ms.smtp_port, username=ms.address, password=ms.password,
        use_tls=ms.smtp_security == "starttls", use_ssl=ms.smtp_security == "ssl",
        timeout=settings.EMAIL_TIMEOUT, **kwargs,
    )


def mailbox_connection(**kwargs):
    """Соединение для писем от лица редакции: через ящик, а не через сервис для писем сайта."""
    return get_connection(settings.MAILBOX_EMAIL_BACKEND, **kwargs)


class MailboxBackend:
    """Выбирает настоящий backend при каждом соединении: смена настроек в админке действует без перезапуска."""

    def __init__(self, fail_silently=False, **kwargs):
        self.fail_silently = fail_silently
        self.kwargs = kwargs
        self.ms = None
        self.inner = self.choose()

    def choose(self):
        try:
            ms = conf.mail_settings()
            self.ms = ms if ms.can_send else None
        except Exception:  # noqa: BLE001 — нет таблицы (до миграций)
            self.ms = None
        if self.ms:
            return smtp_for(self.ms, fail_silently=self.fail_silently, **self.kwargs)
        return ConsoleBackend(fail_silently=self.fail_silently, **self.kwargs)

    def open(self):
        return self.inner.open()

    def close(self):
        return self.inner.close()

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    def send_messages(self, messages):
        if self.ms:
            for msg in messages:
                # Zoho и большинство серверов не пропускают письмо «от» чужого адреса.
                if not msg.from_email or msg.from_email == settings.DEFAULT_FROM_EMAIL:
                    msg.from_email = self.ms.from_header
        return self.inner.send_messages(messages)


class EmailBackend(MailboxBackend):
    def choose(self):
        if settings.EMAIL_HOST:
            return SMTPBackend(fail_silently=self.fail_silently, **self.kwargs)
        return super().choose()
