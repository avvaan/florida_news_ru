"""«Эксперты»: страницы приглашённых специалистов, их статьи и публичные ответы на вопросы посетителей.

Открытой регистрации нет. Специалиста заводит редакция и отправляет ему приглашение, либо он сам заполняет анкету
по одноразовой ссылке редакции (Invitation); на сайте страница появляется только после её проверки.
Вопрос появляется на сайте только вместе с ответом и без имени автора. См. docs/EXPERTS.md.
"""

from __future__ import annotations

import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.i18n import Translatable, uk_field
from core.text import make_slug

# Первая часть адреса /eksperty/<…>/ занята разделами — такой slug специалисту дать нельзя.
RESERVED_SLUGS = {"tema", "voprosy", "vopros", "zadat-vopros", "priglashenie", "registratsiya", "klik"}


class Topic(Translatable):
    """Тема вопросов: страхование, налоги, иммиграция…"""

    slug = models.SlugField("адрес (латиница)", max_length=60, unique=True)
    name = models.CharField("название", max_length=60)
    description = models.CharField("о чём спрашивают", max_length=300, blank=True,
                                   help_text="Подзаголовок страницы темы и описание для SEO")
    ask_whom = models.CharField("кому вопрос (кнопка на главной)", max_length=60, blank=True, default="", db_default="",
                                help_text="В дательном падеже: «священнику», «бухгалтеру по налогам». Пусто — кнопки "
                                          "на главной нет. Пока по теме некому отвечать, на кнопке стоит «скоро»")
    order = models.PositiveSmallIntegerField("порядок", default=0)

    TRANSLATED = ("name", "description", "ask_whom")
    name_uk = uk_field(name)
    description_uk = uk_field(description)
    ask_whom_uk = uk_field(ask_whom)

    class Meta:
        ordering = ["order", "name"]
        verbose_name = "тема"
        verbose_name_plural = "темы"

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("experts:topic", args=[self.slug])


class ExpertQuerySet(models.QuerySet):
    def active(self):
        return self.filter(is_active=True)

    def answering(self):
        """Кому можно отправить вопрос: виден на сайте, принимает вопросы и уже вошёл в кабинет."""
        return self.active().filter(accepts_questions=True, user__isnull=False)


def new_invite_token() -> str:
    return secrets.token_urlsafe(24)


class Expert(models.Model):
    INVITE_DAYS = 14
    has_uk = False  # тексты специалиста не переводим: на /uk/ страница закрыта от индексации
    ru_only = True

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, verbose_name="учётная запись", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="expert", help_text="Появляется сама, когда специалист открывает приглашение")
    email = models.EmailField("e-mail для входа и писем", unique=True,
                              help_text="Не публикуется. Сюда уходят приглашение, вопросы и коды входа. "
                                        "Если сменить адрес, понадобится новое приглашение")
    name = models.CharField("имя и фамилия", max_length=120)
    slug = models.SlugField("адрес страницы", max_length=80, unique=True, blank=True,
                            help_text="Пусто — сделаем из имени")
    headline = models.CharField("кто это", max_length=140,
                                help_text="Одна строка под именем: «Страховой агент, Тампа», «Иммиграционный адвокат»")
    topics = models.ManyToManyField(Topic, verbose_name="темы", related_name="experts",
                                    help_text="По этим темам специалист получает вопросы")
    about = models.TextField("о специалисте", max_length=3000, blank=True, help_text="Абзацы через пустую строку")
    city = models.CharField("город и где работает", max_length=160, blank=True,
                            help_text="Например: «Тампа, работает по всей Флориде»")
    languages = models.CharField("языки", max_length=120, blank=True, default="русский, английский")
    company = models.CharField("компания", max_length=160, blank=True)
    license_text = models.CharField("лицензия", max_length=160, blank=True,
                                    help_text="Как показать на странице: «Florida Bar № 123456»")
    license_url = models.URLField("проверить лицензию", max_length=500, blank=True,
                                  help_text="Ссылка на запись в официальном реестре")
    phone = models.CharField("телефон", max_length=40, blank=True)
    public_email = models.EmailField("e-mail на странице", blank=True, default="", db_default="",
                                     help_text="Виден всем. Адрес для входа сам на странице не появляется")
    website = models.URLField("сайт", max_length=500, blank=True)
    photo_url = models.URLField("фото (ImageKit)", max_length=500, blank=True, editable=False)
    photo_file_id = models.CharField("ImageKit fileId", max_length=80, blank=True, editable=False)
    listing = models.ForeignKey(
        "directory.Listing", verbose_name="запись в справочнике", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="experts", help_text="Необязательно: свяжет карточку бизнеса и страницу специалиста")

    is_active = models.BooleanField(
        "показывать на сайте", default=False,
        help_text="Кабинет работает и без этой галочки: специалист может заранее заполнить профиль и статьи")
    accepts_questions = models.BooleanField("принимает вопросы", default=True)
    is_trusted = models.BooleanField("статьи без проверки", default=False,
                                     help_text="Статьи этого автора публикуются сразу, без одобрения редакции")
    order = models.PositiveSmallIntegerField("порядок", default=100)

    invite_token = models.CharField(max_length=64, unique=True, default=new_invite_token, editable=False)
    invited_at = models.DateTimeField("приглашение отправлено", null=True, blank=True, editable=False)
    invite_expires_at = models.DateTimeField("приглашение действует до", null=True, blank=True, editable=False)
    joined_at = models.DateTimeField("вошёл в кабинет", null=True, blank=True, editable=False)
    created_at = models.DateTimeField("добавлен", default=timezone.now, editable=False)

    objects = ExpertQuerySet.as_manager()

    class Meta:
        ordering = ["order", "name"]
        verbose_name = "специалист"
        verbose_name_plural = "специалисты"

    def __str__(self):
        return self.name

    def clean(self):
        from immigration.accounts import is_staff_email

        self.email = (self.email or "").strip().lower()
        if self.slug in RESERVED_SLUGS:
            raise ValidationError({"slug": "Этот адрес занят разделом сайта."})
        if self.email and is_staff_email(self.email):
            # Коды входа на адреса сотрудников не уходят: специалист не смог бы войти в кабинет.
            raise ValidationError({"email": "Это адрес сотрудника сайта. Специалисту нужен другой e-mail."})

    def save(self, *args, **kwargs):
        self.email = (self.email or "").strip().lower()
        if not self.slug:
            base = make_slug(self.name, max_length=70) or "ekspert"
            slug, n = base, 2
            while slug in RESERVED_SLUGS or Expert.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug, n = f"{base}-{n}", n + 1
            self.slug = slug
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("experts:expert", args=[self.slug])

    # --- приглашение ---

    def renew_invite(self) -> None:
        self.invite_token = new_invite_token()
        self.invite_expires_at = timezone.now() + timedelta(days=self.INVITE_DAYS)

    @property
    def invite_is_valid(self) -> bool:
        return self.user_id is None and self.invite_expires_at is not None and self.invite_expires_at > timezone.now()

    # --- для шаблонов ---

    @property
    def can_be_asked(self) -> bool:
        return self.is_active and self.accepts_questions and self.user_id is not None

    @property
    def initial(self) -> str:
        return (self.name.strip() or "?")[0]

    @property
    def color(self) -> int:
        return (self.pk or 0) % 6

    @property
    def phone_href(self) -> str:
        digits = "".join(ch for ch in self.phone if ch.isdigit() or ch == "+")
        if digits and not digits.startswith("+"):
            digits = f"+1{digits}" if len(digits) == 10 else f"+{digits}"
        return f"tel:{digits}" if digits else ""

    @property
    def has_contacts(self) -> bool:
        return bool(self.phone or self.public_email or self.website)

    @property
    def missing(self) -> list[str]:
        """Чего не хватает на странице, чтобы читатель мог узнать специалиста и связаться с ним."""
        checks = [(self.photo_url, _("фото")), (self.about, _("рассказ о себе")), (self.phone, _("телефон")),
                  (self.public_email, _("e-mail для читателей")), (self.website, _("сайт"))]
        return [str(label) for value, label in checks if not value]

    @property
    def domain(self) -> str:
        return self.website.split("://", 1)[-1].split("/", 1)[0].removeprefix("www.")


def invitation_deadline():
    return timezone.now() + timedelta(days=Expert.INVITE_DAYS)


class Invitation(models.Model):
    """Одноразовая ссылка: новый специалист сам заполняет анкету и создаёт кабинет."""

    note = models.CharField("для кого", max_length=120, blank=True,
                            help_text="Заметка для себя: «бухгалтер из Тампы». Специалист её не видит")
    token = models.CharField(max_length=64, unique=True, default=new_invite_token, editable=False)
    created_at = models.DateTimeField("создана", default=timezone.now, editable=False)
    expires_at = models.DateTimeField("действует до", default=invitation_deadline, editable=False)
    expert = models.OneToOneField(Expert, verbose_name="кто зарегистрировался", null=True, blank=True, editable=False,
                                  on_delete=models.SET_NULL, related_name="invitation")
    used_at = models.DateTimeField("использована", null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "ссылка для нового специалиста"
        verbose_name_plural = "ссылки для новых специалистов"

    def __str__(self):
        return self.note or f"Ссылка от {timezone.localtime(self.created_at):%d.%m.%Y}"

    @property
    def is_open(self) -> bool:
        return self.used_at is None and self.expires_at > timezone.now()


class QuestionQuerySet(models.QuerySet):
    def published(self):
        """Вопросы, у которых есть хотя бы один видимый ответ действующего специалиста."""
        visible = Answer.objects.visible().filter(question=models.OuterRef("pk"))
        return self.filter(models.Exists(visible), status=Question.Status.ANSWERED)


class Question(models.Model):
    has_uk = False
    ru_only = True

    class Status(models.TextChoices):
        UNCONFIRMED = "unconfirmed", _("e-mail не подтверждён")
        PENDING = "pending", _("на проверке")
        OPEN = "open", _("ждёт ответа")
        ANSWERED = "answered", _("есть ответ")
        REJECTED = "rejected", _("отклонён")
        CLOSED = "closed", _("закрыт без ответа")
        HIDDEN = "hidden", _("снят с сайта")

    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    status = models.CharField("статус", max_length=12, choices=Status.choices, default=Status.UNCONFIRMED,
                              db_index=True)
    topic = models.ForeignKey(Topic, verbose_name="тема", on_delete=models.PROTECT, related_name="questions")
    expert = models.ForeignKey(Expert, verbose_name="кому", null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="addressed_questions", help_text="Пусто — всем специалистам темы")
    open_to_topic = models.BooleanField("видят все специалисты темы", default=False,
                                        help_text="Включается само, если адресат не ответил или отказался")
    declined_by = models.ManyToManyField(Expert, verbose_name="отказались", blank=True, related_name="declined")

    text = models.TextField("вопрос как прислан", max_length=2000, blank=True,
                            help_text="Видит только редакция; стирается через 30 дней после ответа")
    title = models.CharField("заголовок на сайте", max_length=140, blank=True)
    public_text = models.TextField("текст без личных данных", blank=True,
                                   help_text="Именно его видят специалист и посетители")
    slug = models.SlugField(max_length=100, blank=True, editable=False)
    city = models.CharField("город", max_length=80, blank=True)
    email = models.EmailField("e-mail автора", blank=True, help_text="Не публикуется и специалисту не показывается")
    language = models.CharField("язык писем", max_length=2, default="ru")
    ip_hash = models.CharField("IP (хэш)", max_length=32, blank=True, db_index=True)

    violation = models.CharField("нарушение", max_length=30, blank=True)
    reason = models.TextField("решение ИИ: почему", blank=True)
    public_reason = models.TextField("ответ автору", blank=True)
    attempts = models.PositiveSmallIntegerField("попыток проверки", default=0)

    created_at = models.DateTimeField("задан", default=timezone.now, db_index=True)
    opened_at = models.DateTimeField("передан специалистам", null=True, blank=True)
    notified_at = models.DateTimeField("специалистам написали", null=True, blank=True)
    reminded_at = models.DateTimeField("напомнили", null=True, blank=True)
    escalated_at = models.DateTimeField("открыт всей теме", null=True, blank=True)
    published_at = models.DateTimeField("появился на сайте", null=True, blank=True, db_index=True)

    objects = QuestionQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "вопрос"
        verbose_name_plural = "вопросы"

    def __str__(self):
        return self.title or self.text[:80] or f"Вопрос {self.pk}"

    def save(self, *args, **kwargs):
        if self.title and not self.slug:
            self.slug = make_slug(self.title, max_length=90) or "vopros"
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = {*kwargs["update_fields"], "slug"}
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("experts:question", args=[self.pk, self.slug or "vopros"])

    def get_status_url(self):
        return reverse("experts:status", args=[self.token])

    def get_cabinet_url(self):
        return reverse("experts:cabinet-question", args=[self.pk])


class AnswerQuerySet(models.QuerySet):
    def visible(self):
        return self.filter(is_hidden=False, expert__is_active=True)


class Answer(models.Model):
    question = models.ForeignKey(Question, verbose_name="вопрос", on_delete=models.CASCADE, related_name="answers")
    expert = models.ForeignKey(Expert, verbose_name="специалист", on_delete=models.CASCADE, related_name="answers")
    text = models.TextField("ответ", max_length=8000)
    is_hidden = models.BooleanField("скрыт", default=False)
    created_at = models.DateTimeField("написан", default=timezone.now)
    updated_at = models.DateTimeField("исправлен", null=True, blank=True)
    asker_notified_at = models.DateTimeField("автору вопроса написали", null=True, blank=True)

    objects = AnswerQuerySet.as_manager()

    class Meta:
        ordering = ["created_at"]
        verbose_name = "ответ"
        verbose_name_plural = "ответы"
        constraints = [models.UniqueConstraint(fields=["question", "expert"], name="experts_one_answer_each")]

    def __str__(self):
        return f"{self.expert}: {self.text[:60]}"

    def get_absolute_url(self):
        return f"{self.question.get_absolute_url()}#otvet-{self.pk}"


class ArticleQuerySet(models.QuerySet):
    def published(self):
        return self.filter(status=Article.Status.PUBLISHED, expert__is_active=True)


class Article(models.Model):
    has_uk = False
    ru_only = True
    MIN_CHARS = 800

    class Status(models.TextChoices):
        DRAFT = "draft", _("черновик")
        REVIEW = "review", _("на проверке")
        PUBLISHED = "published", _("опубликована")
        RETURNED = "returned", _("нужны правки")
        HIDDEN = "hidden", _("снята с сайта")

    expert = models.ForeignKey(Expert, verbose_name="автор", on_delete=models.CASCADE, related_name="articles")
    status = models.CharField("статус", max_length=10, choices=Status.choices, default=Status.DRAFT, db_index=True)
    title = models.CharField("заголовок", max_length=140)
    slug = models.SlugField(max_length=100, blank=True, editable=False)
    text = models.TextField("текст", max_length=30000, blank=True)
    # Правки опубликованной статьи ждут одобрения здесь, а на сайте остаётся прежний текст.
    new_title = models.CharField("новый заголовок", max_length=140, blank=True)
    new_text = models.TextField("новый текст", max_length=30000, blank=True)
    editor_note = models.TextField("что поправить", max_length=1000, blank=True,
                                   help_text="Автор увидит это в кабинете и получит письмом")
    created_at = models.DateTimeField("создана", default=timezone.now)
    submitted_at = models.DateTimeField("отправлена на проверку", null=True, blank=True)
    published_at = models.DateTimeField("опубликована", null=True, blank=True, db_index=True)
    revised_at = models.DateTimeField("исправлена", null=True, blank=True)

    objects = ArticleQuerySet.as_manager()

    class Meta:
        ordering = ["-published_at", "-created_at"]
        verbose_name = "статья"
        verbose_name_plural = "статьи"

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        # Адрес не меняется после публикации, даже если поправили заголовок.
        if not self.published_at or not self.slug:
            self.slug = make_slug(self.title, max_length=90) or "statya"
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = {*kwargs["update_fields"], "slug"}
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("experts:article", args=[self.expert.slug, self.pk, self.slug])

    @property
    def has_revision(self) -> bool:
        return bool(self.new_text)

    @property
    def edit_title(self) -> str:
        return self.new_title or self.title

    @property
    def edit_text(self) -> str:
        return self.new_text or self.text

    @property
    def reading_minutes(self) -> int:
        return max(1, round(len(self.text.split()) / 180))


class ContactClick(models.Model):
    """Нажатия на контакты специалиста: суммы по дням, без данных о посетителе."""

    class Kind(models.TextChoices):
        PHONE = "phone", _("телефон")
        EMAIL = "email", _("e-mail")
        SITE = "site", _("сайт")

    expert = models.ForeignKey(Expert, on_delete=models.CASCADE, related_name="clicks")
    date = models.DateField("день")
    kind = models.CharField("куда", max_length=8, choices=Kind.choices)
    count = models.PositiveIntegerField("нажатий", default=0)

    class Meta:
        verbose_name = "нажатия на контакты"
        verbose_name_plural = "нажатия на контакты"
        constraints = [models.UniqueConstraint(fields=["expert", "date", "kind"], name="experts_click_day")]
