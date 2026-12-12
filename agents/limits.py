"""Лимиты частоты для входов ИИ-агентов: по обезличенному адресу, счётчики в общем кэше (база, см. CACHES).

Адрес берём из CF-Connecting-IP: сайт стоит за Cloudflare Tunnel, и этот заголовок Cloudflare ставит сам.
Первый адрес из X-Forwarded-For клиент может подставить любой, поэтому он — только запасной вариант
для локального запуска без Cloudflare.
"""

from __future__ import annotations

import hashlib
import hmac

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone


def client_ip(request) -> str:
    return (request.META.get("HTTP_CF_CONNECTING_IP")
            or request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip()
            or request.META.get("REMOTE_ADDR", ""))


def ip_hash(request) -> str:
    return hmac.new(settings.SECRET_KEY.encode(), f"agents:{client_ip(request)}".encode(),
                    hashlib.sha256).hexdigest()[:32]


def over_limit(request, scope: str, limit: int, window: int = 60) -> bool:
    """True, если с этого адреса больше limit обращений к scope за окно window секунд.

    Окно фиксированное (номер минуты, часа, суток). Счётчик в кэше живёт чуть дольше окна.
    """
    slot = int(timezone.now().timestamp() // window)
    key = f"agents:rate:{scope}:{ip_hash(request)}:{window}:{slot}"
    if cache.add(key, 1, timeout=window + 30):
        return limit < 1
    try:
        return cache.incr(key) > limit
    except ValueError:  # ключ успел истечь между add и incr
        cache.add(key, 1, timeout=window + 30)
        return False
