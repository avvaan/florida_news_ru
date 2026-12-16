"""Почтовый backend сайта: SMTP из настроек в админке, иначе из окружения (EMAIL_HOST), иначе консоль."""

from __future__ import annotations

from django.conf import settings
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


class EmailBackend:
    """Выбирает настоящий backend при каждом соединении: смена настроек в админке действует без перезапуска."""

    def __init__(self, fail_silently=False, **kwargs):
        self.fail_silently = fail_silently
        self.kwargs = kwargs
        self.ms = None
        try:
            ms = conf.mail_settings()
            self.ms = ms if ms.can_send else None
        except Exception:  # noqa: BLE001 — нет таблицы (до миграций): работаем по окружению
            self.ms = None
        if self.ms:
            self.inner = smtp_for(self.ms, fail_silently=fail_silently, **kwargs)
        elif settings.EMAIL_HOST:
            self.inner = SMTPBackend(fail_silently=fail_silently, **kwargs)
        else:
            self.inner = ConsoleBackend(fail_silently=fail_silently, **kwargs)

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
