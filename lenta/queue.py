"""Очередь блога: заранее написанные записи выходят в блог по одной в сутки.

Блог-дневник пишется наперёд: записи лежат в базе (QueuedPost) в порядке position и ждут своего вечера.
Раз в час cron запускает `python manage.py lenta_queue` (deploy/crontab.example). С 19:00 по времени Флориды
у каждого блога, где сегодня из очереди ещё ничего не выходило, публикуется следующая запись — обычным постом,
без проверки ИИ: очередь пополняет только редакция (админка «Очередь блогов» или API /api/v1/lenta/queue/).
Пропущенный запуск догоняется в следующий час; когда очередь пуста, ничего не происходит.
"""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import rating
from .moderation import forget_teaser
from .models import Post, Profile, QueuedPost, Status

PUBLISH_HOUR = 19  # по времени Флориды (settings.TIME_ZONE)
REASON = "Запись из очереди блога"


def waiting(profile: Profile):
    """Записи блога, которые ещё не вышли, в порядке выхода."""
    return QueuedPost.objects.filter(profile=profile, published_at__isnull=True).order_by("position", "pk")


def published_today(profile: Profile, now) -> bool:
    start = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    return QueuedPost.objects.filter(profile=profile, published_at__gte=start,
                                     published_at__lt=start + timedelta(days=1)).exists()


def publish_entry(entry: QueuedPost, *, now=None) -> Post:
    """Публикует именно эту запись, не глядя на «одну в сутки». ValueError — запись уже вышла."""
    now = now or timezone.now()
    with transaction.atomic():
        # Строка блокируется до конца транзакции: два запуска сразу не опубликуют одну запись дважды.
        locked = QueuedPost.objects.select_for_update().get(pk=entry.pk)
        if locked.is_published:
            raise ValueError(f"Запись очереди #{entry.pk} уже опубликована")
        user = locked.profile.user
        post = Post.objects.create(
            author=user, title=locked.title.strip()[:120], text=locked.text.strip()[:5000], region=locked.region,
            status=Status.APPROVED, violation="none", reason=REASON, moderated_at=now, created_at=now,
        )
        locked.post, locked.published_at = post, now
        locked.save(update_fields=["post", "published_at"])
    rating.recalc(user)
    forget_teaser()
    entry.post, entry.published_at = post, now
    return post


def publish_due(*, now=None, force: bool = False, only: str | None = None, say=None) -> list[Post]:
    """Следующая запись каждого блога с очередью — не больше одной на блог за вызов.

    Без force — только с PUBLISH_HOUR по Флориде и если сегодня из очереди блога ещё ничего не выходило.
    only — адрес (slug) одного блога.
    """
    now = now or timezone.now()
    if not force and timezone.localtime(now).hour < PUBLISH_HOUR:
        return []
    with_queue = QueuedPost.objects.filter(published_at__isnull=True).values("profile_id")
    profiles = Profile.objects.filter(pk__in=with_queue, is_banned=False).order_by("pk")
    if only:
        profiles = profiles.filter(slug=only)
    posts = []
    for profile in profiles:
        with transaction.atomic():
            # «Сегодня уже выходило» проверяем, уже держа первую запись: параллельный запуск дождётся здесь
            # и увидит нашу публикацию — второй записи за вечер не будет.
            entry = waiting(profile).select_for_update().first()
            if entry is None or (not force and published_today(profile, now)):
                continue
            post = publish_entry(entry, now=now)
        posts.append(post)
        if say:
            say(f"Очередь блогов: «{profile.title}» — запись #{post.pk} «{' '.join(str(post).split())}», "
                f"осталось {waiting(profile).count()}")
    return posts
