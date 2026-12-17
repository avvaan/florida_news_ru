"""Защита формы рассылки от ботов, которые вписывают чужие адреса (16 декабря 2026 — около ста за сутки).

Те боты брали форму из HTML и отправляли её напрямую, не выполняя скрипты страницы, с десятков IP — поэтому
ни поле-ловушка, ни лимит с одного адреса их не остановили. Теперь нужны:

1. Одноразовый ключ: его запрашивает static/js/newsletter.js, когда читатель берётся за форму. В HTML ключа нет.
   Принимаем ключ один раз, не раньше чем через MIN_SECONDS и не позже чем через MAX_SECONDS.
2. Браузер, а не робот: User-Agent проверяем так же, как в статистике.
3. Общий предел писем-подтверждений в сутки: если защиту обойдут, сайт не разошлёт сотни писем на чужие адреса.
   Через тот же почтовый сервис уходят коды входа, и жалобы на спам закрыли бы и их.

Внешних сервисов (капчи) нет. Бота с настоящим браузером это замедлит, но не остановит — для него предел писем."""

from __future__ import annotations

import logging
import secrets
import time

from django.core import signing
from django.core.cache import cache
from django.utils import timezone

from stats.tracking import bot_reason

log = logging.getLogger(__name__)

SALT = "newsletter.key"
MIN_SECONDS = 2  # newsletter.js сам выжидает это время, читатель задержки почти не замечает
MAX_SECONDS = 2 * 3600
LETTERS_PER_DAY = 60


def make_key(now: float | None = None) -> str:
    return signing.dumps({"n": secrets.token_urlsafe(12), "t": now if now is not None else time.time()}, salt=SALT)


def refusal(request, key: str) -> str:
    """Почему форму не принимаем, или "" — всё в порядке. Годный ключ при этом гасится."""
    if reason := bot_reason(request.META.get("HTTP_USER_AGENT", "")):
        return reason
    if not key:
        return "нет ключа"
    try:
        data = signing.loads(key, salt=SALT)
        nonce, age = data["n"], time.time() - data["t"]
    except (signing.BadSignature, KeyError, TypeError):
        return "поддельный ключ"
    if age < MIN_SECONDS:
        return "слишком быстро"
    if age > MAX_SECONDS:
        return "ключ устарел"
    if not cache.add(f"newsletter-key:{nonce}", 1, MAX_SECONDS):
        return "ключ уже использован"
    return ""


def _counter() -> str:
    return f"newsletter-letters:{timezone.localdate():%Y-%m-%d}"


def letters_left() -> bool:
    if cache.get(_counter(), 0) < LETTERS_PER_DAY:
        return True
    log.error("newsletter: предел %s писем-подтверждений за сутки исчерпан — форму, похоже, атакуют", LETTERS_PER_DAY)
    return False


def count_letter() -> None:
    cache.add(_counter(), 0, 2 * 24 * 3600)
    cache.incr(_counter())
