from django import template
from django.conf import settings

register = template.Library()


@register.filter
def mail_url(target, utm: str = "") -> str:
    """Полная ссылка для письма с метками utm: объект с get_absolute_url или путь на сайте.
    Внешние ссылки (первоисточники, сайты бизнесов) остаются как есть."""
    path = target.get_absolute_url() if hasattr(target, "get_absolute_url") else str(target)
    if path.startswith("http"):
        return path
    url = f"{settings.SITE_URL}{path}"
    return f"{url}{'&' if '?' in url else '?'}{utm}" if utm else url
