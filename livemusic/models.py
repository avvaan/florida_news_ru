"""«Живая музыка»: рестораны, бары и кафе по всей Флориде, где музыка играет регулярно.

Разовые концерты и фестивали — в «Афише» (events). Здесь — места с постоянной программой
(«по пятницам и субботам с 19:00 джазовое трио»).

Расписание заведений быстро устаревает, поэтому у каждой записи есть дата проверки и ссылка на источник,
а свежесть видна на странице (пороги — STALE_DAYS и HIDE_DAYS). Заведение публикует только редактор
(draft → published). Всё, что неизвестно, остаётся пустым и показывается как «не указано»: ни жанра,
ни времени, ни цен мы не придумываем.
"""

from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _, pgettext_lazy

from core.i18n import Translatable, uk_field
from core.text import make_slug

# Пороги свежести (решение владельца может поменять их здесь):
# проверяли больше STALE_DAYS дней назад — карточка с пометкой «расписание могло измениться»
# и не попадает в «Сегодня вечером»; больше HIDE_DAYS — заведение уходит с сайта в очередь «пора проверить».
STALE_DAYS = 30
HIDE_DAYS = 90


def today() -> date:
    """Сегодняшняя дата по времени Флориды (TIME_ZONE = America/New_York). Тесты подменяют эту функцию."""
    return timezone.localdate()


class Kind(models.TextChoices):
    RESTAURANT = "restoran", _("Ресторан")
    BAR = "bar", _("Бар или паб")
    CAFE = "kafe", _("Кафе или кофейня")
    BREWERY = "pivovarnya", _("Пивоварня")
    LOUNGE = "lounge", _("Лаунж")
    OTHER = "drugoe", _("Другое")


class Genre(models.TextChoices):
    """Основной жанр. Значение — латиницей: пригодится для будущих страниц /zhivaya-muzyka/<жанр>/."""

    JAZZ = "dzhaz", _("Джаз")
    BLUES = "blyuz", _("Блюз")
    ROCK = "rok", _("Рок")
    COVERS = "kavery", _("Каверы и поп")
    LATIN = "latino", _("Латиноамериканская")
    ACOUSTIC = "akustika", _("Акустика")
    COUNTRY = "kantri", _("Кантри")
    PIANO = "fortepiano", _("Фортепиано")
    FOLK = "folk", _("Фолк и этническая")
    MIXED = "raznoe", _("Разные жанры")
    OTHER = "drugoe", _("Другое")


# Дни недели: (код в адресе, CSV и API; поле модели; короткая подпись; полная подпись). Порядок — с понедельника,
# индекс совпадает с date.weekday().
DAYS = [
    ("mon", "on_mon", pgettext_lazy("день недели, коротко", "пн"), _("понедельник")),
    ("tue", "on_tue", pgettext_lazy("день недели, коротко", "вт"), _("вторник")),
    ("wed", "on_wed", pgettext_lazy("день недели, коротко", "ср"), _("среда")),
    ("thu", "on_thu", pgettext_lazy("день недели, коротко", "чт"), _("четверг")),
    ("fri", "on_fri", pgettext_lazy("день недели, коротко", "пт"), _("пятница")),
    ("sat", "on_sat", pgettext_lazy("день недели, коротко", "сб"), _("суббота")),
    ("sun", "on_sun", pgettext_lazy("день недели, коротко", "вс"), _("воскресенье")),
]
DAY_CODES = [code for code, _f, _s, _l in DAYS]
DAY_FIELDS = {code: field for code, field, _s, _l in DAYS}

class Region(models.TextChoices):
    """Части штата — для фильтра на странице и порядка городов. Значение пригодится для будущих адресов."""

    SOUTH = "yug", _("Южная Флорида")
    CENTRAL = "tsentr", _("Центральная Флорида")
    WEST = "zapad", _("Тампа и западное побережье")
    NORTH = "sever", _("Северная Флорида")


# Адреса внутри /zhivaya-muzyka/, которые не могут стать адресом города (страницы городов появятся позже).
RESERVED_SLUGS = {"dobavit", "mesto", *Genre.values, *Region.values}


def day_code(value: date) -> str:
    return DAY_CODES[value.weekday()]


class City(Translatable):
    """Свой справочник городов, а не kids.City: город для баров не должен появляться в фильтрах «Детям»."""

    name = models.CharField("название", max_length=60, help_text="Орландо")
    name_en = models.CharField("по-английски", max_length=60, help_text="Orlando — для импорта из CSV")
    name_locative = models.CharField("где? (в Орландо)", max_length=80,
                                     help_text="Для заголовков будущих страниц городов: «Живая музыка в Орландо»")
    slug = models.SlugField("адрес (латиница)", max_length=60, unique=True)
    region = models.CharField("часть штата", max_length=8, choices=Region.choices, default=Region.CENTRAL,
                              db_index=True)
    lat = models.FloatField("широта", null=True, blank=True)
    lng = models.FloatField("долгота", null=True, blank=True)
    order = models.PositiveSmallIntegerField("порядок", default=0)
    is_active = models.BooleanField("показывать", default=True)

    TRANSLATED = ("name", "name_locative")
    name_uk = uk_field(name)
    name_locative_uk = uk_field(name_locative)

    class Meta:
        ordering = ["order", "name"]
        verbose_name = "город"
        verbose_name_plural = "города (живая музыка и «где поесть»)"

    def __str__(self):
        return self.name

    def clean(self):
        if self.slug in RESERVED_SLUGS:
            raise ValidationError({"slug": f"Адрес «{self.slug}» занят служебной страницей или жанром."})


class VenueQuerySet(models.QuerySet):
    def published(self):
        return self.filter(status=Venue.Status.PUBLISHED)

    def verified_since(self, days: int, on: date | None = None):
        """Проверены не раньше чем days дней назад (граница включительно)."""
        return self.filter(last_verified_at__gte=(on or today()) - timedelta(days=days))

    def visible(self, on: date | None = None):
        """На сайте: опубликованы и проверены не больше HIDE_DAYS дней назад."""
        return self.published().verified_since(HIDE_DAYS, on)

    def due(self, days: int = HIDE_DAYS, on: date | None = None):
        """Не проверялись больше days дней (или ни разу) — очередь «пора проверить»."""
        border = (on or today()) - timedelta(days=days)
        return self.filter(models.Q(last_verified_at__isnull=True) | models.Q(last_verified_at__lt=border))

    def plays_on(self, code: str):
        return self.filter(**{DAY_FIELDS[code]: True})

    def ordered(self):
        return self.order_by(models.F("city__order").asc(nulls_last=True), "name")


class Venue(Translatable):
    class Status(models.TextChoices):
        DRAFT = "draft", "черновик"
        PUBLISHED = "published", "опубликовано"
        ARCHIVED = "archived", "в архиве"

    class Origin(models.TextChoices):
        ADMIN = "admin", "редакция"
        FORM = "form", "форма на сайте"
        IMPORT = "import", "импорт CSV"
        API = "api", "API (помощник)"
        BOT = "bot", "бот (поиск)"

    class VerifiedBy(models.TextChoices):
        EDITOR = "editor", "редакция"
        BOT = "bot", "бот: сверено с сайтом заведения"

    class Role(models.TextChoices):
        OWNER = "owner", _("владелец или сотрудник заведения")
        VISITOR = "visitor", _("посетитель")

    name = models.CharField("название", max_length=160)
    slug = models.SlugField("адрес (латиница)", max_length=120, unique=True, blank=True,
                            help_text="Пусто — составится из названия и города")
    kind = models.CharField("тип заведения", max_length=12, choices=Kind.choices, db_index=True)
    genre = models.CharField("жанр", max_length=12, choices=Genre.choices, blank=True, db_index=True,
                             help_text="Основной жанр. Неизвестно — оставьте пустым («не указано»)")
    ru_uk_music = models.BooleanField("бывает музыка на русском или украинском", default=False, db_index=True)
    description = models.TextField("описание", blank=True,
                                   help_text="По-русски, 1–3 предложения: что за место и какая музыка")

    # Расписание в двух видах: дни недели — для фильтра и «Сегодня вечером», текст — для подробностей.
    on_mon = models.BooleanField("пн", default=False)
    on_tue = models.BooleanField("вт", default=False)
    on_wed = models.BooleanField("ср", default=False)
    on_thu = models.BooleanField("чт", default=False)
    on_fri = models.BooleanField("пт", default=False)
    on_sat = models.BooleanField("сб", default=False)
    on_sun = models.BooleanField("вс", default=False)
    starts_at = models.TimeField("музыка обычно начинается", null=True, blank=True,
                                 help_text="Если в разные дни по-разному — оставьте пустым и напишите в расписании")
    schedule_text = models.TextField("расписание", blank=True,
                                     help_text="Свободный текст, только проверенное: «пт–сб с 19:00, "
                                               "по воскресеньям бранч с гитаристом»")
    cover_text = models.CharField("плата за вход", max_length=200, blank=True,
                                  help_text="Только если известна: «бесплатно», «$10», «минимальный заказ $25»")

    city = models.ForeignKey(City, verbose_name="город", null=True, blank=True, on_delete=models.PROTECT,
                             related_name="venues")
    address = models.CharField("адрес", max_length=200, blank=True)
    lat = models.FloatField("широта", null=True, blank=True)
    lng = models.FloatField("долгота", null=True, blank=True)

    phone = models.CharField("телефон", max_length=40, blank=True)
    website = models.URLField("сайт", max_length=500, blank=True)
    instagram = models.URLField("Instagram", max_length=300, blank=True)
    facebook = models.URLField("Facebook", max_length=300, blank=True)

    source_url = models.URLField("источник расписания", max_length=500, blank=True,
                                 help_text="Где расписание можно перепроверить: сайт заведения или его соцсеть")
    last_verified_at = models.DateField("проверено", null=True, blank=True, db_index=True)
    verified_by = models.CharField("кто проверил", max_length=8, choices=VerifiedBy.choices, default=VerifiedBy.EDITOR,
                                   help_text="Бот ставит «сверено с сайтом», только если расписание на сайте заведения "
                                             "совпало с карточкой")
    status = models.CharField("статус", max_length=10, choices=Status.choices, default=Status.DRAFT, db_index=True)

    origin = models.CharField("откуда", max_length=8, choices=Origin.choices, default=Origin.ADMIN)
    submitter_role = models.CharField("заявитель", max_length=8, choices=Role.choices, blank=True)
    submitter_name = models.CharField("имя заявителя", max_length=120, blank=True)
    submitter_email = models.EmailField("e-mail заявителя", blank=True)
    ip_hash = models.CharField("IP (хэш)", max_length=32, blank=True, db_index=True)
    editor_note = models.TextField("заметка редакции", blank=True, help_text="Видна только в админке")
    created_at = models.DateTimeField("добавлено", default=timezone.now, db_index=True)
    updated_at = models.DateTimeField("изменено", auto_now=True)

    TRANSLATED = ("schedule_text", "description", "cover_text")
    schedule_text_uk = uk_field(schedule_text)
    description_uk = uk_field(description)
    cover_text_uk = uk_field(cover_text)

    objects = VenueQuerySet.as_manager()

    class Meta:
        ordering = ["name"]
        verbose_name = "заведение с живой музыкой"
        verbose_name_plural = "заведения с живой музыкой"

    def __str__(self):
        return self.name

    def clean(self):
        if self.status == self.Status.PUBLISHED and self.city_id is None:
            raise ValidationError({"city": "Для публикации укажите город."})

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = self.unique_slug()
        super().save(*args, **kwargs)

    def unique_slug(self) -> str:
        city = self.city.name_en if self.city_id else ""
        base = make_slug(f"{self.name} {city}", 100) or "mesto"
        slug, n = base, 2
        while Venue.objects.filter(slug=slug).exclude(pk=self.pk).exists():
            slug, n = f"{base}-{n}", n + 1
        return slug

    def get_absolute_url(self):
        """Своих страниц у заведений пока нет — ссылка ведёт к карточке в общем списке."""
        return f"{reverse('livemusic:list')}#{self.anchor}"

    def get_report_url(self):
        return reverse("livemusic:report", args=[self.slug])

    # --- свежесть ---

    @property
    def verified_days_ago(self) -> int | None:
        return (today() - self.last_verified_at).days if self.last_verified_at else None

    @property
    def is_fresh(self) -> bool:
        """Проверено не больше STALE_DAYS дней назад: можно звать в «Сегодня вечером»."""
        days = self.verified_days_ago
        return days is not None and days <= STALE_DAYS

    @property
    def is_visible(self) -> bool:
        days = self.verified_days_ago
        return self.status == self.Status.PUBLISHED and days is not None and days <= HIDE_DAYS

    # --- для шаблонов ---

    @property
    def anchor(self) -> str:
        return f"v-{self.slug}"

    @property
    def kind_label(self) -> str:
        return Kind(self.kind).label if self.kind in Kind.values else ""

    @property
    def genre_label(self) -> str:
        return Genre(self.genre).label if self.genre in Genre.values else ""

    @property
    def day_codes(self) -> list[str]:
        return [code for code, field, _s, _l in DAYS if getattr(self, field)]

    @property
    def days_text(self) -> str:
        """«пт, сб», «вт–сб» (три дня подряд и больше — диапазоном), «каждый день»; пусто — дни неизвестны."""
        flags = [bool(getattr(self, field)) for _c, field, _s, _l in DAYS]
        if all(flags):
            return str(_("каждый день"))
        runs, start = [], None
        for n, on in enumerate([*flags, False]):
            if on and start is None:
                start = n
            elif not on and start is not None:
                runs.append((start, n - 1))
                start = None
        parts = []
        for first, last in runs:
            if last - first >= 2:
                parts.append(f"{DAYS[first][2]}–{DAYS[last][2]}")
            else:
                parts.extend(str(DAYS[n][2]) for n in range(first, last + 1))
        return ", ".join(parts)

    def plays_on(self, value: date) -> bool:
        return getattr(self, DAY_FIELDS[day_code(value)])

    @property
    def point(self) -> tuple[float, float] | None:
        """Координаты для «Рядом со мной»: свои, иначе центр города."""
        if self.point_is_exact:
            return (self.lat, self.lng)
        if self.city_id and self.city.lat is not None and self.city.lng is not None:
            return (self.city.lat, self.city.lng)
        return None

    @property
    def point_is_exact(self) -> bool:
        return self.lat is not None and self.lng is not None

    @property
    def route_url(self) -> str:
        """Маршрут в Google Картах (открывается в приложении карт на телефоне)."""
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
    def uk_ready(self) -> bool:
        """Все заполненные переводимые поля переведены (или переводить нечего)."""
        return all(getattr(self, f"{name}_uk") for name in self.TRANSLATED if getattr(self, name))


class Submission(Venue):
    """Заявки с сайта («Добавить заведение»): отдельная очередь в админке."""

    class Meta:
        proxy = True
        verbose_name = "заявка с сайта"
        verbose_name_plural = "заявки с сайта (живая музыка)"


class ScheduleCheck(models.Model):
    """Запись бота (livemusic_collect): что он прочитал на сайте заведения или нашёл поиском."""

    class Method(models.TextChoices):
        SITE = "site", "сайт заведения"
        SEARCH = "search", "поиск (Perplexity)"

    class Result(models.TextChoices):
        SAME = "same", "совпадает — дата проверки обновлена"
        CHANGED = "changed", "на сайте другое расписание"
        NO_INFO = "no_info", "расписания музыки на странице не нашли"
        FAILED = "failed", "не удалось прочитать"
        NEW = "new", "новое место — черновик"

    class Status(models.TextChoices):
        NEW = "new", "ждёт редакцию"
        APPLIED = "applied", "применено"
        DISMISSED = "dismissed", "отклонено"
        INFO = "info", "для сведения"

    venue = models.ForeignKey(Venue, verbose_name="заведение", on_delete=models.CASCADE, related_name="checks")
    created_at = models.DateTimeField("когда", default=timezone.now, db_index=True)
    method = models.CharField("как", max_length=8, choices=Method.choices, default=Method.SITE)
    url = models.URLField("страница", max_length=500, blank=True)
    result = models.CharField("результат", max_length=8, choices=Result.choices, db_index=True)
    found = models.JSONField("что нашёл бот", default=dict, blank=True)
    evidence = models.TextField("цитата со страницы", blank=True)
    page_hash = models.CharField("хэш текста страницы", max_length=40, blank=True)
    note = models.TextField("пояснение", blank=True)
    status = models.CharField("статус", max_length=10, choices=Status.choices, default=Status.INFO, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "проверка бота"
        verbose_name_plural = "проверки бота (живая музыка)"

    def __str__(self):
        return f"{self.venue} · {self.get_result_display()}"


class VenueReport(models.Model):
    """«Сообщить об ошибке» с карточки заведения."""

    class Reason(models.TextChoices):
        SCHEDULE = "schedule", _("Расписание изменилось")
        NO_MUSIC = "no_music", _("Музыки больше нет")
        CLOSED = "closed", _("Заведение закрылось")
        ERROR = "error", _("Другая ошибка в данных")

    class Status(models.TextChoices):
        NEW = "new", "новое"
        DONE = "done", "разобрано"

    venue = models.ForeignKey(Venue, verbose_name="заведение", on_delete=models.CASCADE, related_name="reports")
    reason = models.CharField("что не так", max_length=10, choices=Reason.choices, default=Reason.SCHEDULE)
    comment = models.TextField("комментарий", max_length=1000, blank=True)
    contact = models.CharField("как связаться", max_length=200, blank=True)
    status = models.CharField("статус", max_length=6, choices=Status.choices, default=Status.NEW, db_index=True)
    ip_hash = models.CharField("IP (хэш)", max_length=32, blank=True, db_index=True)
    created_at = models.DateTimeField("получено", default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "сообщение об ошибке"
        verbose_name_plural = "сообщения об ошибках (живая музыка)"

    def __str__(self):
        return f"{self.venue} · {self.get_reason_display()}"
