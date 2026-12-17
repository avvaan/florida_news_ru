"""Письма рассылки: подтверждение подписки, приветствие, утренний и недельный выпуск, срочное письмо.

Письма уходят той же почтой, что и остальные письма сайта (EMAIL_HOST — Resend, см. README → «Почта редакции
в админке»). Что попадает в выпуск — newsletter/digest.py."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.template.loader import render_to_string
from django.utils import timezone, translation

from core.context_processors import telegram_url
from core.models import SiteSettings
from core.seed import SITE_OWNER

from . import digest
from .models import Mailing, Subscriber

log = logging.getLogger(__name__)

# В общем для города и языка тексте письма личные ссылки стоят метками — подставляются каждому подписчику.
MANAGE_MARK = "https://manage.invalid/"
UNSUBSCRIBE_MARK = "https://unsubscribe.invalid/"
# Место для строки «письмо стало ежедневным» — её видят только те, кто подписывался на письмо раз в неделю.
NOTICE_MARK_HTML = "<!--switch-notice-->"
NOTICE_MARK_TEXT = "[[switch-notice]]\n"

ALERT_INTERVAL = timedelta(hours=24)  # срочных писем одному подписчику — не чаще раза в сутки
ALERT_MAX_AGE = timedelta(hours=6)    # о старой заметке срочное письмо не шлём
LANGS = ("ru", "uk")


@dataclass
class Result:
    sent: int = 0
    failed: int = 0
    notes: list = field(default_factory=list)

    def __str__(self):
        return f"отправлено {self.sent}, ошибок {self.failed}" + (f" ({self.notes[0]})" if self.notes else "")


def absolute(path: str) -> str:
    return path if path.startswith("http") else f"{settings.SITE_URL}{path}"


def base_context(medium: str, campaign: str) -> dict:
    conf = SiteSettings.load()
    return {
        "site_url": settings.SITE_URL,
        "site_owner": SITE_OWNER,
        "postal_address": conf.newsletter_postal_address.strip(),
        "telegram_url": telegram_url(conf),
        "utm": f"utm_source=email&utm_medium={medium}&utm_campaign={campaign}",
        "manage_url": MANAGE_MARK,
        "unsubscribe_url": UNSUBSCRIBE_MARK,
    }


def lang_of(sub: Subscriber) -> str:
    return sub.lang if sub.lang in LANGS else "ru"


def render_notice(lang: str) -> tuple[str, str]:
    """Строка «письмо стало ежедневным» (текст и HTML) на языке lang."""
    with translation.override(lang):
        context = {"manage_url": MANAGE_MARK}
        return (render_to_string("newsletter/_switch_notice.txt", context),
                render_to_string("newsletter/_switch_notice.html", context))


def personal(text: str, sub: Subscriber, notice: tuple[str, str] = ("", "")) -> str:
    """Подставляет в общий текст письма личное: строку о переходе на ежедневное письмо (или убирает её место)
    и ссылки подписчика."""
    text = text.replace(NOTICE_MARK_TEXT, notice[0]).replace(NOTICE_MARK_HTML, notice[1])
    return (text.replace(MANAGE_MARK, absolute(sub.manage_path()))
            .replace(UNSUBSCRIBE_MARK, absolute(sub.unsubscribe_path())))


def message_for(sub: Subscriber, subject: str, text: str, html: str = "",
                notice: tuple[str, str] = ("", "")) -> EmailMultiAlternatives:
    """Письмо подписчику с его личными ссылками. Заголовки List-Unsubscribe — кнопка «Отписаться» в почте."""
    message = EmailMultiAlternatives(
        subject=subject, body=personal(text, sub, notice), from_email=settings.DEFAULT_FROM_EMAIL, to=[sub.email],
        headers={"List-Unsubscribe": f"<{absolute(sub.unsubscribe_path())}>",
                 "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"},
    )
    if html:
        message.attach_alternative(personal(html, sub, notice), "text/html")
    return message


def deliver(pairs: list, result: Result, on_sent) -> None:
    """Отправляет письма одним соединением. pairs — (подписчик, письмо); один плохой адрес не останавливает
    остальных. on_sent(подписчик) — отметить получившего."""
    connection = get_connection()
    try:
        connection.open()
        for sub, message in pairs:
            message.connection = connection
            try:
                message.send()
            except Exception as exc:  # noqa: BLE001
                result.failed += 1
                result.notes.append(f"{sub.email}: {exc}"[:300])
                continue
            result.sent += 1
            if sub.pk:
                on_sent(sub)
    finally:
        connection.close()


# --- Подписка -----------------------------------------------------------------

def send_confirmation(sub: Subscriber) -> None:
    with translation.override(sub.lang):
        context = {"sub": sub, "confirm_url": absolute(sub.confirm_path()), "site_url": settings.SITE_URL}
        subject = render_to_string("newsletter/confirm_subject.txt", context).strip()
        body = render_to_string("newsletter/confirm_email.txt", context)
    EmailMultiAlternatives(subject=subject, body=body, from_email=settings.DEFAULT_FROM_EMAIL, to=[sub.email]).send()
    sub.confirm_sent_at = timezone.now()
    sub.save(update_fields=["confirm_sent_at"])


def render_welcome(sub: Subscriber) -> tuple[str, str]:
    with translation.override(lang_of(sub)):
        context = {**base_context("welcome", "subscribe"), "sub": sub}
        return (render_to_string("newsletter/welcome_subject.txt", context).strip(),
                render_to_string("newsletter/welcome_email.txt", context))


def send_welcome(sub: Subscriber) -> None:
    """После подтверждения: что и когда будет приходить, где сменить город и частоту."""
    subject, body = render_welcome(sub)
    message_for(sub, subject, body).send()


# --- Выпуски --------------------------------------------------------------------

def render_issue(issue: digest.Issue, lang: str) -> tuple[str, str, str]:
    """Тема, текст и HTML выпуска на языке lang (заголовки — переведённые, если перевод есть)."""
    with translation.override(lang):
        context = {**base_context(issue.kind, f"{issue.date:%Y-%m-%d}"), "d": issue}
        if issue.lead:
            context["lead_paragraphs"], context["lead_more"] = digest.lead_excerpt(issue.lead)
        return (render_to_string("newsletter/issue_subject.txt", context).strip()[:200],
                render_to_string("newsletter/issue.txt", context),
                render_to_string("newsletter/issue.html", context))


def send_issue(kind: str = Mailing.Kind.DAILY, *, now=None, dry_run: bool = False, only: str = "",
               region=None, force: bool = False) -> Result:
    """Выпуск всем, кому пора (Subscriber.objects.due). Повторный запуск досылает только тем, кто не получил.
    only — один адрес для проверки (даже не подписанный), region — его город."""
    now = now or timezone.now()
    result = Result()
    content = digest.collect(kind, now)
    if only:
        subs = [Subscriber(email=only, lang="ru", region=region, frequency=kind)]
    else:
        subs = list(Subscriber.objects.due(kind, now).select_related("region").order_by("pk"))
    if not content.worth_sending and not (force or only):
        result.notes.append(
            "за неделю нет опубликованных заметок — выпуск не отправлен" if content.weekly else
            f"за сутки заметок: {len(content.articles)}, срочного нет — утренний выпуск пропущен")
        if subs and not dry_run:
            Mailing.objects.create(kind=kind, note=result.notes[0])
        return result
    if dry_run:
        result.notes += [f"отправили бы: {s.email} ({s.lang}, {s.region or 'вся Флорида'})" for s in subs]
        return result
    if not subs:
        return result

    rendered: dict = {}   # (язык, город) → выпуск и его письмо: собирается один раз
    notices: dict = {}    # язык → строка о переходе на ежедневное письмо
    pairs = []
    for sub in subs:
        city = sub.region if sub.region and not sub.region.is_statewide else None
        key = (lang_of(sub), city.pk if city else None)
        if key not in rendered:
            issue = digest.build(city, content, key[0])
            rendered[key] = (issue, *render_issue(issue, key[0]))
        _, subject, text, html = rendered[key]
        notice = ("", "")
        if sub.switch_notice and kind == Mailing.Kind.DAILY:
            notice = notices.setdefault(key[0], render_notice(key[0]))
        pairs.append((sub, message_for(sub, f"[Проверка] {subject}" if only else subject, text, html, notice)))

    def mark(sub):
        # Строку о переходе читатель увидел — в следующих письмах её нет. Недельным подписчикам она не нужна.
        Subscriber.objects.filter(pk=sub.pk).update(last_sent_at=timezone.now(), sent_count=sub.sent_count + 1,
                                                    switch_notice=False)

    deliver(pairs, result, mark)
    if not only:
        issue, subject = next(iter(rendered.values()))[:2]
        Mailing.objects.create(kind=kind, article=issue.lead, subject=subject, sent=result.sent,
                               failed=result.failed, note=(result.notes[0] if result.notes else "")[:500])
    log.info("newsletter (%s): отправлено %s, ошибок %s", kind, result.sent, result.failed)
    return result


# --- Срочное ---------------------------------------------------------------------

def render_alert(article, lang: str) -> tuple[str, str, str]:
    with translation.override(lang):
        context = {**base_context("alert", article.slug), "article": article}
        context["lead_paragraphs"], context["lead_more"] = digest.lead_excerpt(article)
        return (f"🚨 {article.tr.title}"[:200],
                render_to_string("newsletter/alert.txt", context),
                render_to_string("newsletter/alert.html", context))


def send_alert(article, *, now=None) -> str:
    """Срочное письмо о только что опубликованной заметке — подписчикам её города, кто не отключил срочные.
    Не чаще раза в сутки одному подписчику и один раз на заметку. Возвращает краткий итог для журнала."""
    now = now or timezone.now()
    if article.status != "published" or not article.urgent_now:
        return "не срочное — письмо не нужно"
    if article.published_at and article.published_at < now - ALERT_MAX_AGE:
        return "заметка старая — срочное письмо не шлём"
    if Mailing.objects.filter(kind=Mailing.Kind.ALERT, article=article, sent__gt=0).exists():
        return "уже отправлено"
    subs = list(Subscriber.objects.active().filter(urgent_alerts=True).for_article(article)
                .exclude(last_alert_at__gt=now - ALERT_INTERVAL).order_by("pk"))
    if not subs:
        return "некому отправлять"
    rendered = {lang: render_alert(article, lang) for lang in {lang_of(s) for s in subs}}
    result = Result()
    pairs = [(sub, message_for(sub, *rendered[lang_of(sub)])) for sub in subs]
    deliver(pairs, result, lambda sub: Subscriber.objects.filter(pk=sub.pk).update(last_alert_at=now))
    Mailing.objects.create(kind=Mailing.Kind.ALERT, article=article, subject=f"🚨 {article.title}"[:200],
                           sent=result.sent, failed=result.failed, note=(result.notes[0] if result.notes else "")[:500])
    return str(result)
