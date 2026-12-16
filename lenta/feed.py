"""Сборка ленты: опубликованные новости и посты участников вперемешку, по времени, свежие сверху.

Страницы — по курсору «до такого-то времени» (?before=<секунды>): две таблицы нельзя честно листать
номерами страниц, а курсор не теряет и не повторяет записи, когда сверху появляется новое.
"""

from __future__ import annotations

from datetime import datetime, timezone as dt_timezone

from django.db.models import Count, Exists, OuterRef, Q

from news.models import Article

from .models import Like, Post, Status

PER_PAGE = 20
SHOW = ("all", "posts", "news")


def parse_before(value: str | None) -> datetime | None:
    try:
        return datetime.fromtimestamp(float(value), tz=dt_timezone.utc) if value else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def cursor(moment: datetime) -> str:
    return f"{moment.timestamp():.6f}"


def images_prefetch():
    """Картинки постов без байтов до проверки (поле data бывает тяжёлым)."""
    from django.db.models import Prefetch

    from .models import PostImage

    return Prefetch("images", queryset=PostImage.objects.defer("data"))


def posts_qs(user=None):
    qs = Post.objects.published().select_related("author__lenta_profile", "region").prefetch_related(images_prefetch())
    if user is not None and user.is_authenticated:
        qs = qs.annotate(liked=Exists(Like.objects.filter(user=user, post=OuterRef("pk"))))
    return qs


def news_qs(user=None):
    qs = Article.objects.published().select_related("region", "topic").annotate(
        lenta_likes_count=Count("lenta_likes", distinct=True),
        comments_count=Count("comments", filter=Q(comments__status="approved"), distinct=True),
    )
    if user is not None and user.is_authenticated:
        qs = qs.annotate(liked=Exists(Like.objects.filter(user=user, article=OuterRef("pk"))))
    return qs


def page(*, user=None, show: str = "all", before: datetime | None = None, region=None, per_page: int = PER_PAGE):
    """Возвращает (записи, курсор следующей страницы или None). У каждой записи — feed_kind и feed_time."""
    items = []
    if show in ("all", "posts"):
        qs = posts_qs(user)
        # «Только в блогах» — не в общей ленте (кроме собственных постов автора)
        own = user.pk if user is not None and user.is_authenticated else None
        qs = qs.exclude(Q(author__lenta_profile__blog_only=True) & ~Q(author_id=own))
        if region is not None:
            qs = qs.filter(Q(region=region) | Q(region__isnull=True))
        if before:
            qs = qs.filter(created_at__lt=before)
        for p in qs.order_by("-created_at")[: per_page + 1]:
            p.feed_kind, p.feed_time = "post", p.created_at
            items.append(p)
    if show in ("all", "news"):
        qs = news_qs(user)
        if region is not None and not region.is_statewide:
            qs = qs.for_region(region)
        if before:
            qs = qs.filter(published_at__lt=before)
        for a in qs.order_by("-published_at")[: per_page + 1]:
            a.feed_kind, a.feed_time = "news", a.published_at
            items.append(a)
    items.sort(key=lambda x: x.feed_time, reverse=True)
    more = len(items) > per_page
    items = items[:per_page]
    return items, (cursor(items[-1].feed_time) if more and items else None)


def own_unpublished(user, hours: int = 24):
    """Свои посты, которые ещё не видны всем (на проверке или отклонены), — автор видит их сверху ленты."""
    from datetime import timedelta

    from django.utils import timezone

    if not user.is_authenticated:
        return []
    mine = Post.objects.prefetch_related(images_prefetch()).filter(
        author=user, status__in=[Status.PENDING, Status.REJECTED, Status.HIDDEN],
        created_at__gte=timezone.now() - timedelta(hours=hours))
    return list(mine.order_by("-created_at")[:3])
