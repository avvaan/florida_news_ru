"""Рассылка-приглашение русскоязычным бизнесам из справочника: одно письмо каждому, N писем в день."""

import uuid

from django.db import models

DEFAULT_SUBJECT = "Ваш бизнес на портале tutflorida.com"

DEFAULT_BODY = """Здравствуйте!

Мы — команда сайта tutflorida.com. Это портал с новостями Флориды на родном языке, гайдами, \
справочником местных бизнесов, разделами «Куда пойти», «Где отдохнуть» и многим другим.

Сайт ещё молодой: мы запустили его всего несколько месяцев назад. Главная цель проекта — дать \
простой доступ к информации на русском и украинском языках для всех.

Ваш бизнес «{name}» уже есть в нашем справочнике: {listing_url}
Размещение информации и ссылки на ваш бизнес сейчас бесплатно. Если что-то нужно поправить или \
дополнить, это можно сделать здесь: {update_url} — или просто ответьте на это письмо.

Мы будем рады, если вы станете пользователями нашего портала и посоветуете его другим.

С уважением и надеждой на сотрудничество,
команда tutflorida.com"""


class OutreachSettings(models.Model):
    """Единственная запись: включатель, лимит в день и текст письма."""

    enabled = models.BooleanField(
        "рассылка включена", default=False,
        help_text="Пока выключено, команда send_outreach ничего не отправляет",
    )
    per_day = models.PositiveSmallIntegerField("писем в день", default=20)
    from_email = models.CharField(
        "от кого", max_length=200, blank=True,
        help_text="Пусто — от ящика из «Почта → Настройки почты» (например, info@tutflorida.com). "
        "Другой адрес почтовый сервер обычно не пропустит",
    )
    subject = models.CharField("тема письма", max_length=200, default=DEFAULT_SUBJECT)
    body = models.TextField(
        "текст письма", default=DEFAULT_BODY,
        help_text="Подстановки: {name} — название бизнеса, {listing_url} — его страница на сайте, "
        "{update_url} — ссылка, где владелец сам обновит данные. "
        "Строку про отписку и почтовый адрес мы добавляем в конец сами",
    )
    postal_address = models.CharField(
        "почтовый адрес отправителя", max_length=300, blank=True,
        help_text="Обязателен по закону CAN-SPAM для писем бизнесам в США: попадает в подвал письма. "
        "Пусто — берём адрес агента DMCA из настроек сайта",
    )

    class Meta:
        verbose_name = "настройки рассылки"
        verbose_name_plural = "настройки рассылки"

    def __str__(self):
        return "Настройки рассылки"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls) -> "OutreachSettings":
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class OutreachEmail(models.Model):
    """Одно письмо одному бизнесу. Бизнесу с записью «отправлено» больше не пишем."""

    class Status(models.TextChoices):
        SENT = "sent", "отправлено"
        FAILED = "failed", "адрес не принят"
        SKIPPED = "skipped", "пропущено"

    listing = models.ForeignKey(
        "directory.Listing", verbose_name="бизнес", null=True, on_delete=models.SET_NULL, related_name="outreach",
    )
    email = models.EmailField("кому")
    status = models.CharField("статус", max_length=10, choices=Status.choices, db_index=True)
    error = models.TextField("ошибка", blank=True)
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    created_at = models.DateTimeField("когда", auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "письмо бизнесу"
        verbose_name_plural = "рассылка бизнесам"

    def __str__(self):
        return f"{self.email} · {self.get_status_display()}"


class OptOut(models.Model):
    """Адрес, который отписался: на него больше не пишем никогда."""

    email = models.EmailField("e-mail", unique=True)
    created_at = models.DateTimeField("когда", auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "отписка"
        verbose_name_plural = "отписки"

    def __str__(self):
        return self.email

    def save(self, *args, **kwargs):
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)
