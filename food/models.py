"""«Где поесть»: рестораны и кафе по всей Флориде с подбором по поводу — перекусить, деловая встреча, свидание…

Устроено как «Живая музыка» (livemusic): ресторан публикует редактор (draft → published), у каждой карточки
дата проверки и источник, свежесть видна на странице (STALE_DAYS, HIDE_DAYS). Описание — по-русски, своими
словами; украинскую версию делает автоперевод (translate_content). Неизвестное — пусто и «не указано»:
ни цен, ни часов, ни поводов не придумываем. Города — общий справочник livemusic.City (вся Флорида).
"""

from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.i18n import Translatable, uk_field
from core.text import make_slug

# Рестораны меняются реже, чем программа музыки: пометка «информация могла устареть» — через полгода,
# с сайта — через год без проверки (в админке — «пора проверить»).
STALE_DAYS = 180
HIDE_DAYS = 365


def today() -> date:
    """Сегодня по времени Флориды. Тесты подменяют эту функцию."""
    return timezone.localdate()


# Поводы: (код в адресе, CSV и API; поле модели; подпись). Порядок — как в фильтре на странице.
OCCASIONS = [
    ("perekusit", "for_snack", _("Просто перекусить")),
    ("zavtrak", "for_breakfast", _("Завтрак и бранч")),
    ("delovaya-vstrecha", "for_business", _("Деловая встреча")),
    ("svidanie", "for_date", _("Свидание")),
    ("s-detmi", "for_kids", _("С детьми")),
    ("kompaniya", "for_group", _("Большой компанией")),
    ("prazdnik", "for_party", _("Праздник и банкет")),
]
OCCASION_CODES = [code for code, _f, _l in OCCASIONS]
OCCASION_FIELDS = {code: field for code, field, _l in OCCASIONS}


class Cuisine(models.TextChoices):
    EAST_EUROPE = "vostochnaya-evropa", _("Восточноевропейская")
    CAUCASUS = "kavkazskaya", _("Грузинская и кавказская")
    AMERICAN = "amerikanskaya", _("Американская")
    ITALIAN = "italyanskaya", _("Итальянская")
    LATIN = "latinskaya", _("Латиноамериканская")
    ASIAN = "aziatskaya", _("Азиатская")
    SEAFOOD = "moreprodukty", _("Морепродукты")
    STEAK = "steyki", _("Стейки и гриль")
    CAFE = "kofe", _("Кофе и выпечка")
    OTHER = "drugaya", _("Другая")


class Price(models.TextChoices):
    CHEAP = "1", "$"
    MID = "2", "$$"
    HIGH = "3", "$$$"
    LUX = "4", "$$$$"


PRICE_HINTS = {"1": _("недорого"), "2": _("средние цены"), "3": _("дорого"), "4": _("очень дорого")}


class RestaurantQuerySet(models.QuerySet):
    def published(self):
        return self.filter(status=Restaurant.Status.PUBLISHED)

    def verified_since(self, days: int, on: date | None = None):
        return self.filter(last_verified_at__gte=(on or today()) - timedelta(days=days))

    def visible(self, on: date | None = None):
        """На сайте: опубликованы и проверены не больше HIDE_DAYS дней назад."""
        return self.published().verified_since(HIDE_DAYS, on)

    def due(self, days: int = HIDE_DAYS, on: date | None = None):
        border = (on or today()) - timedelta(days=days)
        return self.filter(models.Q(last_verified_at__isnull=True) | models.Q(last_verified_at__lt=border))

    def for_occasion(self, code: str):
        return self.filter(**{OCCASION_FIELDS[code]: True})

    def ordered(self):
        return self.order_by(models.F("city__order").asc(nulls_last=True), "name")


class Restaurant(Translatable):
    class Status(models.TextChoices):
        DRAFT = "draft", "черновик"
        PUBLISHED = "published", "опубликовано"
        ARCHIVED = "archived", "в архиве"

    class Origin(models.TextChoices):
        ADMIN = "admin", "редакция"
        FORM = "form", "форма на сайте"
        IMPORT = "import", "импорт CSV"
        API = "api", "API (помощник)"
        BOT = "bot", "бот (поиск и сайт ресторана)"

    class VerifiedBy(models.TextChoices):
        EDITOR = "editor", "редакция"
        BOT = "bot", "бот: сверено с сайтом ресторана"

    class Role(models.TextChoices):
        OWNER = "owner", _("владелец или сотрудник ресторана")
        GUEST = "guest", _("гость")

    name = models.CharField("название", max_length=160)
    slug = models.SlugField("адрес (латиница)", max_length=120, unique=True, blank=True,
                            help_text="Пусто — составится из названия и города")
    cuisine = models.CharField("кухня", max_length=20, choices=Cuisine.choices, blank=True, db_index=True)
    price = models.CharField("цены", max_length=1, choices=Price.choices, blank=True,
                             help_text="Неизвестно — оставьте пустым")
    speaks_ru_uk = models.BooleanField("говорят по-русски или по-украински", default=False, db_index=True)
    description = models.TextField("описание", blank=True,
                                   help_text="По-русски, своими словами, 2–4 предложения: что за место, чем хорошо, "
                                             "для какого повода. Без рекламных обещаний")

    for_snack = models.BooleanField("просто перекусить", default=False)
    for_breakfast = models.BooleanField("завтрак и бранч", default=False)
    for_business = models.BooleanField("деловая встреча", default=False)
    for_date = models.BooleanField("свидание", default=False)
    for_kids = models.BooleanField("с детьми", default=False)
    for_group = models.BooleanField("большой компанией", default=False)
    for_party = models.BooleanField("праздник и банкет", default=False)

    hours_text = models.CharField("часы работы", max_length=300, blank=True,
                                  help_text="Как на сайте ресторана: «ежедневно 11:00–22:00». Неизвестно — пусто")

    city = models.ForeignKey("livemusic.City", verbose_name="город", null=True, blank=True, on_delete=models.PROTECT,
                             related_name="restaurants")
    address = models.CharField("адрес", max_length=200, blank=True)
    lat = models.FloatField("широта", null=True, blank=True)
    lng = models.FloatField("долгота", null=True, blank=True)

    phone = models.CharField("телефон", max_length=40, blank=True)
    website = models.URLField("сайт", max_length=500, blank=True)
    instagram = models.URLField("Instagram", max_length=300, blank=True)
    facebook = models.URLField("Facebook", max_length=300, blank=True)

    source_url = models.URLField("источник", max_length=500, blank=True,
                                 help_text="Где данные можно перепроверить: сайт ресторана или его страница")
    last_verified_at = models.DateField("проверено", null=True, blank=True, db_index=True)
    verified_by = models.CharField("кто проверил", max_length=8, choices=VerifiedBy.choices, default=VerifiedBy.EDITOR)
    status = models.CharField("статус", max_length=10, choices=Status.choices, default=Status.DRAFT, db_index=True)

    origin = models.CharField("откуда", max_length=8, choices=Origin.choices, default=Origin.ADMIN)
    submitter_role = models.CharField("заявитель", max_length=8, choices=Role.choices, blank=True)
    submitter_name = models.CharField("имя заявителя", max_length=120, blank=True)
    submitter_email = models.EmailField("e-mail заявителя", blank=True)
    ip_hash = models.CharField("IP (хэш)", max_length=32, blank=True, db_index=True)
    editor_note = models.TextField("заметка редакции", blank=True, help_text="Видна только в админке")
    created_at = models.DateTimeField("добавлено", default=timezone.now, db_index=True)
    updated_at = models.DateTimeField("изменено", auto_now=True)

    TRANSLATED = ("description", "hours_text")
    description_uk = uk_field(description)
    hours_text_uk = uk_field(hours_text)

    objects = RestaurantQuerySet.as_manager()

    class Meta:
        ordering = ["name"]
        verbose_name = "ресторан или кафе"
        verbose_name_plural = "рестораны и кафе"

    def __str__(self):
        return self.name

    def clean(self):
        if self.status == self.Status.PUBLISHED:
            errors = {}
            if self.city_id is None:
                errors["city"] = "Для публикации укажите город."
            if not self.description.strip():
                errors["description"] = "Для публикации нужно описание: в разделе это главное."
            if errors:
                raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = self.unique_slug()
        super().save(*args, **kwargs)

    def unique_slug(self) -> str:
        city = self.city.name_en if self.city_id else ""
        base = make_slug(f"{self.name} {city}", 100) or "restoran"
        slug, n = base, 2
        while Restaurant.objects.filter(slug=slug).exclude(pk=self.pk).exists():
            slug, n = f"{base}-{n}", n + 1
        return slug

    def get_absolute_url(self):
        """Своих страниц у ресторанов пока нет — ссылка ведёт к карточке в общем списке."""
        return f"{reverse('food:list')}#{self.anchor}"

    def get_report_url(self):
        return reverse("food:report", args=[self.slug])

    # --- свежесть ---

    @property
    def verified_days_ago(self) -> int | None:
        return (today() - self.last_verified_at).days if self.last_verified_at else None

    @property
    def is_fresh(self) -> bool:
        days = self.verified_days_ago
        return days is not None and days <= STALE_DAYS

    @property
    def is_visible(self) -> bool:
        days = self.verified_days_ago
        return self.status == self.Status.PUBLISHED and days is not None and days <= HIDE_DAYS

    # --- для шаблонов ---

    @property
    def anchor(self) -> str:
        return f"r-{self.slug}"

    @property
    def cuisine_label(self) -> str:
        return Cuisine(self.cuisine).label if self.cuisine in Cuisine.values else ""

    @property
    def price_label(self) -> str:
        return f"{Price(self.price).label} — {PRICE_HINTS[self.price]}" if self.price in Price.values else ""

    @property
    def occasion_codes(self) -> list[str]:
        return [code for code, field, _l in OCCASIONS if getattr(self, field)]

    @property
    def occasions(self) -> list[str]:
        return [str(label) for _c, field, label in OCCASIONS if getattr(self, field)]

    @property
    def point(self) -> tuple[float, float] | None:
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
        return all(getattr(self, f"{name}_uk") for name in self.TRANSLATED if getattr(self, name))


class Submission(Restaurant):
    """Заявки с сайта («Добавить ресторан»): отдельная очередь в админке."""

    class Meta:
        proxy = True
        verbose_name = "заявка с сайта"
        verbose_name_plural = "заявки с сайта (где поесть)"


class RestaurantReport(models.Model):
    """«Сообщить об ошибке» с карточки ресторана."""

    class Reason(models.TextChoices):
        CLOSED = "closed", _("Ресторан закрылся")
        HOURS = "hours", _("Изменились часы или цены")
        WRONG = "wrong", _("Описание не соответствует")
        ERROR = "error", _("Другая ошибка в данных")

    class Status(models.TextChoices):
        NEW = "new", "новое"
        DONE = "done", "разобрано"

    restaurant = models.ForeignKey(Restaurant, verbose_name="ресторан", on_delete=models.CASCADE, related_name="reports")
    reason = models.CharField("что не так", max_length=10, choices=Reason.choices, default=Reason.ERROR)
    comment = models.TextField("комментарий", max_length=1000, blank=True)
    contact = models.CharField("как связаться", max_length=200, blank=True)
    status = models.CharField("статус", max_length=6, choices=Status.choices, default=Status.NEW, db_index=True)
    ip_hash = models.CharField("IP (хэш)", max_length=32, blank=True, db_index=True)
    created_at = models.DateTimeField("получено", default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "сообщение об ошибке"
        verbose_name_plural = "сообщения об ошибках (где поесть)"

    def __str__(self):
        return f"{self.restaurant} · {self.get_reason_display()}"
