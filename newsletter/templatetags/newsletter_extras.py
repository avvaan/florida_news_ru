from django import template
from django.conf import settings

from newsletter.forms import make_stamp

register = template.Library()


@register.simple_tag
def subscribe_stamp() -> str:
    """Метка времени для формы подписки в боковой колонке (см. newsletter/forms.py)."""
    return make_stamp()


@register.filter
def mail_url(target, utm: str = "") -> str:
    """Полная ссылка для письма с метками utm: объект с get_absolute_url или путь на сайте.

    Внешние ссылки (первоисточники, сайты бизнесов) остаются как есть.
    """
    path = target.get_absolute_url() if hasattr(target, "get_absolute_url") else str(target)
    if path.startswith("http"):
        return path
    url = f"{settings.SITE_URL}{path}"
    return f"{url}{'&' if '?' in url else '?'}{utm}" if utm else url


@register.filter
def static_image(base: str, suffix: str = ".jpg") -> str:
    """Адрес картинки из static/ без хэша в имени: письмо читают и через месяц, после новых выкладок."""
    return f"{settings.SITE_URL}{settings.STATIC_URL}{base}{suffix}"
