import re
from dataclasses import dataclass

from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy

from core.i18n import Translatable, uk_field
from core.text import make_slug

from .covers import all_covers, pick_cover, primary_pool


class Region(Translatable):
    slug = models.SlugField("код", unique=True)
    name = models.CharField("название", max_length=60)
    name_locative = models.CharField(
        "где? (в Майами)", max_length=80, help_text="Для заголовков: «Новости в Майами»"
    )
    description = models.CharField("описание для SEO", max_length=200, blank=True)
    order = models.PositiveSmallIntegerField("порядок", default=0)
    is_statewide = models.BooleanField(
        "весь штат", default=False, help_text="Новости этого региона показываются во всех фильтрах"
    )

    # Украинский перевод (см. core/i18n.py)
    TRANSLATED = ("name", "name_locative", "description")
    name_uk = uk_field(name)
    name_locative_uk = uk_field(name_locative)
    description_uk = uk_field(description)

    class Meta:
        ordering = ["order"]
        verbose_name = "регион"
        verbose_name_plural = "регионы"

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("news:region", args=[self.slug])


# Заметки короче этого закрыты noindex и не попадают в sitemap: пересказы в пару абзацев
# Google считает слабыми страницами, и они тянут вниз весь сайт. У Google News требования к длине нет,
# а новость на 150–300 слов — нормальная заметка; при 350 в индексе оставалась 1 заметка из 711.
MIN_INDEX_WORDS = 300  # 26.11.2026: 150 → 300 — меньше страниц в индексе, но без риска «тонкого» контента
# Полноценная заметка — примерно от MIN_INDEX_WORDS слов: в русском тексте ~6 знаков на слово с пробелом.
# Длину считает база (ArticleQuerySet.substantial), сам текст при этом не грузится.
SUBSTANTIAL_CHARS = MIN_INDEX_WORDS * 6

# Фото внутри текста заметки: отдельный абзац «[[photo:123|Подпись]]» (123 — id в медиатеке, подпись необязательна:
# без неё берётся подпись фото). В украинском тексте — те же номера, подпись по-украински.
INLINE_PHOTO_RE = re.compile(r"^\[\[photo:(\d+)(?:\|(.*?))?\]\]$", re.M | re.S)


@dataclass(frozen=True)
class InlinePhoto:
    item: object  # gallery.MediaItem
    caption: str

    @property
    def figcaption(self) -> str:
        return " · ".join(part for part in (self.caption, self.item.credit) if part)

# Бизнес — отдельный раздел /business/: свой дневной лимит и в общую ленту не попадает.
BUSINESS = "business"
EVENTS = "events"

# Темы, которые на сайте показываются вместе с другой: в меню их нет, их адрес ведёт на общий раздел.
# Сами заметки остаются в своей теме — отбор, лимиты и обложки работают как раньше.
MERGED_INTO = {"incidents": "safety", "money": BUSINESS}
# «Афиша и события» показывается в разделе «Афиша» (/afisha/) вместе с событиями от организаторов.
HIDDEN_IN_NAV = {*MERGED_INTO, EVENTS}


# Описания тем для поисковой выдачи, пока в админке поле «описание для SEO» пустое. Общая фраза «X: новости
# Флориды на русском языке» ничего не говорит ни читателю, ни Google — здесь сказано, о чём именно раздел.
# Переводятся через gettext (locale/uk); редактор может заменить любое, заполнив поле в админке.
DEFAULT_TOPIC_DESCRIPTIONS = {
    "weather": gettext_lazy(
        "Погода во Флориде на русском: ураганы и тропические штормы, предупреждения NWS, грозы, жара и "
        "наводнения — что происходит и что делать."),
    "laws": gettext_lazy(
        "Законы и правила Флориды на русском: новые законы штата, иммиграция, права водителей и арендаторов, "
        "решения властей — что меняется и с какого числа."),
    "housing": gettext_lazy(
        "Жильё и страховка во Флориде на русском: аренда и покупка дома, цены и ипотека, страхование жилья и "
        "от наводнений, налог на недвижимость."),
    "roads": gettext_lazy(
        "Дороги и транспорт Флориды на русском: перекрытия и аварии, платные дороги и SunPass, ремонт трасс, "
        "аэропорты и общественный транспорт."),
    "education": gettext_lazy(
        "Школы и дети во Флориде на русском: школьные округа, запись в школу, стипендии и ваучеры, детский сад "
        "VPK, колледжи и безопасность детей."),
    "health": gettext_lazy(
        "Здоровье во Флориде на русском: медстраховка, Medicaid и Medicare, больницы и клиники, вспышки болезней "
        "и предупреждения департамента здравоохранения."),
}


class Topic(Translatable):
    slug = models.SlugField("код", unique=True)
    name = models.CharField("название", max_length=60)
    short_name = models.CharField("короткое название", max_length=30)
    description = models.CharField("описание для SEO", max_length=200, blank=True)
    priority = models.PositiveSmallIntegerField(
        "приоритет для аудитории", default=3, help_text="1 — самое важное (безопасность), 5 — наименее"
    )
    cover = models.CharField(
        "обложка (static)", max_length=120, blank=True,
        help_text="Путь внутри static/ без расширения, например covers/weather "
        "(нужны файлы .webp, -640.webp и .jpg)",
    )
    order = models.PositiveSmallIntegerField("порядок", default=0)

    # Украинский перевод (см. core/i18n.py)
    TRANSLATED = ("name", "short_name", "description")
    name_uk = uk_field(name)
    short_name_uk = uk_field(short_name)
    description_uk = uk_field(description)

    class Meta:
        ordering = ["order"]
        verbose_name = "тема"
        verbose_name_plural = "темы"

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        slug = MERGED_INTO.get(self.slug, self.slug)
        if slug == BUSINESS:
            return reverse("news:business")
        if slug == EVENTS:
            return reverse("events:list")
        return reverse("news:topic", args=[slug])

    @property
    def seo_description(self) -> str:
        """Описание темы на языке страницы: из админки, а пока поле пустое — из DEFAULT_TOPIC_DESCRIPTIONS."""
        return self.loc("description") or str(DEFAULT_TOPIC_DESCRIPTIONS.get(self.slug, ""))

    @property
    def page_slugs(self) -> list[str]:
        """Темы, заметки которых показываются на странице этой темы: она сама и влитые в неё."""
        return [self.slug, *(s for s, target in MERGED_INTO.items() if target == self.slug)]


class Tag(Translatable):
    name = models.CharField("тег", max_length=60, unique=True)
    slug = models.SlugField(max_length=80, unique=True)

    # Украинский перевод (см. core/i18n.py)
    TRANSLATED = ("name",)
    name_uk = uk_field(name)

    class Meta:
        ordering = ["name"]
        verbose_name = "тег"
        verbose_name_plural = "теги"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = make_slug(self.name, max_length=70) or "tag"
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("news:tag", args=[self.slug])


class Story(models.Model):
    """Сюжет: одна история, о которой написали одно или несколько СМИ."""

    class Status(models.TextChoices):
        NEW = "new", "новый"
        CLASSIFIED = "classified", "оценён"
        SKIPPED = "skipped", "пропущен"
        WRITTEN = "written", "заметка написана"
        MERGED = "merged", "присоединён к заметке"
        FAILED = "failed", "ошибка"

    title = models.CharField("заголовок (из источника)", max_length=400)
    status = models.CharField("статус", max_length=20, choices=Status.choices, default=Status.NEW)
    score = models.PositiveSmallIntegerField("важность 0–10", null=True, blank=True)
    region = models.ForeignKey(Region, verbose_name="регион", null=True, blank=True, on_delete=models.SET_NULL)
    topic = models.ForeignKey(Topic, verbose_name="тема", null=True, blank=True, on_delete=models.SET_NULL)
    is_urgent = models.BooleanField("срочно", default=False)
    is_sensitive = models.BooleanField("чувствительно", default=False)
    classification = models.JSONField("ответ классификатора", default=dict, blank=True)
    note = models.CharField("причина пропуска / ошибка", max_length=500, blank=True)
    created_at = models.DateTimeField("создан", default=timezone.now)
    updated_at = models.DateTimeField("обновлён", auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "сюжет"
        verbose_name_plural = "сюжеты"

    def __str__(self):
        return self.title[:100]


class ArticleQuerySet(models.QuerySet):
    def published(self):
        return self.filter(status=Article.Status.PUBLISHED, published_at__lte=timezone.now()).select_related("photo")

    def for_region(self, region: Region):
        """Новости региона плюс общештатные — они касаются всех."""
        return self.filter(models.Q(region=region) | models.Q(region__is_statewide=True))

    def substantial(self):
        """Полноценные заметки: развёрнутые (длину текста считает база) или оставленные редактором в индексе.
        Приближение к Article.is_indexable для запросов, где грузить тексты всех заметок слишком дорого:
        какие теги открыты для поиска, какие заметки показать в «Похожих»."""
        from django.db.models.functions import Length

        return self.annotate(body_len=Length("body")).filter(
            models.Q(keep_indexed=True) | models.Q(body_len__gte=SUBSTANTIAL_CHARS))


class Article(Translatable):
    """Наша заметка на русском."""

    class Status(models.TextChoices):
        REVIEW = "review", "на проверке"
        PUBLISHED = "published", "опубликовано"
        REJECTED = "rejected", "отклонено"
        DRAFT = "draft", "черновик"
        MERGED = "merged", "объединена с другой"

    story = models.OneToOneField(
        Story, verbose_name="сюжет", null=True, blank=True, on_delete=models.SET_NULL, related_name="article"
    )
    title = models.CharField("заголовок", max_length=120)
    slug = models.SlugField("адрес (латиница)", max_length=110, unique=True)
    teaser = models.CharField("анонс (для Telegram и карточек)", max_length=300)
    body = models.TextField("текст", help_text="Абзацы разделяются пустой строкой")
    for_you = models.TextField(
        "что это значит для вас", blank=True,
        help_text="2–4 пункта, по одному на строку: что новость меняет для читателя. Пусто — блок не показывается",
    )
    author = models.ForeignKey(
        "core.Author", verbose_name="автор / редактор", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="articles",
        help_text="Человек, который отвечает за заметку: его имя в подписи и в разметке NewsArticle. "
                  "Новым заметкам ставится «редактор по умолчанию» из настроек",
    )
    keep_indexed = models.BooleanField(
        "оставить в индексе", default=False, db_default=False,
        help_text=f"Короткие заметки (меньше {MIN_INDEX_WORDS} слов) закрыты от поисковиков (noindex) и не попадают "
                  "в sitemap. Отметьте, если короткая заметка сильная и должна остаться в Google",
    )
    guide = models.ForeignKey(
        "guides.Guide", verbose_name="гайд «Подробнее»", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="articles",
    )
    region = models.ForeignKey(Region, verbose_name="регион", null=True, blank=True, on_delete=models.SET_NULL)
    topic = models.ForeignKey(Topic, verbose_name="тема", null=True, blank=True, on_delete=models.SET_NULL)
    tags = models.ManyToManyField(Tag, verbose_name="теги", blank=True)
    business_kind = models.CharField(
        "бизнес: вид", max_length=10, blank=True, choices=[("stocks", "акции"), ("deals", "сделки"), ("other", "другое")],
        help_text="Только для темы «Бизнес»: в какой блок раздела /business/ попадает заметка",
    )
    cover_image = models.CharField(
        "обложка", max_length=100, blank=True,
        help_text="Выбирает ИИ по смыслу заметки. Пусто — обложка из набора рубрики по очереди",
    )
    photo = models.ForeignKey(
        "gallery.MediaItem", verbose_name="фото", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", limit_choices_to={"kind": "photo"},
        help_text="Своё фото из медиатеки вместо обложки-иллюстрации: на странице, в ленте и в соцсетях",
    )
    video = models.ForeignKey(
        "gallery.MediaItem", verbose_name="видео", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", limit_choices_to={"kind": "video"}, help_text="Показывается под текстом заметки",
    )
    gallery = models.ManyToManyField(
        "gallery.MediaItem", verbose_name="галерея", blank=True, related_name="gallery_articles",
        help_text="Дополнительные фото под текстом",
    )
    cover_manual = models.BooleanField(
        "обложка выбрана вручную", default=False, db_default=False,
        help_text="Ставится сам, когда обложку меняют в админке или через API. Такую обложку не меняют "
                  "ни при публикации, ни при замене повторов (pick_covers --fix-repeats)",
    )

    status = models.CharField("статус", max_length=20, choices=Status.choices, default=Status.REVIEW, db_index=True)
    is_urgent = models.BooleanField("🚨 срочно", default=False)
    expires_at = models.DateTimeField(
        "«Срочно» до", null=True, blank=True,
        help_text="Плашка и флажок «Срочно» снимаются сами после этого времени: срок предупреждения NWS "
                  "или 6 часов после публикации",
    )
    merged_into = models.ForeignKey(
        "self", verbose_name="объединена с", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="merged_duplicates", help_text="Дубль: адрес отдаёт 301 на эту заметку",
    )
    is_sensitive = models.BooleanField("чувствительно", default=False)
    is_buzz = models.BooleanField(
        "резонансная история", default=False, db_default=False,
        help_text="Взята сверх дневного лимита как резонансная: скандал, громкое расследование, необычный случай",
    )
    score = models.PositiveSmallIntegerField("важность", null=True, blank=True)
    review_reason = models.CharField("почему на проверке", max_length=500, blank=True)
    verification = models.JSONField("результат проверки", default=dict, blank=True)

    created_at = models.DateTimeField("создано", default=timezone.now)
    updated_at = models.DateTimeField("изменено", auto_now=True)
    published_at = models.DateTimeField("опубликовано", null=True, blank=True, db_index=True)
    revised_at = models.DateTimeField(
        "текст обновлён", null=True, blank=True,
        help_text="Ставится сам, когда после публикации меняют текст или добавляют источники",
    )

    telegram_message_id = models.BigIntegerField("id сообщения в Telegram", null=True, blank=True)
    telegram_posted_at = models.DateTimeField("отправлено в Telegram", null=True, blank=True)
    facebook_post_id = models.CharField("id поста в Facebook", max_length=64, blank=True)
    facebook_posted_at = models.DateTimeField("отправлено в Facebook", null=True, blank=True)

    objects = ArticleQuerySet.as_manager()

    # Украинский перевод (см. core/i18n.py)
    TRANSLATED = ("title", "teaser", "body", "for_you")
    title_uk = uk_field(title)
    teaser_uk = uk_field(teaser)
    body_uk = uk_field(body)
    for_you_uk = uk_field(for_you)

    class Meta:
        ordering = ["-published_at", "-created_at"]
        verbose_name = "заметка"
        verbose_name_plural = "заметки"

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("news:article", args=[self.slug])

    @property
    def urgent_now(self) -> bool:
        """«Срочно» ещё действует: флажок и плашка показываются только до expires_at."""
        return self.is_urgent and (self.expires_at is None or self.expires_at > timezone.now())

    @property
    def paragraphs(self) -> list[str]:
        return [p.strip() for p in self.loc("body").replace("\r\n", "\n").split("\n\n") if p.strip()]

    @property
    def blocks(self) -> list[tuple[str, object]]:
        """Абзацы для показа: ("h", текст) — подзаголовок (абзац с «## »), ("p", текст) — обычный абзац,
        ("img", InlinePhoto) — фото из медиатеки на месте абзаца «[[photo:<id>|подпись]]»."""
        from gallery.models import MediaItem

        paragraphs = self.paragraphs
        ids = {int(m.group(1)) for p in paragraphs if (m := INLINE_PHOTO_RE.fullmatch(p))}
        photos = MediaItem.objects.filter(pk__in=ids, kind=MediaItem.Kind.PHOTO).in_bulk() if ids else {}
        result = []
        for p in paragraphs:
            if m := INLINE_PHOTO_RE.fullmatch(p):
                if item := photos.get(int(m.group(1))):  # удалённое фото — абзац просто пропадает
                    result.append(("img", InlinePhoto(item, (m.group(2) or "").strip() or item.caption)))
            elif p.startswith("## "):
                result.append(("h", p[3:].strip()))
            else:
                result.append(("p", p))
        return result

    @property
    def for_you_points(self) -> list[str]:
        return [line.strip(" -•\t") for line in self.loc("for_you").splitlines() if line.strip(" -•\t")]

    @property
    def word_count(self) -> int:
        return len(INLINE_PHOTO_RE.sub("", self.body.replace("\r\n", "\n")).split())

    @property
    def has_uk(self) -> bool:
        """Есть ли украинский перевод. «Перевод», слово в слово повторяющий русский текст (сбой переводчика),
        переводом не считаем: иначе страница /uk/ — копия русской, открытая для поиска как украинская."""
        if not super().has_uk:
            return False
        if {"body", "body_uk"} & self.get_deferred_fields():  # в лентах тексты не загружены — ради проверки не тянем
            return True
        return not self.body_uk or self.body_uk.strip() != self.body.strip()

    @property
    def is_indexable(self) -> bool:
        """Показывать ли заметку поисковикам: опубликована и достаточно длинная (или редактор оставил вручную)."""
        return self.status == self.Status.PUBLISHED and (self.keep_indexed or self.word_count >= MIN_INDEX_WORDS)

    @property
    def byline_author(self):
        """Автор для подписи и разметки — только если он включён на сайте."""
        return self.author if self.author_id and self.author.is_active else None

    @property
    def cover_info(self):
        """Выбранная обложка или, если её нет, обложка из набора рубрики (см. news/covers.py)."""
        if self.cover_image and (chosen := all_covers().get(self.cover_image)):
            return chosen
        return pick_cover(primary_pool(self.topic.slug if self.topic else None, self.is_urgent), self.pk)

    @property
    def cover(self) -> str:
        """Базовый путь обложки в static/ без расширения: есть .webp, -640.webp и .jpg."""
        return self.cover_info.base

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_article_slug(self.title, exclude_pk=self.pk)
        super().save(*args, **kwargs)


def neighbour_articles(topic, *, at=None, exclude_pk=None, same_topic: int = 4, feed: int = 2) -> list["Article"]:
    """Опубликованные заметки рядом по времени, ближайшие первыми.

    Соседи — по `same_topic` заметок той же темы до и после `at` и по `feed` заметок любой темы
    (их видно рядом в общей ленте). Для новой заметки (at — сейчас) соседи только предыдущие.
    """
    at = at or timezone.now()
    qs = Article.objects.filter(status=Article.Status.PUBLISHED).exclude(pk=exclude_pk).select_related("topic")
    found: dict[int, Article] = {}
    for scope, limit in ((qs.filter(topic=topic), same_topic), (qs, feed)):
        found.update({a.pk: a for a in scope.filter(published_at__lte=at).order_by("-published_at")[:limit]})
        found.update({a.pk: a for a in scope.filter(published_at__gt=at).order_by("published_at")[:limit]})
    return sorted(found.values(), key=lambda a: abs((a.published_at - at).total_seconds()))


def neighbour_covers(topic, **kwargs) -> list[str]:
    """Обложки соседей в ленте (см. neighbour_articles), ближайшие первыми."""
    return list(dict.fromkeys(a.cover for a in neighbour_articles(topic, **kwargs)))


class ArticleSource(models.Model):
    article = models.ForeignKey(Article, on_delete=models.CASCADE, related_name="sources")
    source = models.ForeignKey(
        "sources.Source", verbose_name="источник", null=True, blank=True, on_delete=models.SET_NULL
    )
    name = models.CharField("название СМИ", max_length=120)
    url = models.URLField("ссылка", max_length=1000)
    title = models.CharField("заголовок оригинала", max_length=400, blank=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "pk"]
        verbose_name = "первоисточник"
        verbose_name_plural = "первоисточники"

    def __str__(self):
        return self.name


def unique_article_slug(title: str, exclude_pk=None) -> str:
    base = make_slug(title, max_length=90) or "novost"
    slug, n = base, 2
    qs = Article.objects.all()
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    while qs.filter(slug=slug).exists():
        slug = f"{base}-{n}"
        n += 1
    return slug
