"""«Что посмотреть»: что идёт в кинотеатрах Флориды — с описанием и интересными фактами о каждом фильме.

Устроено по образцу «Живой музыки» (livemusic):
- Кинотеатр (Cinema) публикует редактор (draft → published). Найти новые кинотеатры помогает бот (черновики).
- Репертуар (Showing — «фильм идёт в кинотеатре») бот раз в три дня сверяет со страницей сеансов на сайте
  кинотеатра (команда cinema_collect). Название фильма, которое вынул ИИ, должно дословно быть на странице.
  Сайт не открылся (у сетей сеансы часто подгружаются скриптом) — бот ищет репертуар поиском и честно
  помечает «по данным поиска».
- Фильм (Film) бот заполняет сам: описание по-русски и интересные факты, у каждого факта — ссылка на источник.
  Без описания и хотя бы MIN_FACTS фактов с источниками фильм остаётся черновиком для редакции.

Свежесть: фильм виден в кинотеатре, пока бот видел его в репертуаре не больше SHOWING_DAYS дней назад.
Ничего не придумываем: неизвестное остаётся пустым.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta
from urllib.parse import urlencode

from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.i18n import Translatable, uk_field
from core.text import make_slug
from livemusic.models import City

# Фильм показываем в кинотеатре, пока бот видел его в репертуаре не больше SHOWING_DAYS дней назад.
SHOWING_DAYS = 7
# «Новинка»: в репертуаре Флориды впервые появился не больше NEW_DAYS дней назад.
NEW_DAYS = 7
# Репертуар кинотеатра не удавалось сверить больше STALE_DAYS дней — пометка на карточке кинотеатра.
STALE_DAYS = 7
# Сколько фактов с источниками нужно, чтобы фильм вышел на сайт без редактора.
MIN_FACTS = 2

RESERVED_SLUGS = {"dobavit", "kinoteatr", "film"}


def today() -> date:
    """Сегодня по времени Флориды. Тесты подменяют эту функцию."""
    return timezone.localdate()


class Genre(models.TextChoices):
    ACTION = "boevik", _("Боевик")
    ADVENTURE = "priklyucheniya", _("Приключения")
    ANIMATION = "multfilm", _("Мультфильм")
    COMEDY = "komediya", _("Комедия")
    DRAMA = "drama", _("Драма")
    FAMILY = "semeynyy", _("Семейный")
    FANTASY = "fentezi", _("Фэнтези")
    SCIFI = "fantastika", _("Фантастика")
    HORROR = "uzhasy", _("Ужасы")
    THRILLER = "triller", _("Триллер")
    CRIME = "kriminal", _("Криминал")
    ROMANCE = "melodrama", _("Мелодрама")
    MUSICAL = "myuzikl", _("Мюзикл и музыка")
    DOCUMENTARY = "dokumentalnyy", _("Документальный")
    HISTORY = "istoriya", _("Исторический")
    SPORT = "sport", _("Спорт")
    OTHER = "drugoe", _("Другое")


class Rating(models.TextChoices):
    """Возрастной рейтинг MPA — как в американских кинотеатрах."""

    G = "G", _("G — для всех")
    PG = "PG", _("PG — детям с родителями")
    PG13 = "PG-13", _("PG-13 — с 13 лет")
    R = "R", _("R — до 17 лет со взрослым")
    NC17 = "NC-17", _("NC-17 — с 18 лет")
    NR = "NR", _("Без рейтинга")


KIDS_RATINGS = {Rating.G, Rating.PG}
SLAVIC_LANGUAGES = {"ru", "uk"}


def title_key(title: str) -> str:
    """Ключ для поиска того же фильма: без регистра, артиклей в начале, пунктуации и года в скобках."""
    value = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode("ascii").lower()
    value = re.sub(r"\(\s*(19|20)\d\d\s*\)", " ", value)
    value = re.sub(r"\b(3d|imax|4dx|dbox|d box|rpx|xd|dolby cinema|the imax experience)\b", " ", value)
    value = re.sub(r"[^a-z0-9]+", " ", value).strip()
    value = re.sub(r"^(the|a|an) ", "", value)
    return value[:200]


class Status(models.TextChoices):
    DRAFT = "draft", "черновик"
    PUBLISHED = "published", "опубликовано"
    ARCHIVED = "archived", "в архиве"


class Origin(models.TextChoices):
    ADMIN = "admin", "редакция"
    FORM = "form", "форма на сайте"
    BOT = "bot", "бот"


class CinemaQuerySet(models.QuerySet):
    def published(self):
        return self.filter(status=Status.PUBLISHED)

    def ordered(self):
        return self.order_by(models.F("city__order").asc(nulls_last=True), "city__name", "name")


class Cinema(Translatable):
    class Role(models.TextChoices):
        OWNER = "owner", _("сотрудник кинотеатра")
        VISITOR = "visitor", _("зритель")

    name = models.CharField("название", max_length=160, help_text="AMC Disney Springs 24")
    slug = models.SlugField("адрес (латиница)", max_length=120, unique=True, blank=True,
                            help_text="Пусто — составится из названия и города")
    chain = models.CharField("сеть", max_length=60, blank=True, help_text="AMC, Regal, Cinemark… Пусто — независимый")
    description = models.TextField("описание", blank=True,
                                   help_text="По-русски, 1–2 предложения: залы, форматы (IMAX, Dolby), что особенного")
    shows_ru_uk = models.BooleanField("бывают фильмы на русском или украинском", default=False, db_index=True)
    city = models.ForeignKey(City, verbose_name="город", null=True, blank=True, on_delete=models.PROTECT,
                             related_name="cinemas")
    address = models.CharField("адрес", max_length=200, blank=True)
    lat = models.FloatField("широта", null=True, blank=True)
    lng = models.FloatField("долгота", null=True, blank=True)
    phone = models.CharField("телефон", max_length=40, blank=True)
    website = models.URLField("сайт", max_length=500, blank=True)
    showtimes_url = models.URLField("страница сеансов", max_length=500, blank=True,
                                    help_text="Где на сайте кинотеатра опубликован репертуар. Её читает бот")

    status = models.CharField("статус", max_length=10, choices=Status.choices, default=Status.DRAFT, db_index=True)
    origin = models.CharField("откуда", max_length=8, choices=Origin.choices, default=Origin.ADMIN)
    last_checked_at = models.DateField("репертуар сверен", null=True, blank=True, db_index=True,
                                       help_text="Когда бот последний раз прочитал репертуар (сайт или поиск)")
    checked_on_site = models.BooleanField("сверено с сайтом кинотеатра", default=False,
                                          help_text="Нет — последний репертуар найден поиском")
    submitter_role = models.CharField("заявитель", max_length=8, choices=Role.choices, blank=True)
    submitter_name = models.CharField("имя заявителя", max_length=120, blank=True)
    submitter_email = models.EmailField("e-mail заявителя", blank=True)
    ip_hash = models.CharField("IP (хэш)", max_length=32, blank=True, db_index=True)
    editor_note = models.TextField("заметка редакции", blank=True, help_text="Видна только в админке")
    created_at = models.DateTimeField("добавлено", default=timezone.now, db_index=True)
    updated_at = models.DateTimeField("изменено", auto_now=True)

    TRANSLATED = ("description",)
    description_uk = uk_field(description)

    objects = CinemaQuerySet.as_manager()

    class Meta:
        ordering = ["name"]
        verbose_name = "кинотеатр"
        verbose_name_plural = "кинотеатры"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            city = self.city.name_en if self.city_id else ""
            base = make_slug(f"{self.name} {city}", 100) or "kinoteatr"
            slug, n = base, 2
            while Cinema.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug, n = f"{base}-{n}", n + 1
            self.slug = slug
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return f"{reverse('cinema:list')}#{self.anchor}"

    def get_report_url(self):
        return reverse("cinema:report-cinema", args=[self.slug])

    @property
    def anchor(self) -> str:
        return f"k-{self.slug}"

    @property
    def checked_days_ago(self) -> int | None:
        return (today() - self.last_checked_at).days if self.last_checked_at else None

    @property
    def is_stale(self) -> bool:
        days = self.checked_days_ago
        return days is None or days > STALE_DAYS

    @property
    def point_is_exact(self) -> bool:
        return self.lat is not None and self.lng is not None

    @property
    def point(self) -> tuple[float, float] | None:
        if self.point_is_exact:
            return (self.lat, self.lng)
        if self.city_id and self.city.lat is not None and self.city.lng is not None:
            return (self.city.lat, self.city.lng)
        return None

    @property
    def route_url(self) -> str:
        from urllib.parse import quote

        if self.point_is_exact:
            target = f"{self.lat},{self.lng}"
        elif self.address:
            target = self.address if not self.city_id else f"{self.address}, {self.city.name_en}, FL"
        else:
            return ""
        return f"https://www.google.com/maps/dir/?api=1&destination={quote(target)}"

    @property
    def phone_href(self) -> str:
        digits = "".join(ch for ch in self.phone if ch.isdigit() or ch == "+")
        return f"tel:{digits}" if digits else ""

    @property
    def domain(self) -> str:
        return self.website.split("://", 1)[-1].split("/", 1)[0].removeprefix("www.") if self.website else ""

    @property
    def tickets_url(self) -> str:
        return self.showtimes_url or self.website

    @property
    def uk_ready(self) -> bool:
        return all(getattr(self, f"{name}_uk") for name in self.TRANSLATED if getattr(self, name))


class CinemaSubmission(Cinema):
    """Заявки с сайта и находки бота: отдельная очередь в админке."""

    class Meta:
        proxy = True
        verbose_name = "новый кинотеатр (заявка или находка бота)"
        verbose_name_plural = "новые кинотеатры (заявки и находки бота)"


class FilmQuerySet(models.QuerySet):
    def published(self):
        return self.filter(status=Status.PUBLISHED)

    def now_showing(self, on: date | None = None):
        """На сайте: опубликованы и идут хотя бы в одном опубликованном кинотеатре."""
        border = (on or today()) - timedelta(days=SHOWING_DAYS)
        return self.published().filter(showings__last_seen__gte=border,
                                       showings__cinema__status=Status.PUBLISHED).distinct()


class Film(Translatable):
    title = models.CharField("название по-русски", max_length=200,
                             help_text="Как фильм назывался в русском прокате; нет — понятный перевод")
    original_title = models.CharField("оригинальное название", max_length=200,
                                      help_text="Как в американском прокате: так фильм называется в кинотеатрах")
    match_key = models.CharField("ключ сравнения", max_length=200, db_index=True, editable=False)
    slug = models.SlugField("адрес (латиница)", max_length=120, unique=True, blank=True)
    year = models.PositiveSmallIntegerField("год", null=True, blank=True)
    runtime_min = models.PositiveSmallIntegerField("длительность, мин", null=True, blank=True)
    rating = models.CharField("рейтинг MPA", max_length=6, choices=Rating.choices, blank=True, db_index=True)
    genres = models.JSONField("жанры", default=list, blank=True, help_text="Коды жанров, первый — основной")
    director = models.CharField("режиссёр", max_length=200, blank=True)
    cast = models.CharField("в ролях", max_length=300, blank=True)
    countries = models.CharField("страна", max_length=120, blank=True)
    language = models.CharField("язык оригинала", max_length=8, blank=True, db_index=True,
                                help_text="Код: en, ru, uk, es…")
    description = models.TextField("описание", blank=True,
                                   help_text="По-русски, 3–4 предложения, без спойлеров: о чём фильм и почему его ждали")
    facts = models.JSONField("интересные факты", default=list, blank=True,
                             help_text='Список: [{"text": "…", "source": "https://…"}]. У каждого факта — источник')
    facts_text = models.TextField("факты (для перевода)", blank=True, editable=False,
                                  help_text="Тексты фактов по одному на строку — их переводит core/translation")
    trailer_url = models.URLField("трейлер", max_length=500, blank=True)
    poster_url = models.URLField("постер", max_length=500, blank=True,
                                 help_text="Бот берёт постер из статьи Википедии о фильме; можно заменить своим")
    media_checked_at = models.DateField("постер и трейлер проверены", null=True, blank=True, editable=False,
                                        help_text="Когда бот последний раз искал постер и проверял трейлер")

    status = models.CharField("статус", max_length=10, choices=Status.choices, default=Status.DRAFT, db_index=True)
    origin = models.CharField("откуда", max_length=8, choices=Origin.choices, default=Origin.ADMIN)
    reviewed = models.BooleanField("проверено редакцией", default=False, db_index=True,
                                   help_text="Описание и факты прочитал редактор")
    enriched_at = models.DateTimeField("описание собрано ботом", null=True, blank=True,
                                       help_text="Пусто — бот соберёт описание и факты при следующем проходе")
    enrich_attempts = models.PositiveSmallIntegerField("попыток собрать описание", default=0)
    editor_note = models.TextField("заметка редакции", blank=True)
    created_at = models.DateTimeField("добавлено", default=timezone.now, db_index=True)
    updated_at = models.DateTimeField("изменено", auto_now=True)

    TRANSLATED = ("title", "description", "facts_text")
    title_uk = uk_field(title)
    description_uk = uk_field(description)
    facts_text_uk = uk_field(facts_text)

    objects = FilmQuerySet.as_manager()

    class Meta:
        ordering = ["title"]
        verbose_name = "фильм"
        verbose_name_plural = "фильмы"

    def __str__(self):
        return f"{self.title} ({self.original_title})" if self.original_title and self.original_title != self.title \
            else self.title

    def save(self, *args, **kwargs):
        self.match_key = title_key(self.original_title or self.title)
        self.facts = [f for f in (self.facts or []) if isinstance(f, dict) and (f.get("text") or "").strip()]
        self.facts_text = "\n".join(" ".join(f["text"].split()) for f in self.facts)
        if not self.slug:
            base = make_slug(f"{self.original_title or self.title} {self.year or ''}", 100) or "film"
            slug, n = base, 2
            while Film.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug, n = f"{base}-{n}", n + 1
            self.slug = slug
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return f"{reverse('cinema:list')}#{self.anchor}"

    @property
    def trailer_search_url(self):
        """Поиск трейлера на YouTube — когда проверенной ссылки на трейлер нет."""
        query = " ".join(str(x) for x in (self.original_title or self.title, self.year or "", "official trailer") if x)
        return "https://www.youtube.com/results?" + urlencode({"search_query": query})

    def get_report_url(self):
        return reverse("cinema:report-film", args=[self.slug])

    @property
    def anchor(self) -> str:
        return f"f-{self.slug}"

    @property
    def genre_labels(self) -> list[str]:
        return [str(Genre(code).label) for code in self.genres or [] if code in Genre.values]

    @property
    def rating_label(self) -> str:
        return Rating(self.rating).label if self.rating in Rating.values else ""

    @property
    def runtime_text(self) -> str:
        if not self.runtime_min:
            return ""
        hours, minutes = divmod(self.runtime_min, 60)
        if hours:
            return _("%(h)s ч %(m)02d мин") % {"h": hours, "m": minutes}
        return _("%(m)s мин") % {"m": minutes}

    @property
    def is_for_kids(self) -> bool:
        return self.rating in KIDS_RATINGS or bool({Genre.ANIMATION, Genre.FAMILY} & set(self.genres or []))

    @property
    def is_slavic(self) -> bool:
        return self.language in SLAVIC_LANGUAGES

    def localized_facts(self) -> list[dict]:
        """Факты на языке страницы: перевод — построчно из facts_text_uk, если число строк совпало."""
        facts = [dict(f) for f in self.facts or []]
        translated = (self.loc("facts_text") or "").split("\n")
        if len(translated) == len(facts):
            for fact, text in zip(facts, translated):
                fact["text"] = text
        for fact in facts:
            source = fact.get("source") or ""
            fact["domain"] = source.split("://", 1)[-1].split("/", 1)[0].removeprefix("www.") if source else ""
        return facts

    @property
    def uk_ready(self) -> bool:
        return all(getattr(self, f"{name}_uk") for name in self.TRANSLATED if getattr(self, name))


class ShowingQuerySet(models.QuerySet):
    def current(self, on: date | None = None):
        return self.filter(last_seen__gte=(on or today()) - timedelta(days=SHOWING_DAYS))


class Showing(models.Model):
    """Фильм в репертуаре кинотеатра: когда бот впервые и последний раз его там видел."""

    class Method(models.TextChoices):
        SITE = "site", "сайт кинотеатра"
        SEARCH = "search", "поиск"
        EDITOR = "editor", "редакция"

    cinema = models.ForeignKey(Cinema, verbose_name="кинотеатр", on_delete=models.CASCADE, related_name="showings")
    film = models.ForeignKey(Film, verbose_name="фильм", on_delete=models.CASCADE, related_name="showings")
    first_seen = models.DateField("впервые в репертуаре", default=today)
    last_seen = models.DateField("последний раз в репертуаре", default=today, db_index=True)
    times_text = models.CharField("сеансы", max_length=300, blank=True,
                                  help_text="Как на сайте кинотеатра: «пт–вс 12:40, 16:10, 19:30»")
    formats = models.CharField("форматы", max_length=100, blank=True, help_text="IMAX, 3D, Dolby Cinema…")
    language_note = models.CharField("язык показа", max_length=100, blank=True,
                                     help_text="«на русском», «с английскими субтитрами» — только если сказано")
    method = models.CharField("откуда", max_length=8, choices=Method.choices, default=Method.SITE)
    source_url = models.URLField("источник", max_length=500, blank=True)

    objects = ShowingQuerySet.as_manager()

    class Meta:
        ordering = ["cinema__name"]
        constraints = [models.UniqueConstraint(fields=["cinema", "film"], name="cinema_showing_unique")]
        verbose_name = "показ (фильм в кинотеатре)"
        verbose_name_plural = "репертуар (фильмы в кинотеатрах)"

    def __str__(self):
        return f"{self.film} — {self.cinema}"


class RepertoireCheck(models.Model):
    """Запись бота (cinema_collect): что он прочитал на сайте кинотеатра или нашёл поиском."""

    class Method(models.TextChoices):
        SITE = "site", "сайт кинотеатра"
        SEARCH = "search", "поиск"

    class Result(models.TextChoices):
        OK = "ok", "репертуар прочитан"
        NO_INFO = "no_info", "фильмов на странице не нашли"
        FAILED = "failed", "не удалось прочитать"

    cinema = models.ForeignKey(Cinema, verbose_name="кинотеатр", on_delete=models.CASCADE, related_name="checks")
    created_at = models.DateTimeField("когда", default=timezone.now, db_index=True)
    method = models.CharField("как", max_length=8, choices=Method.choices, default=Method.SITE)
    url = models.URLField("страница", max_length=500, blank=True)
    result = models.CharField("результат", max_length=8, choices=Result.choices, db_index=True)
    found = models.JSONField("что нашёл бот", default=list, blank=True)
    page_hash = models.CharField("хэш текста страницы", max_length=40, blank=True)
    note = models.TextField("пояснение", blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "проверка бота"
        verbose_name_plural = "проверки бота (кино)"

    def __str__(self):
        return f"{self.cinema} · {self.get_result_display()}"


class Report(models.Model):
    """«Сообщить об ошибке» — с карточки фильма или кинотеатра."""

    class Reason(models.TextChoices):
        NOT_SHOWING = "not_showing", _("Фильм здесь больше не идёт")
        FACTS = "facts", _("Ошибка в описании или фактах")
        CLOSED = "closed", _("Кинотеатр закрылся")
        ERROR = "error", _("Другая ошибка")

    class Status(models.TextChoices):
        NEW = "new", "новое"
        DONE = "done", "разобрано"

    film = models.ForeignKey(Film, verbose_name="фильм", null=True, blank=True, on_delete=models.CASCADE,
                             related_name="reports")
    cinema = models.ForeignKey(Cinema, verbose_name="кинотеатр", null=True, blank=True, on_delete=models.CASCADE,
                               related_name="reports")
    reason = models.CharField("что не так", max_length=12, choices=Reason.choices, default=Reason.FACTS)
    comment = models.TextField("комментарий", max_length=1000, blank=True)
    contact = models.CharField("как связаться", max_length=200, blank=True)
    status = models.CharField("статус", max_length=6, choices=Status.choices, default=Status.NEW, db_index=True)
    ip_hash = models.CharField("IP (хэш)", max_length=32, blank=True, db_index=True)
    created_at = models.DateTimeField("получено", default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "сообщение об ошибке"
        verbose_name_plural = "сообщения об ошибках (кино)"

    def __str__(self):
        return f"{self.film or self.cinema} · {self.get_reason_display()}"
