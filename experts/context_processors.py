"""Шапка сайта: показывать ли раздел «Эксперты» и сколько новых вопросов у вошедшего специалиста."""

import time

TTL = 60
_cached: tuple[float, bool] | None = None
_buttons: tuple[float, list] | None = None


def has_experts() -> bool:
    """Пункт меню появляется вместе с первым специалистом на сайте. Кэш в процессе: без запроса на каждой странице."""
    global _cached
    now = time.monotonic()
    if _cached is None or now - _cached[0] > TTL:
        from .models import Expert

        _cached = (now, Expert.objects.active().exists())
    return _cached[1]


def ask_buttons() -> list:
    """Кнопки «Задать вопрос» на главной: сначала темы, где есть кому ответить, за ними «скоро».

    Пока не отвечает никто, блока нет: ряд из одних неактивных кнопок читателю ни к чему.
    """
    global _buttons
    if not has_experts():
        return []
    now = time.monotonic()
    if _buttons is None or now - _buttons[0] > TTL:
        from django.db.models import Exists, OuterRef

        from .models import Expert, Topic

        answering = Expert.objects.answering().filter(topics=OuterRef("pk"))
        topics = list(Topic.objects.exclude(ask_whom="").annotate(is_open=Exists(answering)))
        topics.sort(key=lambda t: not t.is_open)
        _buttons = (now, topics if any(t.is_open for t in topics) else [])
    return _buttons[1]


def forget() -> None:
    global _cached, _buttons
    _cached = _buttons = None


def experts(request):
    data = {"experts_open": has_experts()}
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        from .models import Expert
        from .service import new_count

        if member := Expert.objects.filter(user=user).first():
            data.update(expert_member=member, expert_new=new_count(member))
    return data
