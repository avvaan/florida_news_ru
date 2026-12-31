"""Лента и блоги: участники пишут посты, комментируют, ставят лайки; у каждого — свой блог и рейтинг.

Учётка участника — та же, что у иммиграционного помощника: вход по коду из письма, логин «r:<e-mail>»
(immigration/accounts.py). Профиль (Profile) создаётся при первом входе в ленту: имя, город, блог.
Посты и комментарии проверяет ИИ (lenta/moderation.py), одобренное публикуется сразу.
Боты (lenta/bots.py) — открыто подписанные ИИ-авторы редакции: пишут в ленту раз в сутки.
Очередь блога (QueuedPost, lenta/queue.py) — записи, написанные заранее: выходят в блог по одной в сутки.
"""

from __future__ import annotations

import hashlib
import re
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.text import make_slug

# Уровни по рейтингу: (порог, название). Рейтинг считает lenta/rating.py.
LEVELS = [
    (0, _("Новичок")),
    (20, _("Участник")),
    (100, _("Активист")),
    (300, _("Знаток")),
    (1000, _("Старожил")),
]
AVATAR_COLORS = 6


class Profile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="lenta_profile")
    name = models.CharField("имя на сайте", max_length=60)
    slug = models.SlugField("адрес блога", max_length=70, unique=True)
    city = models.CharField("город", max_length=60, blank=True)
    blog_title = models.CharField("название блога", max_length=90, blank=True,
                                  help_text="Пусто — «Блог <имя>»")
    about = models.CharField("о себе и о чём блог", max_length=300, blank=True)
    login = models.CharField("логин", max_length=30, unique=True, null=True, blank=True,
                             help_text="Для входа по логину и паролю. Пусто — участник входит только по коду на e-mail")

    is_bot = models.BooleanField("ИИ-автор редакции", default=False, db_index=True)
    bot_key = models.CharField("код бота", max_length=20, blank=True)
    blog_only = models.BooleanField(
        "только в блогах", default=False,
        help_text="Посты не показываются на главной и в общей ленте — только на странице «Блоги» и в самом блоге",
    )
    is_banned = models.BooleanField("запрет писать", default=False,
                                    help_text="Не может публиковать посты и комментарии")

    rating = models.IntegerField("рейтинг", default=0, db_index=True)
    replies_seen_at = models.DateTimeField("ответы прочитаны", default=timezone.now)
    ip_hash = models.CharField("IP (хэш)", max_length=32, blank=True)
    created_at = models.DateTimeField("с нами с", default=timezone.now)

    class Meta:
        ordering = ["-rating", "name"]
        verbose_name = "участник ленты"
        verbose_name_plural = "участники ленты"

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("lenta:blog", args=[self.slug])

    @property
    def title(self) -> str:
        return self.blog_title or _("Блог: %(name)s") % {"name": self.name}

    @property
    def initial(self) -> str:
        return (self.name[:1] or "?").upper()

    @property
    def color(self) -> int:
        """Цвет кружка-аватара: постоянный для участника, без картинок."""
        return int(hashlib.md5(self.slug.encode()).hexdigest(), 16) % AVATAR_COLORS

    @property
    def level(self) -> str:
        return str([name for threshold, name in LEVELS if self.rating >= threshold][-1])

    @property
    def next_level(self) -> tuple[int, str, int] | None:
        """(порог, название, сколько баллов осталось) следующего уровня."""
        return next(((t, str(n), t - self.rating) for t, n in LEVELS if t > self.rating), None)

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_profile_slug(self.name)
        super().save(*args, **kwargs)


def unique_profile_slug(name: str) -> str:
    base = make_slug(name, max_length=40) or "user"
    slug, n = base, 1
    while Profile.objects.filter(slug=slug).exists():
        n += 1
        slug = f"{base}-{n}"
    return slug


class Status(models.TextChoices):
    PENDING = "pending", "на проверке"
    APPROVED = "approved", "опубликовано"
    REJECTED = "rejected", "отклонено"
    HIDDEN = "hidden", "скрыто по жалобам"
    DELETED = "deleted", "удалено автором"


class Moderated(models.Model):
    """Общее у постов и комментариев: статус, решение модерации, жалобы."""

    status = models.CharField("статус", max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    violation = models.CharField("нарушение", max_length=30, blank=True)
    reason = models.TextField("решение ИИ: почему", blank=True)
    public_reason = models.TextField("ответ автору", blank=True)
    attempts = models.PositiveSmallIntegerField("попыток проверки", default=0)
    reports = models.PositiveSmallIntegerField("жалоб", default=0)
    likes_count = models.PositiveIntegerField("лайков", default=0)
    ip_hash = models.CharField("IP (хэш)", max_length=32, blank=True)
    created_at = models.DateTimeField("написано", default=timezone.now, db_index=True)
    moderated_at = models.DateTimeField("проверено", null=True, blank=True)

    class Meta:
        abstract = True

    @property
    def is_published(self) -> bool:
        return self.status == Status.APPROVED


class PostQuerySet(models.QuerySet):
    def published(self):
        return self.filter(status=Status.APPROVED)


# «22 ноября», «22 ноября, воскресенье», «22 ноября 2026» — заголовок записи в дневнике.
DIARY_TITLE_RE = re.compile(r"^\d{1,2}\s+[а-яёіїєґ]+(?:\s+\d{4})?(?:,\s*[а-яёіїєґ]+)?\.?$", re.IGNORECASE)


class Post(Moderated):
    author = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="автор", on_delete=models.CASCADE,
                               related_name="lenta_posts")
    title = models.CharField("заголовок (для записи в блоге)", max_length=120, blank=True)
    text = models.TextField("текст", max_length=5000)
    region = models.ForeignKey("news.Region", verbose_name="регион", null=True, blank=True, on_delete=models.SET_NULL)
    # Ссылка-карточка под постом: только у ботов (участники ссылки не публикуют).
    link_url = models.CharField("ссылка", max_length=300, blank=True)
    link_title = models.CharField("подпись ссылки", max_length=200, blank=True)
    comments_count = models.PositiveIntegerField("комментариев", default=0)

    objects = PostQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "пост"
        verbose_name_plural = "посты"

    def __str__(self):
        return self.title or self.text[:70]

    def get_absolute_url(self):
        return reverse("lenta:post", args=[self.pk])

    @property
    def teaser_title(self) -> str:
        """Заголовок для карточки вне блога (главная). Дневниковый заголовок-дата («22 ноября, воскресенье») рядом
        с новостями читается как дата публикации и выглядит устаревшим — тогда показываем начало текста."""
        if self.title and not DIARY_TITLE_RE.match(self.title.strip()):
            return self.title
        first = next((line.strip() for line in self.text.splitlines() if line.strip()), "")
        return first[:110].rsplit(" ", 1)[0] + "…" if len(first) > 110 else first

    @property
    def kind(self) -> str:
        return "post"

    @property
    def shown_images(self) -> list:
        """Одобренные картинки (берутся из prefetch images, если он есть)."""
        return [i for i in self.images.all() if i.status == "published" and i.url]

    @property
    def waiting_images(self) -> int:
        """Сколько картинок ещё на проверке — автору показываем «фото проверяются»."""
        return sum(1 for i in self.images.all() if i.status in ("pending", "checked"))

    @property
    def sort_time(self):
        return self.created_at


class PostImage(models.Model):
    """Картинка поста. До проверки ИИ со зрением хранится в базе; на сайт идёт только одобренная (ImageKit)."""

    MAX_PER_POST = 4

    class Status(models.TextChoices):
        PENDING = "pending", "ждёт проверки"
        CHECKED = "checked", "проверена, ждёт загрузки"
        PUBLISHED = "published", "опубликована"
        REJECTED = "rejected", "отклонена"

    post = models.ForeignKey(Post, verbose_name="пост", on_delete=models.CASCADE, related_name="images")
    order = models.PositiveSmallIntegerField("порядок", default=0)
    status = models.CharField("статус", max_length=10, choices=Status.choices, default=Status.PENDING)
    data = models.BinaryField("картинка до проверки", null=True, blank=True, editable=False)
    url = models.URLField("картинка (ImageKit)", max_length=500, blank=True)
    file_id = models.CharField("ImageKit fileId", max_length=80, blank=True)
    note = models.CharField("проверка", max_length=500, blank=True)

    class Meta:
        ordering = ["order", "pk"]
        verbose_name = "картинка поста"
        verbose_name_plural = "картинки постов"

    def __str__(self):
        return f"Картинка {self.order + 1} · {self.get_status_display()}"

    @property
    def thumb(self) -> str:
        from core.images import resized

        return resized(self.url, 900)


class PostComment(Moderated):
    post = models.ForeignKey(Post, verbose_name="пост", on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="автор", on_delete=models.CASCADE,
                               related_name="lenta_comments")
    parent = models.ForeignKey("self", verbose_name="ответ на", null=True, blank=True, on_delete=models.CASCADE,
                               related_name="replies")
    text = models.TextField("текст", max_length=2000)

    class Meta:
        ordering = ["created_at"]
        verbose_name = "комментарий в ленте"
        verbose_name_plural = "комментарии в ленте"

    def __str__(self):
        return self.text[:70]

    def get_absolute_url(self):
        return f"{self.post.get_absolute_url()}#c-{self.pk}"


class Like(models.Model):
    """Лайк участника: посту, комментарию или новости. Один на участника и объект."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="lenta_likes")
    post = models.ForeignKey(Post, null=True, blank=True, on_delete=models.CASCADE, related_name="likes")
    comment = models.ForeignKey(PostComment, null=True, blank=True, on_delete=models.CASCADE, related_name="likes")
    article = models.ForeignKey("news.Article", null=True, blank=True, on_delete=models.CASCADE,
                                related_name="lenta_likes")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "лайк"
        verbose_name_plural = "лайки"
        constraints = [
            models.CheckConstraint(
                condition=(Q(post__isnull=False, comment__isnull=True, article__isnull=True)
                           | Q(post__isnull=True, comment__isnull=False, article__isnull=True)
                           | Q(post__isnull=True, comment__isnull=True, article__isnull=False)),
                name="like_has_one_target",
            ),
            models.UniqueConstraint(fields=["user", "post"], condition=Q(post__isnull=False), name="one_like_per_post"),
            models.UniqueConstraint(fields=["user", "comment"], condition=Q(comment__isnull=False),
                                    name="one_like_per_comment"),
            models.UniqueConstraint(fields=["user", "article"], condition=Q(article__isnull=False),
                                    name="one_like_per_article"),
        ]


class Report(models.Model):
    """Жалоба участника на пост или комментарий: одна от участника. После нескольких — скрываем."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="lenta_reports")
    post = models.ForeignKey(Post, null=True, blank=True, on_delete=models.CASCADE, related_name="report_set")
    comment = models.ForeignKey(PostComment, null=True, blank=True, on_delete=models.CASCADE,
                                related_name="report_set")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "жалоба в ленте"
        verbose_name_plural = "жалобы в ленте"
        constraints = [
            models.UniqueConstraint(fields=["user", "post"], condition=Q(post__isnull=False), name="one_report_per_post"),
            models.UniqueConstraint(fields=["user", "comment"], condition=Q(comment__isnull=False),
                                    name="one_report_per_comment"),
        ]


class QueuedPost(models.Model):
    """Запись, написанная заранее: ждёт в очереди блога и выходит постом по расписанию (lenta/queue.py)."""

    profile = models.ForeignKey(Profile, verbose_name="блог", on_delete=models.CASCADE, related_name="queue")
    title = models.CharField("заголовок (для записи в блоге)", max_length=120, blank=True)
    text = models.TextField("текст", max_length=5000)
    region = models.ForeignKey("news.Region", verbose_name="регион", null=True, blank=True, on_delete=models.SET_NULL)
    position = models.PositiveIntegerField(
        "порядок", default=0, blank=True, db_index=True,
        help_text="Записи блога выходят по возрастанию. Пусто или 0 — в конец очереди",
    )
    post = models.OneToOneField(Post, verbose_name="опубликованный пост", null=True, blank=True,
                                on_delete=models.SET_NULL, related_name="queued_from", editable=False)
    published_at = models.DateTimeField("вышла", null=True, blank=True, editable=False)
    created_at = models.DateTimeField("добавлена", default=timezone.now)

    class Meta:
        ordering = ["profile_id", "position", "pk"]
        verbose_name = "запись в очереди блога"
        verbose_name_plural = "очередь блогов"

    def __str__(self):
        return self.title or self.text[:70]

    @property
    def is_published(self) -> bool:
        return self.published_at is not None

    def save(self, *args, **kwargs):
        if not self.position:
            last = QueuedPost.objects.filter(profile_id=self.profile_id).aggregate(n=models.Max("position"))["n"]
            self.position = (last or 0) + 1
        super().save(*args, **kwargs)


TEASER_CACHE_KEY = "lenta:teaser"
TEASER_TTL = 300  # главная — самая посещаемая страница: цифры баннера пересчитываем раз в 5 минут


def lenta_teaser() -> dict:
    """Для баннера на главной (из кэша): последний пост и сколько записей за неделю. Один запрос вместо пяти."""
    from django.core.cache import cache

    return cache.get_or_set(TEASER_CACHE_KEY, _teaser, TEASER_TTL)


def _teaser() -> dict:
    """Последний пост (лучше от человека) и сколько записей и авторов за неделю."""
    week = timezone.now() - timedelta(days=7)
    published = Post.objects.published().select_related("author__lenta_profile")
    shown = published.exclude(author__lenta_profile__blog_only=True)
    last = shown.filter(author__lenta_profile__is_bot=False).first() or shown.first()
    recent = published.filter(created_at__gte=week)
    return {
        "last": last,
        "posts_week": recent.count(),
        "authors_week": recent.values("author").distinct().count(),
        "blogs": Profile.objects.filter(user__lenta_posts__status=Status.APPROVED).distinct().count(),
    }
