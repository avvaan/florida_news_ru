"""Письма рассылки: подтверждение подписки и еженедельный выпуск.

Выпуск собирается из того, что уже есть на сайте, без ИИ: самое важное за неделю (по оценке важности,
полноценные заметки выше коротких), ближайшие события афиши и один гайд."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.template.loader import render_to_string
from django.utils import timezone, translation

from .models import Subscriber

log = logging.getLogger(__name__)

ARTICLES = 8
EVENTS = 6
EVENTS_DAYS = 21


def absolute(path: str) -> str:
    return f"{settings.SITE_URL}{path}"


def send_confirmation(sub: Subscriber) -> None:
    with translation.override(sub.lang):
        context = {"sub": sub, "confirm_url": absolute(sub.confirm_path()), "site_url": settings.SITE_URL}
        subject = render_to_string("newsletter/confirm_subject.txt", context).strip()
        body = render_to_string("newsletter/confirm_email.txt", context)
    EmailMultiAlternatives(subject=subject, body=body, from_email=settings.DEFAULT_FROM_EMAIL, to=[sub.email]).send()
    sub.confirm_sent_at = timezone.now()
    sub.save(update_fields=["confirm_sent_at"])


def build_issue(lang: str, now=None) -> dict:
    """Содержимое выпуска на языке lang (заголовки берутся переведённые, если перевод есть)."""
    from events.models import Event
    from guides.models import Guide
    from news.models import BUSINESS, Article
    from news.views import SUBSTANTIAL_CHARS

    from django.db.models.functions import Length

    now = now or timezone.now()
    with translation.override(lang):
        week = (Article.objects.published().filter(published_at__gte=now - timedelta(days=7))
                .exclude(topic__slug=BUSINESS).defer("body_uk", "for_you", "for_you_uk")
                .annotate(body_len=Length("body")).select_related("topic", "region"))
        articles = sorted(week, key=lambda a: (not (a.keep_indexed or a.body_len >= SUBSTANTIAL_CHARS),
                                               -(a.score or 0), -a.published_at.timestamp()))[:ARTICLES]
        until = timezone.localdate() + timedelta(days=EVENTS_DAYS)
        events = list(Event.objects.upcoming().for_language(lang).filter(starts_on__lte=until)[:EVENTS])
        guide = Guide.objects.of_the_day()
        return {
            "articles": [{"title": a.tr.title, "teaser": a.tr.teaser, "url": absolute(a.get_absolute_url())}
                         for a in articles],
            "events": [{"title": e.tr.title, "when": e.starts_on, "city": e.city, "url": absolute(e.get_absolute_url())}
                       for e in events],
            "guide": {"title": guide.tr.title, "teaser": guide.tr.teaser, "url": absolute(guide.get_absolute_url())}
            if guide else None,
            "date": timezone.localdate(),
        }


def issue_message(sub: Subscriber, issue: dict, connection=None) -> EmailMultiAlternatives:
    unsubscribe = absolute(sub.unsubscribe_path())
    with translation.override(sub.lang):
        context = {**issue, "unsubscribe_url": unsubscribe, "site_url": settings.SITE_URL}
        subject = render_to_string("newsletter/issue_subject.txt", context).strip()
        text = render_to_string("newsletter/issue.txt", context)
        html = render_to_string("newsletter/issue.html", context)
    message = EmailMultiAlternatives(
        subject=subject, body=text, from_email=settings.DEFAULT_FROM_EMAIL, to=[sub.email], connection=connection,
        headers={"List-Unsubscribe": f"<{unsubscribe}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"},
    )
    message.attach_alternative(html, "text/html")
    return message


@dataclass
class Result:
    sent: int = 0
    failed: int = 0
    notes: list = field(default_factory=list)


def send_weekly(dry_run: bool = False, only: str = "") -> Result:
    """Выпуск всем, кому пора (Subscriber.objects.due()). only — один адрес для проверки (даже не подписанный)."""
    result = Result()
    issues = {lang: build_issue(lang) for lang in ("ru", "uk")}
    if only:
        subs = [Subscriber(email=only, lang="ru")]
    else:
        subs = list(Subscriber.objects.due())
    if not issues["ru"]["articles"]:
        result.notes.append("за неделю нет опубликованных заметок — выпуск не отправлен")
        return result
    if dry_run:
        result.notes += [f"отправили бы: {s.email} ({s.lang})" for s in subs]
        return result
    connection = get_connection()
    try:
        connection.open()
        for sub in subs:
            try:
                issue_message(sub, issues.get(sub.lang, issues["ru"]), connection).send()
            except Exception as exc:  # noqa: BLE001 — один плохой адрес не останавливает выпуск
                result.failed += 1
                result.notes.append(f"{sub.email}: {exc}"[:300])
                continue
            result.sent += 1
            if sub.pk:
                Subscriber.objects.filter(pk=sub.pk).update(last_sent_at=timezone.now(), sent_count=sub.sent_count + 1)
    finally:
        connection.close()
    log.info("newsletter: отправлено %s, ошибок %s", result.sent, result.failed)
    return result
