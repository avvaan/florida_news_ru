"""Гайды — постоянные полезные статьи. Создаются только черновиками, публикует редактор вручную."""

import random
from datetime import date, timedelta

from django.db import models
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy

from core.i18n import Translatable, uk_field
from core.text import make_slug

from . import markup


BANNER_FRESH_DAYS = 7  # столько дней после публикации новый гайд висит в баннере на главной
BANNER_RANDOM = 3       # потом баннер показывает столько случайных гайдов


class GuideQuerySet(models.QuerySet):
    def published(self):
        return self.filter(status=Guide.Status.PUBLISHED, published_at__isnull=False)

    def cards(self):
        """Опубликованные гайды для списков и блоков: без текста (гайд — до 6000 слов, в списке нужен заголовок)."""
        return self.published().defer("body", "body_uk", "brief", "review_notes").prefetch_related("photos__photo")

    def by_section(self, guides: list | None = None) -> list[dict]:
        """Опубликованные гайды по разделам в порядке разделов: [{"slug", "name", "guides"}].

        guides — уже загруженный список cards(), чтобы страница не запрашивала гайды несколько раз.
        """
        guides = sorted(self.cards() if guides is None else guides, key=lambda g: (g.order, g.title))
        sections = []
        for value, label in Guide.Section.choices:
            if items := [g for g in guides if g.section == value]:
                sections.append({"slug": value, "name": label, "guides": items})
        if rest := [g for g in guides if not g.section]:
            sections.append({"slug": "other", "name": "Другие гайды", "guides": rest})
        return sections

    def featured(self, limit: int = 8, guides: list | None = None) -> list:
        """Блок «Полезное»: первый гайд каждого раздела в порядке разделов, затем остальные по алфавиту."""
        sections = [value for value, _ in Guide.Section.choices]
        guides = sorted(self.cards() if guides is None else guides, key=lambda g: (
            g.order != 1, sections.index(g.section) if g.section in sections else len(sections), g.order, g.title,
        ))
        return guides[:limit]

    def banner(self, now=None, exclude=(), guides: list | None = None) -> dict | None:
        """Баннер на главной: {"fresh": гайд или None, "guides": [...]}.

        Новый гайд (с обложкой) неделю после публикации показывается один, крупно. Когда свежих нет —
        несколько случайных гайдов, на каждый показ страницы свои; гайды из exclude (например, «Гайд дня»)
        не повторяются.
        """
        now = now or timezone.now()
        guides = list(self.cards()) if guides is None else guides
        since = now - timedelta(days=BANNER_FRESH_DAYS)
        if fresh := max((g for g in guides if g.has_cover and g.published_at >= since),
                        key=lambda g: g.published_at, default=None):
            return {"fresh": fresh, "guides": []}
        skip = {g.pk for g in exclude if g}
        pool = [g for g in guides if g.pk not in skip]
        if not pool:
            return None
        return {"fresh": None, "guides": random.sample(pool, min(BANNER_RANDOM, len(pool)))}

    def of_the_day(self, day: date | None = None):
        """«Гайд дня» на главной: случайный опубликованный гайд с обложкой, свой на каждый день.

        Порядок перемешивается заново на каждый круг, а внутри круга гайды не повторяются —
        пока не покажут все, вчерашний сегодня не выпадет. День считается по времени Флориды.
        """
        guides = sorted((g for g in self.cards() if g.has_cover), key=lambda g: g.pk)
        if not guides:
            return None
        day_number = (day or timezone.localdate()).toordinal()
        lap, position = divmod(day_number, len(guides))
        random.Random(lap).shuffle(guides)
        return guides[position]


class Guide(Translatable):
    class Status(models.TextChoices):
        DRAFT = "draft", "черновик"
        PUBLISHED = "published", "опубликован"

    class Section(models.TextChoices):
        DOCS = "docs", gettext_lazy("Документы и статус")
        CAR = "car", gettext_lazy("Машина")
        HOUSING = "housing", gettext_lazy("Жильё")
        HURRICANES = "hurricanes", gettext_lazy("Ураганы и безопасность")
        MONEY = "money", gettext_lazy("Деньги и работа")
        HEALTH = "health", gettext_lazy("Медицина")
        KIDS = "kids", gettext_lazy("Дети и учёба")
        EVERYDAY = "everyday", gettext_lazy("Повседневное")

    title = models.CharField("заголовок", max_length=160)
    slug = models.SlugField("адрес (латиница)", max_length=120, unique=True)
    teaser = models.CharField("анонс", max_length=300, blank=True)
    body = models.TextField(
        "текст", blank=True,
        help_text="Абзацы через пустую строку. Подзаголовок — отдельная строка, начинающаяся с «## »",
    )
    status = models.CharField("статус", max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True)
    section = models.CharField("раздел", max_length=20, choices=Section.choices, blank=True, db_index=True)
    order = models.PositiveSmallIntegerField("порядок в разделе", default=0)
    cover = models.CharField(
        "обложка (static)", max_length=140, blank=True,
        help_text="Путь внутри static/ без расширения, например guides/florida-id-1 "
        "(нужны .webp, -640.webp и .jpg). Иллюстрации в тексте — guides/<slug>-2, -3 …",
    )
    cover_credit = models.CharField(
        "подпись под обложкой", max_length=200, blank=True,
        help_text="Например «Фото: Lucky Lady Bloom». Заполнено — картинки гайда подобраны вручную: "
        "guide_photos их не заменяет, подписи к картинкам в тексте — в самих [[img:N|…]]",
    )
    content_hash = models.CharField(
        "хеш файла", max_length=64, blank=True, editable=False,
        help_text="import_guides обновляет гайд, только если файл guides/content/<slug>.md изменился",
    )
    topics = models.ManyToManyField("news.Topic", verbose_name="темы сайта", blank=True)
    brief = models.TextField("о чём гайд", blank=True, help_text="Подсказка для draft_guide: что раскрыть")
    official_domains = models.CharField(
        "официальные сайты", max_length=500, blank=True,
        help_text="Через запятую, например: flhsmv.gov, floridadisaster.org. draft_guide берёт факты только оттуда",
    )
    author_name = models.CharField(
        "автор-партнёр", max_length=120, blank=True,
        help_text="Если гайд написала компания (например, клиника), а не редакция: её название в подписи. "
        "Для гайда со спонсором — название спонсора",
    )
    sponsored = models.BooleanField(
        "гайд со спонсором", default=False,
        help_text="Текст написала редакция, а компания из поля «автор-партнёр» — спонсор: вместо «Памятка от …» "
        "показываем «Спонсор гайда», ссылки на спонсора помечаются rel=sponsored",
    )
    author_url = models.URLField("сайт автора", max_length=500, blank=True)
    author_about = models.CharField("кто автор", max_length=200, blank=True,
                                    help_text="Например: стоматологическая клиника в Форт-Лодердейле")
    author_contact_url = models.URLField("ссылка на контакты автора", max_length=500, blank=True)
    author_details = models.CharField("контакты автора", max_length=300, blank=True,
                                      help_text="Город, телефон, адрес — строка в карточке автора в конце гайда")
    on_home = models.BooleanField("показать на главной", default=False,
                                  help_text="Заметная карточка на главной под главными новостями")
    also_in = models.CharField(
        "ссылка из другого гайда", max_length=200, blank=True,
        help_text="«slug гайда | заголовок раздела»: в конце этого раздела появится ссылка на этот гайд",
    )
    review_notes = models.TextField("замечания проверки", blank=True)
    human_reviewed = models.BooleanField(
        "проверено человеком", default=False,
        help_text="Редактор прочитал гайд и сверил факты. Публиковать можно только проверенные гайды",
    )
    reviewed_at = models.DateTimeField("дата проверки", null=True, blank=True)

    created_at = models.DateTimeField("создан", default=timezone.now)
    updated_at = models.DateTimeField("изменён", auto_now=True)
    revised_at = models.DateTimeField("содержимое обновлено", null=True, blank=True)
    published_at = models.DateTimeField("опубликован", null=True, blank=True)
    telegram_posted_at = models.DateTimeField("отправлен в Telegram", null=True, blank=True)
    telegram_message_id = models.BigIntegerField("id сообщения в Telegram", null=True, blank=True)

    objects = GuideQuerySet.as_manager()

    # Украинский перевод (см. core/i18n.py)
    TRANSLATED = ("title", "teaser", "body")
    title_uk = uk_field(title)
    teaser_uk = uk_field(teaser)
    body_uk = uk_field(body)

    class Meta:
        ordering = ["title"]
        verbose_name = "гайд"
        verbose_name_plural = "гайды"

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("guides:detail", args=[self.slug])

    @property
    def is_published(self) -> bool:
        return self.status == self.Status.PUBLISHED and self.published_at is not None

    @property
    def is_partner(self) -> bool:
        """Гайд написала компания-партнёр, а не редакция."""
        return bool(self.author_name) and not self.sponsored

    @property
    def is_sponsored(self) -> bool:
        """Гайд написала редакция, компания из author_* — его спонсор."""
        return bool(self.author_name) and self.sponsored

    @property
    def also_in_target(self) -> tuple[str, str]:
        """(slug гайда, заголовок раздела), из которого ссылаемся на этот гайд."""
        slug, _, heading = self.also_in.partition("|")
        return slug.strip(), heading.strip()

    @property
    def can_publish(self) -> bool:
        return self.human_reviewed and bool(self.body.strip())

    @property
    def domains(self) -> list[str]:
        return [d.strip().lower() for d in self.official_domains.split(",") if d.strip()]

    @property
    def blocks(self) -> list[markup.Block]:
        """Текст для шаблона: разделы, абзацы, списки, таблицы, врезки и иллюстрации (см. markup.py)."""
        return markup.parse(self.loc("body"))

    @property
    def toc(self) -> list[markup.Block]:
        return [b for b in self.blocks if b.kind == "h2"]

    def image(self, number: int) -> str:
        """Базовый путь иллюстрации в static/ без расширения: 1 — обложка, 2, 3 … — в тексте."""
        if number == 1:
            return self.cover
        return f"guides/{self.slug}-{number}" if self.cover else ""

    def photo(self, number: int):
        """Фото из медиатеки вместо иллюстрации номер number (см. GuidePhoto) или None."""
        if not self.pk:
            return None
        if not hasattr(self, "_photo_map"):
            self._photo_map = {p.number: p.photo for p in self.photos.all() if p.photo_id}
        return self._photo_map.get(number)

    def has_image(self, number: int) -> bool:
        return bool(self.photo(number) or self.image(number))

    @property
    def has_cover(self) -> bool:
        return self.has_image(1)

    def image_src(self, number: int, size: str = "") -> str:
        """URL картинки: фото из медиатеки, иначе иллюстрация из static. size: "" — 1200 webp, "640", "jpg"."""
        if photo := self.photo(number):
            return photo.sized(640 if size == "640" else 1200)
        if not (base := self.image(number)):
            return ""
        return static(base + {"640": "-640.webp", "jpg": ".jpg"}.get(size, ".webp"))

    @property
    def faq(self) -> list[tuple[str, str]]:
        """Пары (вопрос, ответ) из раздела «Вопросы и ответы» — для разметки FAQPage."""
        from django.utils.html import strip_tags

        pairs, inside, question, answer = [], False, None, []
        for block in self.blocks:
            if block.kind == "h2":
                if inside:
                    break
                heading = strip_tags(block.text).lower()
                inside = "вопрос" in heading or "питан" in heading  # «Вопросы и ответы» / «Питання та відповіді»
                continue
            if not inside:
                continue
            if block.kind == "h3":
                if question and answer:
                    pairs.append((question, " ".join(answer)))
                question, answer = strip_tags(block.text), []
            elif question:
                parts = [block.text] if block.text else [*block.items]
                answer += [strip_tags(str(part)) for part in parts]
        if question and answer:
            pairs.append((question, " ".join(answer)))
        return pairs

    @property
    def image_urls(self) -> list[str]:
        """Адреса всех картинок (обложка и картинки в тексте), JPEG 1200 — для sitemap и разметки."""
        numbers = [1, *(b.number for b in self.blocks if b.kind == "img")]
        return [self.image_src(n, "jpg") for n in numbers if self.has_image(n)]

    @property
    def word_count(self) -> int:
        return len(self.body.split())

    @property
    def short_title(self) -> str:
        """Заголовок до двоеточия и без «во Флориде» — для компактных списков: «Florida ID для тех, кто не водит»."""
        short = self.loc("title").split(":", 1)[0].strip()
        return short.replace(" во Флориде", "").replace(" у Флориді", "").replace(" в Флориді", "").strip() or short

    @property
    def reading_minutes(self) -> int:
        return max(1, round(markup.plain_length(self.loc("body")) / 1300))

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = make_slug(self.title, max_length=110) or "guide"
        super().save(*args, **kwargs)


class GuideSource(models.Model):
    guide = models.ForeignKey(Guide, on_delete=models.CASCADE, related_name="sources")
    name = models.CharField("сайт", max_length=120)
    url = models.URLField("ссылка", max_length=1000)
    title = models.CharField("название страницы", max_length=400, blank=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "pk"]
        verbose_name = "первоисточник"
        verbose_name_plural = "первоисточники"

    def __str__(self):
        return self.url


class GuidePhoto(models.Model):
    """Фото со стока вместо нарисованной иллюстрации гайда: 1 — обложка, 2, 3 … — картинки в тексте.

    Подбирает команда guide_photos (news/stock.py); удалить строку — вернётся иллюстрация из static, а команда
    поищет фото заново. Строка без фото — искали и не нашли; команда повторит поиск через месяц.
    """

    guide = models.ForeignKey(Guide, on_delete=models.CASCADE, related_name="photos")
    number = models.PositiveSmallIntegerField("номер картинки", help_text="1 — обложка, 2, 3 … — в тексте")
    photo = models.ForeignKey("gallery.MediaItem", verbose_name="фото", null=True, blank=True, on_delete=models.CASCADE,
                              related_name="+", limit_choices_to={"kind": "photo"},
                              help_text="Пусто — подходящего фото не нашлось, остаётся иллюстрация")
    checked_at = models.DateTimeField("когда искали", default=timezone.now)

    class Meta:
        ordering = ["number"]
        constraints = [models.UniqueConstraint(fields=["guide", "number"], name="guide_photo_unique_number")]
        verbose_name = "фото вместо иллюстрации"
        verbose_name_plural = "фото вместо иллюстраций"

    def __str__(self):
        return f"{self.guide.slug} #{self.number}"
