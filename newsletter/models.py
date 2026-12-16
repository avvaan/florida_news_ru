"""Рассылка по e-mail: подписчики и журнал отправок.

Подписка — с подтверждением (double opt-in): письма получает только тот, кто перешёл по ссылке
из письма. Отписка — в один клик по ссылке с личным ключом, без входа на сайт.
"""

import uuid
from datetime import timedelta

from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone


class SubscriberQuerySet(models.QuerySet):
    def active(self):
        return self.filter(status=Subscriber.Status.ACTIVE)

    def for_article(self, article):
        """Кому слать срочное письмо о заметке: город подписчика совпадает с городом заметки.

        Заметка на весь штат уходит всем; подписчик «на весь штат» получает срочное из любого города.
        """
        region = article.region
        if region is None or region.is_statewide:
            return self
        return self.filter(Q(region=region) | Q(region__isnull=True) | Q(region__is_statewide=True))

    def since(self, hours: int):
        return self.filter(created_at__gte=timezone.now() - timedelta(hours=hours))


class Subscriber(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "ждёт подтверждения"
        ACTIVE = "active", "подписан"
        UNSUBSCRIBED = "unsubscribed", "отписался"
        BOUNCED = "bounced", "письма не доходят"
        COMPLAINED = "complained", "пожаловался на спам"

    email = models.EmailField("e-mail", unique=True, help_text="Хранится строчными буквами")
    region = models.ForeignKey(
        "news.Region", verbose_name="город", null=True, blank=True, on_delete=models.SET_NULL,
        help_text="Блок «Ваш город» в дайджесте и адресные срочные письма. Пусто — весь штат",
    )
    urgent_alerts = models.BooleanField(
        "срочные письма", default=True, help_text="Ураган, эвакуация: сразу, не дожидаясь утра")
    status = models.CharField("статус", max_length=14, choices=Status.choices, default=Status.PENDING, db_index=True)
    token = models.UUIDField("ключ ссылок", default=uuid.uuid4, unique=True, editable=False)
    ip_hash = models.CharField("IP (хэш)", max_length=32, blank=True, db_index=True)
    note = models.CharField("причина отказа", max_length=300, blank=True)

    created_at = models.DateTimeField("подал заявку", default=timezone.now, db_index=True)
    confirm_sent_at = models.DateTimeField("письмо с подтверждением", null=True, blank=True)
    confirmed_at = models.DateTimeField("подтвердил", null=True, blank=True)
    unsubscribed_at = models.DateTimeField("отписался", null=True, blank=True)
    last_digest_on = models.DateField("последний дайджест", null=True, blank=True)
    last_alert_at = models.DateTimeField("последнее срочное письмо", null=True, blank=True)

    objects = SubscriberQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "подписчик"
        verbose_name_plural = "подписчики"

    def __str__(self):
        return self.email

    def save(self, *args, **kwargs):
        self.email = self.email.strip().lower()
        super().save(*args, **kwargs)

    @property
    def local_region(self):
        """Город для блока «Ваш город»: у подписчика «на весь штат» такого блока нет."""
        return self.region if self.region and not self.region.is_statewide else None

    def get_confirm_url(self) -> str:
        return reverse("newsletter:confirm", args=[self.token])

    def get_manage_url(self) -> str:
        return reverse("newsletter:manage", args=[self.token])

    def get_unsubscribe_url(self) -> str:
        return reverse("newsletter:unsubscribe", args=[self.token])

    def stop(self, status: str, note: str = "") -> None:
        """Перестаём писать: отписка, отказ доставки или жалоба на спам."""
        self.status = status
        self.note = note[:300]
        self.unsubscribed_at = timezone.now()
        self.save(update_fields=["status", "note", "unsubscribed_at"])


class Mailing(models.Model):
    """Одна рассылка: утренний дайджест или срочное письмо. Журнал для редактора."""

    class Kind(models.TextChoices):
        DIGEST = "digest", "дайджест"
        ALERT = "alert", "срочное"

    kind = models.CharField("вид", max_length=10, choices=Kind.choices, db_index=True)
    created_at = models.DateTimeField("когда", default=timezone.now, db_index=True)
    article = models.ForeignKey(
        "news.Article", verbose_name="заметка", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="mailings", help_text="Главная тема дайджеста или заметка срочного письма",
    )
    subject = models.CharField("тема письма", max_length=200, blank=True)
    recipients = models.PositiveIntegerField("получателей", default=0)
    sent = models.PositiveIntegerField("отправлено", default=0)
    failed = models.PositiveIntegerField("ошибок", default=0)
    dry_run = models.BooleanField("только в лог (dry-run)", default=False)
    note = models.CharField("примечание", max_length=500, blank=True, help_text="Почему выпуск пропущен, первая ошибка")

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "рассылка"
        verbose_name_plural = "журнал рассылок"

    def __str__(self):
        return f"{self.get_kind_display()} · {timezone.localtime(self.created_at):%d.%m.%Y %H:%M}"
