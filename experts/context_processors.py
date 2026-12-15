"""Шапка сайта: показывать ли раздел «Эксперты» и сколько новых вопросов у вошедшего специалиста."""

import time

TTL = 60
_cached: tuple[float, bool] | None = None


def has_experts() -> bool:
    """Пункт меню появляется вместе с первым специалистом на сайте. Кэш в процессе: без запроса на каждой странице."""
    global _cached
    now = time.monotonic()
    if _cached is None or now - _cached[0] > TTL:
        from .models import Expert

        _cached = (now, Expert.objects.active().exists())
    return _cached[1]


def forget() -> None:
    global _cached
    _cached = None


def experts(request):
    data = {"experts_open": has_experts()}
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        from .models import Expert
        from .service import new_count

        if member := Expert.objects.filter(user=user).first():
            data.update(expert_member=member, expert_new=new_count(member))
    return data
