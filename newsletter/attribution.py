"""Откуда пришёл подписчик: источник входа, рекламная кампания, первая страница и страница с формой.

Своих cookie у рассылки нет. Берём то же, чем пользуется статистика (stats): форма передаёт случайный код
браузера из localStorage, по нему находим сегодняшние просмотры этого читателя и берём первый вход на сайт.
Сам код не храним — как и статистика, только его хэш на один день. Если просмотров не нашлось (скрипт
статистики заблокирован), источник берём из адреса страницы с формой: метки utm_… в нём сохраняются."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from django.utils import timezone

from stats.models import Hit
from stats.tracking import normalize_source, own_hosts, visitor_code

FIELDS = ("source", "utm_source", "utm_medium", "utm_campaign", "entry_page", "form_page")


def form_url(request):
    """Адрес страницы, с которой отправили форму (Referer), если это наш сайт."""
    try:
        url = urlsplit(request.META.get("HTTP_REFERER", ""))
    except ValueError:
        return None
    host = (url.hostname or "").lower().removeprefix("www.")
    return url if host and host in own_hosts(request) else None


def attribute(request, visitor: str = "") -> dict:
    """Поля Subscriber об источнике подписки. Всегда словарь со всеми ключами FIELDS (пустые строки, если неизвестно)."""
    found = dict.fromkeys(FIELDS, "")
    url = form_url(request)
    if url is not None:
        found["form_page"] = url.path[:300]
    day = timezone.localdate()
    hits = list(Hit.objects.filter(date=day, visitor=visitor_code(day, visitor, request), is_bot=False)
                .order_by("created_at")[:200])
    # Первый вход за день: просмотр с источником (у переходов внутри сайта source пустой). Вход с меткой
    # кампании важнее: читатель мог сначала прийти сам, а подписаться после рекламы — и наоборот.
    entries = [h for h in hits if h.source]
    entry = next((h for h in entries if h.utm_campaign or h.utm_source), None) or (entries[0] if entries else None)
    if entry is not None:
        found.update(source=entry.source, utm_source=entry.utm_source, utm_medium=entry.utm_medium,
                     utm_campaign=entry.utm_campaign, entry_page=entry.path)
    elif url is not None:
        utm = {k: v[0] for k, v in parse_qs(url.query).items() if k.startswith("utm_") and v}
        if utm:
            found.update(source=normalize_source("", utm.get("utm_source", ""), own_hosts(request)),
                         utm_source=utm.get("utm_source", "")[:60], utm_medium=utm.get("utm_medium", "")[:60],
                         utm_campaign=utm.get("utm_campaign", "")[:100], entry_page=url.path[:300])
    if hits and not found["entry_page"]:
        found["entry_page"] = hits[0].path
    return found
