"""Справочник: полезные официальные ссылки и рекомендации бизнесов по категориям."""

import uuid
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

from django.conf import settings

from django.db import models
from django.utils import timezone
from django.urls import reverse

from core.i18n import Translatable, uk_field
from core.text import make_slug

from .specialties import Specialty


@lru_cache(maxsize=256)
def category_icon(slug: str) -> str:
    path = f"directory/{slug}.webp"
    return path if (Path(settings.BASE_DIR) / "static" / path).exists() else ""


class CategoryQuerySet(models.QuerySet):
    def with_listings(self):
        return self.prefetch_related(models.Prefetch("listings", queryset=Listing.objects.active()))


class Category(Translatable):
    class Kind(models.TextChoices):
        LINKS = "links", "Полезные ссылки"
        BUSINESS = "business", "Бизнесы"

    kind = models.CharField("вид", max_length=10, choices=Kind.choices, default=Kind.BUSINESS, db_index=True)
    slug = models.SlugField("адрес (латиница)", max_length=80, unique=True)
    name = models.CharField("название", max_length=80)
    description = models.CharField("описание", max_length=300, blank=True, help_text="Подзаголовок и описание для SEO")
    schema_type = models.CharField(
        "тип Schema.org", max_length=60, blank=True, default="LocalBusiness",
        help_text="Для разметки бизнесов: Church, MedicalClinic, Dentist, LegalService, AccountingService, "
        "RealEstateAgent, InsuranceAgency, AutoRepair, Store, Restaurant, BeautySalon …",
    )
    order = models.PositiveSmallIntegerField("порядок", default=0)

    objects = CategoryQuerySet.as_manager()

    # Украинский перевод (см. core/i18n.py)
    TRANSLATED = ("name", "description")
    name_uk = uk_field(name)
    description_uk = uk_field(description)

    class Meta:
        ordering = ["kind", "order", "name"]
        verbose_name = "категория"
        verbose_name_plural = "категории"

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("directory:category", args=[self.slug])

    @property
    def icon(self) -> str:
        """Путь иконки в static/ (directory/<slug>.webp) или пусто, если иконки нет."""
        return category_icon(self.slug)


# Карточка бизнеса без отзывов открыта для поиска, только если описание не короче этого (Listing.is_indexable).
INDEX_MIN_WORDS = 80


class ListingQuerySet(models.QuerySet):
    def with_review_count(self):
        from comments.models import Comment

        return self.annotate(approved_reviews=models.Count(
            "comments", filter=models.Q(comments__status=Comment.Status.APPROVED)))

    def active(self):
        return self.filter(is_active=True).order_by(
            "-is_partner", "-is_recommended", "order", models.F("region__order").asc(nulls_last=True), "city", "name",
        )


class Listing(Translatable):
    category = models.ForeignKey(Category, verbose_name="категория", on_delete=models.CASCADE, related_name="listings")
    name = models.CharField("название", max_length=160)
    description = models.TextField("описание", blank=True, help_text="2–4 предложения: чем полезен, для кого")
    url = models.URLField("сайт", max_length=500, blank=True)
    phone = models.CharField("телефон", max_length=40, blank=True)
    email = models.EmailField(
        "e-mail бизнеса", blank=True,
        help_text="На сайте не показывается. Нужен для рассылки-приглашения; пустой — ищем на сайте бизнеса",
    )
    email_checked_at = models.DateTimeField("e-mail искали на сайте", null=True, blank=True, editable=False)
    address = models.CharField("адрес", max_length=200, blank=True)
    city = models.CharField("город", max_length=80, blank=True)
    region = models.ForeignKey(
        "news.Region", verbose_name="регион", null=True, blank=True, on_delete=models.SET_NULL,
    )
    photo = models.ForeignKey(
        "gallery.MediaItem", verbose_name="фото", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="+", limit_choices_to={"kind": "photo"}, help_text="Фото или логотип на странице бизнеса",
    )
    languages = models.CharField("языки", max_length=120, blank=True, help_text="Например: русский, украинский, английский")
    specialty = models.CharField(
        "направление", max_length=12, choices=Specialty.choices, blank=True,
        help_text="Только для врачей: по нему фильтр «Терапевты, Детские врачи…» на странице категории",
    )
    hours = models.CharField("часы работы / расписание", max_length=200, blank=True)
    guide_slug = models.SlugField(
        "гайд по теме (slug)", max_length=120, blank=True,
        help_text="Адрес гайда из /guides/<slug>/ — под записью появится ссылка «Подробнее в гайде»",
    )
    is_recommended = models.BooleanField("рекомендуем", default=False, help_text="Метка «Рекомендуем» от редакции")
    is_partner = models.BooleanField(
        "партнёр (платно)", default=False, help_text="Платное размещение — показывается с меткой «Партнёр» и выше",
    )
    is_active = models.BooleanField("показывать", default=True)
    from_owner = models.BooleanField(
        "от владельца", default=False,
        help_text="Добавлено представителем бизнеса через форму — читатели видят метку «Данные от владельца»",
    )
    editor_note = models.TextField(
        "заметка редакции", blank=True, help_text="Видна только в админке: откуда данные, что перепроверить",
    )
    order = models.PositiveSmallIntegerField("порядок", default=0)
    created_at = models.DateTimeField("добавлено", auto_now_add=True)
    updated_at = models.DateTimeField("изменено", auto_now=True)

    objects = ListingQuerySet.as_manager()

    # Украинский перевод (см. core/i18n.py)
    TRANSLATED = ("description", "hours", "languages")
    description_uk = uk_field(description)
    hours_uk = uk_field(hours)
    languages_uk = uk_field(languages)

    class Meta:
        ordering = ["category", "order", "name"]
        verbose_name = "запись справочника"
        verbose_name_plural = "записи справочника"

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        """Своя страница с отзывами — только у бизнесов; официальные ссылки ведут на свой сайт."""
        if self.category.kind != Category.Kind.BUSINESS:
            return self.url
        return reverse("directory:listing", args=[self.category.slug, self.pk, make_slug(self.name, 60) or "biznes"])

    def get_update_url(self):
        """«Это ваш бизнес? Обновите данные»."""
        return reverse("directory:listing-update",
                       args=[self.category.slug, self.pk, make_slug(self.name, 60) or "biznes"])

    @property
    def is_indexable(self) -> bool:
        """Страница бизнеса открыта для поиска, только если на ней есть своё содержание: опубликованные отзывы
        или описание от INDEX_MIN_WORDS слов. Карточка «название + телефон + пара фраз» — тонкая страница; сотни
        таких на молодом сайте Google считает массовым малоценным контентом (см. docs/SEO_RULES.md)."""
        if not self.is_active or self.category.kind != Category.Kind.BUSINESS:
            return False
        if len((self.description or "").split()) >= INDEX_MIN_WORDS:
            return True
        approved = getattr(self, "approved_reviews", None)  # аннотация из sitemap, иначе запрос
        if approved is None:
            approved = self.comments.published().exists()
        return bool(approved)

    @property
    def phone_href(self) -> str:
        digits = "".join(ch for ch in self.phone if ch.isdigit() or ch == "+")
        return f"tel:{digits}" if digits else ""

    @property
    def domain(self) -> str:
        return self.url.split("://", 1)[-1].split("/", 1)[0].removeprefix("www.") if self.url else ""


class SubmissionQuerySet(models.QuerySet):
    def since(self, hours: int = 24):
        return self.filter(created_at__gte=timezone.now() - timedelta(hours=hours))


class Submission(models.Model):
    """Заявка бизнеса через форму на сайте. ИИ проверяет её и сам публикует или отклоняет."""

    class Status(models.TextChoices):
        PENDING = "pending", "на проверке"
        APPROVED = "approved", "опубликовано"
        REJECTED = "rejected", "отклонено"

    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    status = models.CharField("статус", max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    category = models.ForeignKey(
        Category, verbose_name="категория (выбрал заявитель)", null=True, on_delete=models.SET_NULL,
        limit_choices_to={"kind": Category.Kind.BUSINESS},
    )
    name = models.CharField("название", max_length=160)
    description = models.TextField("описание от заявителя", max_length=1500)
    url = models.URLField("сайт или страница", max_length=500, blank=True)
    phone = models.CharField("телефон", max_length=40, blank=True)
    address = models.CharField("адрес", max_length=200, blank=True)
    city = models.CharField("город", max_length=80)
    languages = models.CharField("языки", max_length=120, blank=True)
    hours = models.CharField("часы работы", max_length=200, blank=True)
    contact_name = models.CharField("контактное лицо", max_length=120)
    contact_email = models.EmailField("e-mail для связи")
    ip_hash = models.CharField("IP (хэш)", max_length=32, blank=True, db_index=True)

    violation = models.CharField("нарушение", max_length=30, blank=True)
    reason = models.TextField("решение ИИ: почему", blank=True)
    public_reason = models.TextField("ответ заявителю", blank=True)
    listing = models.OneToOneField(
        Listing, verbose_name="запись в справочнике", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="submission",
    )
    attempts = models.PositiveSmallIntegerField("попыток проверки", default=0)
    created_at = models.DateTimeField("получено", default=timezone.now, db_index=True)
    moderated_at = models.DateTimeField("проверено", null=True, blank=True)

    objects = SubmissionQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "заявка бизнеса"
        verbose_name_plural = "заявки бизнесов"

    def __str__(self):
        return f"{self.name} · {self.get_status_display()}"


class ListingUpdate(models.Model):
    """Правка от владельца бизнеса: «Это ваш бизнес? Обновите данные».

    Публикует только редактор (админка → действие «Применить»): чужие правки (конкурент поменял телефон)
    в справочник сами не попадают. Пустое поле — «оставить как есть».
    """

    class Status(models.TextChoices):
        PENDING = "pending", "ждёт редактора"
        APPLIED = "applied", "применено"
        REJECTED = "rejected", "отклонено"

    listing = models.ForeignKey(Listing, verbose_name="запись", on_delete=models.CASCADE, related_name="updates")
    status = models.CharField("статус", max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    description = models.TextField("описание", max_length=1500, blank=True)
    phone = models.CharField("телефон", max_length=40, blank=True)
    url = models.URLField("сайт", max_length=500, blank=True)
    address = models.CharField("адрес", max_length=200, blank=True)
    city = models.CharField("город", max_length=80, blank=True)
    hours = models.CharField("часы работы", max_length=200, blank=True)
    languages = models.CharField("языки", max_length=120, blank=True)
    remove = models.BooleanField("просит убрать из справочника", default=False)
    comment = models.TextField("комментарий владельца", max_length=1000, blank=True)
    contact_name = models.CharField("имя", max_length=120)
    contact_email = models.EmailField("e-mail")
    contact_phone = models.CharField("телефон для связи с редакцией", max_length=40, blank=True)
    ip_hash = models.CharField("IP (хэш)", max_length=32, blank=True, db_index=True)
    created_at = models.DateTimeField("получено", default=timezone.now, db_index=True)
    handled_at = models.DateTimeField("обработано", null=True, blank=True)

    FIELDS = ("description", "phone", "url", "address", "city", "hours", "languages")

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "правка от владельца"
        verbose_name_plural = "правки от владельцев"

    def __str__(self):
        return f"{self.listing} · {self.get_status_display()}"

    def changes(self) -> dict:
        """Поля, которые владелец действительно поменял: {поле: (было, стало)}."""
        return {name: (getattr(self.listing, name), getattr(self, name)) for name in self.FIELDS
                if getattr(self, name) and getattr(self, name).strip() != (getattr(self.listing, name) or "").strip()}

    def apply(self) -> None:
        listing = self.listing
        if self.remove:
            listing.is_active = False
        else:
            for name, (_old, new) in self.changes().items():
                setattr(listing, name, new.strip())
            listing.from_owner = True
        stamp = timezone.localdate().strftime("%d.%m.%Y")
        listing.editor_note = (f"{listing.editor_note}\n" if listing.editor_note else "") + (
            f"{stamp}: {'снято по просьбе владельца' if self.remove else 'правка владельца применена'} "
            f"({self.contact_name}, {self.contact_email}).")
        listing.save()
        self.status, self.handled_at = self.Status.APPLIED, timezone.now()
        self.save(update_fields=["status", "handled_at"])
