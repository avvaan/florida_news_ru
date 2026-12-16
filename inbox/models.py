"""Почтовый ящик редакции (например, info@tutflorida.com): настройки SMTP/IMAP хранятся в базе.

Их заполняют в админке («Почта» → «Настройки почты»), без доступа к серверу. Пароль хранится
зашифрованным ключом от DJANGO_SECRET_KEY: копия базы без ключа пароль не выдаёт.
"""

from __future__ import annotations

import base64
import hashlib

from django.conf import settings
from django.db import models


def _fernet():
    from cryptography.fernet import Fernet

    key = hashlib.sha256(b"inbox-mail-password:" + settings.SECRET_KEY.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode() if value else ""


def decrypt(token: str) -> str:
    """Пустая строка, если пароля нет или ключ сайта сменился (тогда пароль вводят заново)."""
    if not token:
        return ""
    from cryptography.fernet import InvalidToken

    try:
        return _fernet().decrypt(token.encode()).decode()
    except (InvalidToken, ValueError):
        return ""


class Security(models.TextChoices):
    STARTTLS = "starttls", "STARTTLS (порт 587)"
    SSL = "ssl", "SSL/TLS (порт 465)"
    NONE = "none", "Без шифрования"


class MailSettings(models.Model):
    """Единственная запись: ящик, через который сайт отправляет письма и который читают в админке."""

    enabled = models.BooleanField(
        "включено", default=True,
        help_text="Выключите, чтобы сайт не пользовался этим ящиком: ни почта в админке, ни приглашения бизнесам",
    )
    address = models.EmailField("адрес ящика", blank=True, help_text="Например, info@tutflorida.com — он же логин")
    from_name = models.CharField("имя отправителя", max_length=80, default="TutFlorida")
    password_encrypted = models.TextField("пароль (зашифрован)", blank=True, editable=False)
    smtp_host = models.CharField("SMTP-сервер", max_length=200, default="smtppro.zoho.com")
    smtp_port = models.PositiveIntegerField("SMTP-порт", default=587)
    smtp_security = models.CharField("SMTP-шифрование", max_length=10, choices=Security.choices,
                                     default=Security.STARTTLS)
    imap_host = models.CharField("IMAP-сервер", max_length=200, default="imappro.zoho.com", blank=True,
                                 help_text="Для чтения писем в админке. Пусто — только отправка")
    imap_port = models.PositiveIntegerField("IMAP-порт (SSL)", default=993)
    signature = models.TextField("подпись", blank=True, default="—\nTutFlorida — русские новости Флориды\n"
                                 "https://tutflorida.com",
                                 help_text="Добавляется в конец писем, написанных в админке")
    save_sent_copy = models.BooleanField(
        "класть копию в «Отправленные»", default=False,
        help_text="Включите, если письма, отправленные из админки, не появляются в «Отправленных» "
        "(Zoho и Gmail обычно кладут их туда сами)",
    )
    last_check_at = models.DateTimeField("последняя проверка", null=True, blank=True, editable=False)
    last_check_ok = models.BooleanField("проверка прошла", default=False, editable=False)
    last_check_message = models.TextField("результат проверки", blank=True, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "настройки почты"
        verbose_name_plural = "настройки почты"
        permissions = [("use_mailbox", "Читать и отправлять письма ящика редакции")]

    def __str__(self):
        return self.address or "Почта не настроена"

    @classmethod
    def load(cls) -> MailSettings:
        obj = cls.objects.order_by("pk").first()
        return obj or cls()

    @property
    def password(self) -> str:
        return decrypt(self.password_encrypted)

    @password.setter
    def password(self, value: str) -> None:
        self.password_encrypted = encrypt(value)

    @property
    def has_password(self) -> bool:
        return bool(self.password_encrypted)

    @property
    def can_send(self) -> bool:
        return bool(self.enabled and self.address and self.smtp_host and self.password)

    @property
    def can_read(self) -> bool:
        return bool(self.enabled and self.address and self.imap_host and self.password)

    @property
    def from_header(self) -> str:
        from email.utils import formataddr

        return formataddr((self.from_name, self.address)) if self.from_name else self.address


class Letter(MailSettings):
    """Пункт «Письма» в меню админки: ведёт в почтовый клиент."""

    class Meta:
        proxy = True
        verbose_name = "письма"
        verbose_name_plural = "письма"
