"""Подписка читателей на письмо раз в неделю: главное за неделю, ближайшие события и гайд.

Двойное подтверждение: адрес попадает в рассылку, только когда читатель открыл ссылку из письма. Отписка —
одной кнопкой (RFC 8058), без входа на сайт."""

import uuid

from django.db import models
from django.urls import reverse
from django.utils import timezone


class SubscriberQuerySet(models.QuerySet):
    def active(self):
        return self.filter(confirmed_at__isnull=False, unsubscribed_at__isnull=True)

    def due(self, now=None, days: int = 6):
        """Кому пора отправить выпуск: подписан и не получал письмо последние days дней (повторный запуск — без дублей)."""
        border = (now or timezone.now()) - timezone.timedelta(days=days)
        return self.active().filter(models.Q(last_sent_at__isnull=True) | models.Q(last_sent_at__lt=border))


class Subscriber(models.Model):
    email = models.EmailField("e-mail", unique=True)
    lang = models.CharField("язык письма", max_length=2, default="ru", choices=[("ru", "русский"), ("uk", "украинский")])
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    created_at = models.DateTimeField("подписался", default=timezone.now, db_index=True)
    confirm_sent_at = models.DateTimeField("письмо-подтверждение", null=True, blank=True)
    confirmed_at = models.DateTimeField("подтвердил", null=True, blank=True)
    unsubscribed_at = models.DateTimeField("отписался", null=True, blank=True)
    last_sent_at = models.DateTimeField("последний выпуск", null=True, blank=True)
    sent_count = models.PositiveIntegerField("выпусков получил", default=0)
    ip_hash = models.CharField("IP (хэш)", max_length=32, blank=True, db_index=True)
    # Откуда пришёл читатель в день подписки (newsletter/attribution.py): по этим полям видно, какие источники
    # и страницы дают подписчиков, а какие — только просмотры.
    source = models.CharField("источник", max_length=120, blank=True, db_index=True,
                              help_text="Как читатель попал на сайт в день подписки: google, facebook, прямой заход…")
    utm_source = models.CharField("utm_source", max_length=60, blank=True)
    utm_medium = models.CharField("utm_medium", max_length=60, blank=True)
    utm_campaign = models.CharField("кампания (utm_campaign)", max_length=100, blank=True, db_index=True)
    entry_page = models.CharField("первая страница", max_length=300, blank=True,
                                  help_text="С какой страницы читатель начал в день подписки")
    form_page = models.CharField("страница с формой", max_length=300, blank=True, db_index=True,
                                 help_text="На какой странице читатель заполнил форму")

    objects = SubscriberQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "подписчик"
        verbose_name_plural = "подписчики"

    def __str__(self):
        return self.email

    @property
    def is_active(self) -> bool:
        return self.confirmed_at is not None and self.unsubscribed_at is None

    def confirm_path(self) -> str:
        return reverse("newsletter:confirm", args=[self.token])

    def unsubscribe_path(self) -> str:
        return reverse("newsletter:unsubscribe", args=[self.token])
