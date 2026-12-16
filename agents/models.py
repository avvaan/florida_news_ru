"""Журнал обращений ИИ-агентов к /mcp и /ask: что спрашивают, что нашлось, сколько стоило.

Владельцу это прямой сигнал, каких материалов не хватает (фильтр «ответа не нашлось» в админке). IP не храним —
только обезличенный код для лимитов. Вопрос маскируется (номера дел, SSN) до сохранения. Записи старше
LOG_DAYS удаляются сами (purge_old).
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.db import models
from django.utils import timezone

LOG_DAYS = 180


class AgentRequestQuerySet(models.QuerySet):
    def today(self):
        start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        return self.filter(created_at__gte=start)


class AgentRequest(models.Model):
    class Channel(models.TextChoices):
        MCP = "mcp", "MCP"
        ASK = "ask", "/ask"

    class Status(models.TextChoices):
        OK = "ok", "есть ответ"
        EMPTY = "empty", "ничего не нашлось"
        REFUSED = "refused", "отказ (личный вопрос, правила)"
        LIMITED = "limited", "лимит или выключено"
        INVALID = "invalid", "неверный запрос"
        ERROR = "error", "сбой"

    created_at = models.DateTimeField("время", default=timezone.now, db_index=True)
    channel = models.CharField("вход", max_length=4, choices=Channel.choices, db_index=True)
    tool = models.CharField("инструмент", max_length=40, db_index=True)
    question = models.TextField("вопрос или параметры", blank=True)
    arguments = models.JSONField("параметры", default=dict, blank=True)
    language = models.CharField("язык", max_length=5, blank=True)
    status = models.CharField("итог", max_length=8, choices=Status.choices, db_index=True)
    answer = models.TextField("ответ", blank=True)
    sources = models.JSONField("источники", default=list, blank=True)
    result_count = models.PositiveIntegerField("найдено", default=0)
    cached = models.BooleanField("из кэша", default=False)
    user_agent = models.CharField("User-Agent", max_length=300, blank=True)
    client = models.CharField("клиент MCP", max_length=120, blank=True)
    ip_hash = models.CharField("IP (хэш)", max_length=32, blank=True, db_index=True)
    cost_usd = models.DecimalField("стоимость, $", max_digits=10, decimal_places=6, default=Decimal("0"))
    duration_ms = models.PositiveIntegerField("время, мс", default=0)

    objects = AgentRequestQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "обращение ИИ-агента"
        verbose_name_plural = "обращения ИИ-агентов"

    def __str__(self):
        return f"{self.get_channel_display()} · {self.tool} · {self.question[:60]}"


def purge_old() -> int:
    """Удаляет записи старше LOG_DAYS. Не чаще раза в час на весь сайт (замок в общем кэше)."""
    if not cache.add("agents:purge", 1, timeout=3600):
        return 0
    deleted, _ = AgentRequest.objects.filter(created_at__lt=timezone.now() - timedelta(days=LOG_DAYS)).delete()
    return deleted
