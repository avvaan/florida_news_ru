"""Готова ли почта: настройки из админки или EMAIL_HOST из окружения. Кэш в процессе на 30 секунд."""

from __future__ import annotations

import time

from django.conf import settings

TTL = 30
_cached: tuple[float, object] | None = None


def mail_settings():
    """Настройки из базы (кэш на TTL секунд: проверка на каждой странице входа без лишнего запроса)."""
    global _cached
    now = time.monotonic()
    if _cached is None or now - _cached[0] > TTL:
        from .models import MailSettings

        _cached = (now, MailSettings.load())
    return _cached[1]


def forget() -> None:
    global _cached
    _cached = None


def email_ready() -> bool:
    """Можно ли отправить читателю письмо с кодом входа."""
    if settings.EMAIL_CONFIGURED:
        return True
    try:
        return mail_settings().can_send
    except Exception:  # noqa: BLE001 — до миграций таблицы нет; вход просто остаётся закрытым
        return False
