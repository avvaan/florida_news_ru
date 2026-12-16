"""Подписка читателей на утреннее письмо: каждый день в 7:00 по времени Флориды — главное за сутки,
новости своего города, по дням недели афиша, гайд и объявления. Срочное (ураган, эвакуация) — сразу.
Письмо раньше было еженедельным: прежние подписчики тоже переведены на ежедневное, в первом таком письме им
сказано об этом и дана ссылка, чтобы вернуть одно письмо в неделю (по понедельникам).

Двойное подтверждение: адрес попадает в рассылку, только когда читатель открыл ссылку из письма. Отписка —
одной кнопкой (RFC 8058), без входа на сайт."""

import uuid

from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class SubscriberQuerySet(models.QuerySet):
    def active(self):
        return self.filter(confirmed_at__isnull=False, unsubscribed_at__isnull=True)

    def due(self, frequency: str, now=None, days: int = 6):
        """Кому пора отправить выпуск (повторный запуск — без дублей): ежедневным — кто сегодня по времени
        Флориды ещё не получал, недельным — кто не получал письмо последние days дней."""
        now = now or timezone.now()
        if frequency == Subscriber.Frequency.DAILY:
            border = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
        else:
            border = now - timezone.timedelta(days=days)
        return self.active().filter(frequency=frequency).filter(
            models.Q(last_sent_at__isnull=True) | models.Q(last_sent_at__lt=border))

    def for_article(self, article):
        """Кому слать срочное письмо о заметке: город подписчика совпадает с городом заметки.
        Заметка на весь штат уходит всем; подписчик без города получает срочное из любого города."""
        region = article.region
        if region is None or region.is_statewide:
            return self
        return self.filter(models.Q(region=region) | models.Q(region__isnull=True))


class Subscriber(models.Model):
    class Frequency(models.TextChoices):
        DAILY = "daily", _("каждое утро")
        WEEKLY = "weekly", _("раз в неделю, по понедельникам")

    email = models.EmailField("e-mail", unique=True)
    lang = models.CharField("язык письма", max_length=2, default="ru", choices=[("ru", "русский"), ("uk", "украинский")])
    region = models.ForeignKey(
        "news.Region", verbose_name="город", null=True, blank=True, on_delete=models.SET_NULL,
        help_text="Блок «Ваш город» в письме и адресные срочные письма. Пусто — вся Флорида",
    )
    # db_default: старый код (откат деплоя, cron в старом контейнере) вставляет строки без этих столбцов.
    frequency = models.CharField("как часто", max_length=6, choices=Frequency.choices, default=Frequency.DAILY,
                                 db_default=Frequency.DAILY)
    urgent_alerts = models.BooleanField("срочные письма", default=True, db_default=True,
                                        help_text="Ураган, эвакуация: сразу, не дожидаясь утра")
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    created_at = models.DateTimeField("подписался", default=timezone.now, db_index=True)
    confirm_sent_at = models.DateTimeField("письмо-подтверждение", null=True, blank=True)
    confirmed_at = models.DateTimeField("подтвердил", null=True, blank=True)
    unsubscribed_at = models.DateTimeField("отписался", null=True, blank=True)
    last_sent_at = models.DateTimeField("последний выпуск", null=True, blank=True)
    last_alert_at = models.DateTimeField("последнее срочное письмо", null=True, blank=True)
    switch_notice = models.BooleanField(
        "сказать о ежедневном письме", default=False, db_default=False,
        help_text="Подписался, когда письмо было раз в неделю: в ближайшем выпуске будет строка о том, что письмо "
                  "стало ежедневным, и ссылка, чтобы вернуть раз в неделю. Снимается само после этого выпуска",
    )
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

    def manage_path(self) -> str:
        return reverse("newsletter:manage", args=[self.token])

    @property
    def is_weekly(self) -> bool:
        return self.frequency == self.Frequency.WEEKLY


class Mailing(models.Model):
    """Одна рассылка: утренний выпуск, недельный выпуск или срочное письмо. Журнал для редактора;
    по нему же утренний выпуск знает, с какого момента брать заметки, а срочное — что заметка уже разослана."""

    class Kind(models.TextChoices):
        DAILY = "daily", "утренний выпуск"
        WEEKLY = "weekly", "недельный выпуск"
        ALERT = "alert", "срочное"

    kind = models.CharField("вид", max_length=10, choices=Kind.choices, db_index=True)
    created_at = models.DateTimeField("когда", default=timezone.now, db_index=True)
    article = models.ForeignKey(
        "news.Article", verbose_name="заметка", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="mailings", help_text="Главная тема выпуска или заметка срочного письма",
    )
    subject = models.CharField("тема письма", max_length=200, blank=True)
    sent = models.PositiveIntegerField("отправлено", default=0)
    failed = models.PositiveIntegerField("ошибок", default=0)
    note = models.CharField("примечание", max_length=500, blank=True, help_text="Почему выпуск пропущен, первая ошибка")

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "рассылка"
        verbose_name_plural = "журнал рассылок"

    def __str__(self):
        return f"{self.get_kind_display()} · {timezone.localtime(self.created_at):%d.%m.%Y %H:%M}"
