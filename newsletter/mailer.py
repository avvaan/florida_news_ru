"""Письма рассылки: подтверждение подписки, приветствие, утренний дайджест, срочное оповещение.

Пока рассылка не включена (см. resend.not_ready_reason), ничего не отправляется: письма только
пишутся в лог — так же, как посты в Telegram до включения в настройках.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.template.loader import render_to_string
from django.utils import timezone

from core.context_processors import telegram_url
from core.models import SiteSettings
from core.seed import DISCLAIMER, SITE_OWNER

from . import digest as digest_module
from . import resend
from .models import Mailing, Subscriber

log = logging.getLogger(__name__)

# В общем для города тексте письма личные ссылки стоят метками — подставляются каждому подписчику.
MANAGE_MARK = "https://manage.invalid/"
UNSUBSCRIBE_MARK = "https://unsubscribe.invalid/"

ALERT_INTERVAL = timedelta(hours=24)  # срочных писем одному подписчику — не чаще раза в сутки
ALERT_MAX_AGE = timedelta(hours=6)    # о старой заметке срочное письмо не шлём
CONFIRM_INTERVAL = timedelta(hours=1)  # письмо с подтверждением на один адрес — не чаще раза в час
PENDING_DAYS = 30                     # неподтверждённые адреса храним месяц


@dataclass
class Outcome:
    recipients: int = 0
    sent: int = 0
    failed: int = 0
    dry_run: bool = False
    note: str = ""

    def __str__(self):
        if self.note and not self.recipients:
            return self.note
        if self.dry_run:
            return f"dry-run: {self.recipients} писем в лог ({self.note})"
        return f"отправлено {self.sent} из {self.recipients}" + (f", ошибок {self.failed}: {self.note}" if self.failed else "")


def absolute(path: str) -> str:
    return path if path.startswith("http") else f"{settings.SITE_URL}{path}"


def base_context(conf: SiteSettings, medium: str, campaign: str) -> dict:
    return {
        "site_name": settings.SITE_NAME,
        "site_url": settings.SITE_URL,
        "site_owner": SITE_OWNER,
        "disclaimer": DISCLAIMER,
        "postal_address": conf.newsletter_postal_address.strip(),
        "contact_email": conf.contact_email,
        "telegram_url": telegram_url(conf),
        "utm": f"utm_source=email&utm_medium={medium}&utm_campaign={campaign}",
        "manage_url": MANAGE_MARK,
        "unsubscribe_url": UNSUBSCRIBE_MARK,
        "year": timezone.localdate().year,
    }


def render(name: str, context: dict) -> tuple[str, str]:
    """HTML и текстовая версия письма."""
    return (render_to_string(f"newsletter/email/{name}.html", context),
            render_to_string(f"newsletter/email/{name}.txt", context).strip() + "\n")


def message_for(subscriber: Subscriber, subject: str, html: str, text: str, conf: SiteSettings,
                *, bulk: bool = True) -> dict:
    """Письмо в формате Resend с личными ссылками подписчика.

    Заголовки List-Unsubscribe нужны почтовым сервисам для кнопки «Отписаться» в один клик.
    """
    manage = absolute(subscriber.get_manage_url())
    unsubscribe = absolute(subscriber.get_unsubscribe_url())
    message = {
        "from": settings.NEWSLETTER_FROM,
        "to": [subscriber.email],
        "subject": subject[:200],
        "html": html.replace(MANAGE_MARK, manage).replace(UNSUBSCRIBE_MARK, unsubscribe),
        "text": text.replace(MANAGE_MARK, manage).replace(UNSUBSCRIBE_MARK, unsubscribe),
    }
    if conf.contact_email:
        message["reply_to"] = conf.contact_email
    if bulk:
        message["headers"] = {
            "List-Unsubscribe": f"<{unsubscribe}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        }
    return message


def deliver(messages: list[dict], key: str = "", *, dry_run: bool = False,
            quick: bool = False) -> tuple[list[bool], Outcome]:
    """Отправляет письма; возвращает, какие приняты, и итог. В dry-run — только лог."""
    outcome = Outcome(recipients=len(messages))
    reason = "проверочный запуск" if dry_run else resend.not_ready_reason()
    if reason:
        outcome.dry_run, outcome.note = True, reason
        for m in messages[:3]:
            log.info("[E-mail dry-run: %s] кому: %s | тема: %s", reason, m["to"][0], m["subject"])
        return [False] * len(messages), outcome
    if not messages:
        return [], outcome
    errors = resend.send_many(messages, key, quick=quick)
    outcome.sent = errors.count("")
    outcome.failed = len(errors) - outcome.sent
    outcome.note = next((e for e in errors if e), "")
    if outcome.failed:
        log.warning("Рассылка: %s из %s писем не принято, первая ошибка: %s",
                    outcome.failed, len(errors), outcome.note)
    return [not e for e in errors], outcome


# --- Подписка -----------------------------------------------------------------

def send_confirmation(subscriber: Subscriber) -> Outcome:
    conf = SiteSettings.load()
    context = {
        **base_context(conf, "confirm", "subscribe"),
        "subscriber": subscriber,
        "confirm_url": absolute(subscriber.get_confirm_url()),
    }
    html, text = render("confirm", context)
    message = message_for(subscriber, f"Подтвердите подписку на {settings.SITE_NAME}", html, text, conf, bulk=False)
    _, outcome = deliver([message], quick=True)
    if not outcome.dry_run and outcome.sent:
        subscriber.confirm_sent_at = timezone.now()
        subscriber.save(update_fields=["confirm_sent_at"])
    return outcome


def send_welcome(subscriber: Subscriber, *, already: bool = False) -> Outcome:
    """Приветствие после подтверждения. already — напоминание тому, кто подписан и подписался снова."""
    conf = SiteSettings.load()
    context = {**base_context(conf, "welcome", "subscribe"), "subscriber": subscriber, "already": already}
    html, text = render("welcome", context)
    subject = "Вы уже подписаны на Florida RU" if already else "Вы подписаны: что и когда будет приходить"
    _, outcome = deliver([message_for(subscriber, subject, html, text, conf)], quick=True)
    if already and outcome.sent:
        subscriber.confirm_sent_at = timezone.now()
        subscriber.save(update_fields=["confirm_sent_at"])
    return outcome


# --- Дайджест -------------------------------------------------------------------

def render_digest(issue: digest_module.Digest, conf: SiteSettings | None = None) -> tuple[str, str]:
    conf = conf or SiteSettings.load()
    context = {
        **base_context(conf, "digest", f"{issue.date:%Y-%m-%d}"),
        "d": issue,
        "static_url": absolute(settings.STATIC_URL),
    }
    return render("digest", context)


def send_digest(*, now=None, dry_run: bool = False, force: bool = False, say=log.info) -> Outcome:
    """Утренний выпуск всем подтверждённым подписчикам. Повторный запуск в тот же день досылает
    тем, кто ещё не получил, — дважды одному подписчику выпуск не уходит."""
    now = now or timezone.now()
    conf = SiteSettings.load()
    Subscriber.objects.filter(
        status=Subscriber.Status.PENDING, created_at__lt=now - timedelta(days=PENDING_DAYS),
    ).delete()
    content = digest_module.collect(now)
    today = content.date
    subscribers = list(
        Subscriber.objects.active().exclude(last_digest_on=today).select_related("region").order_by("pk")
    )
    if not content.worth_sending and not force:
        outcome = Outcome(note=f"выпуск пропущен: за сутки {len(content.articles)} заметок, срочного нет")
        _log_mailing(Mailing.Kind.DIGEST, outcome, dry_run=dry_run or not resend.ready(conf))
        say(f"Дайджест: {outcome}")
        return outcome
    if not subscribers:
        outcome = Outcome(note="некому отправлять: подтверждённых подписчиков нет или все уже получили выпуск")
        say(f"Дайджест: {outcome}")
        return outcome

    rendered: dict = {}   # город → (выпуск, html, текст): для одного города письмо собирается один раз
    messages = []
    for subscriber in subscribers:
        region = subscriber.local_region
        key = region.pk if region else None
        if key not in rendered:
            issue = digest_module.build(region, content)
            rendered[key] = (issue, *render_digest(issue, conf))
        issue, html, text = rendered[key]
        messages.append(message_for(subscriber, issue.subject, html, text, conf))

    accepted, outcome = deliver(messages, key=f"digest/{today:%Y-%m-%d}", dry_run=dry_run)
    done = [s.pk for s, ok in zip(subscribers, accepted) if ok]
    Subscriber.objects.filter(pk__in=done).update(last_digest_on=today)
    lead = next(iter(rendered.values()))[0]
    _log_mailing(Mailing.Kind.DIGEST, outcome, article=lead.lead, subject=lead.subject, dry_run=outcome.dry_run)
    say(f"Дайджест: {outcome}")
    return outcome


# --- Срочное ---------------------------------------------------------------------

def render_alert(article, conf: SiteSettings | None = None) -> tuple[str, str]:
    conf = conf or SiteSettings.load()
    return render("alert", {**base_context(conf, "alert", article.slug), "article": article})


def send_alert(article, *, now=None) -> Outcome:
    """Срочное письмо о только что опубликованной заметке — подписчикам её города.

    Не чаще раза в сутки одному подписчику и один раз на заметку.
    """
    now = now or timezone.now()
    if article.status != "published" or not article.urgent_now:
        return Outcome(note="не срочное — письмо не нужно")
    if article.published_at and article.published_at < now - ALERT_MAX_AGE:
        return Outcome(note="заметка старая — срочное письмо не шлём")
    if Mailing.objects.filter(kind=Mailing.Kind.ALERT, article=article, dry_run=False, sent__gt=0).exists():
        return Outcome(note="уже отправлено")
    conf = SiteSettings.load()
    subscribers = list(
        Subscriber.objects.active().filter(urgent_alerts=True).for_article(article)
        .exclude(last_alert_at__gt=now - ALERT_INTERVAL).order_by("pk")
    )
    if not subscribers:
        return Outcome(note="некому отправлять")
    html, text = render_alert(article, conf)
    subject = f"🚨 {article.title}"
    messages = [message_for(s, subject, html, text, conf) for s in subscribers]
    accepted, outcome = deliver(messages, key=f"alert/{article.pk}")
    done = [s.pk for s, ok in zip(subscribers, accepted) if ok]
    Subscriber.objects.filter(pk__in=done).update(last_alert_at=now)
    _log_mailing(Mailing.Kind.ALERT, outcome, article=article, subject=subject, dry_run=outcome.dry_run)
    return outcome


def _log_mailing(kind: str, outcome: Outcome, *, article=None, subject: str = "", dry_run: bool = False) -> Mailing:
    return Mailing.objects.create(
        kind=kind, article=article, subject=subject[:200], recipients=outcome.recipients, sent=outcome.sent,
        failed=outcome.failed, dry_run=dry_run, note=outcome.note[:500],
    )
