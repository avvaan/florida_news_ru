"""Письмо организатору: «ваше событие опубликовано в афише».

Отправляется с почты сайта (inbox.backend: ящик из админки «Почта → Настройки почты», иначе EMAIL_HOST).
Само — когда заявку одобрил ИИ (moderation.moderate) или редакция через API (/api/v1/events/<id>/approve/);
вручную — командой API /api/v1/events/<id>/notify-published/ (можно на другой адрес) и действием в админке.

Повторно само не уходит: время отправки хранится в Event.organizer_notified_at.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import EmailMessage
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import override

from .models import Event

log = logging.getLogger(__name__)


class NotReady(Exception):
    """Почта сайта не настроена или событие не опубликовано — письмо не отправить."""


TEXTS = {
    "ru": {
        "subject": "«{title}» опубликовано в афише {site}",
        "hello": "Здравствуйте, {name}!",
        "hello_anon": "Здравствуйте!",
        "body": (
            "Спасибо, что рассказали нам о событии. «{title}» ({when}) одобрено и опубликовано в афише {site}:\n"
            "{url}\n\n"
            "Описание мы могли немного сократить. Если нужно что-то поправить — дату, время, описание или ссылку, — "
            "просто ответьте на это письмо.\n\n"
            "Редакция {site}\n{site_url}\n"
        ),
    },
    "uk": {
        "subject": "«{title}» опубліковано в афіші {site}",
        "hello": "Вітаємо, {name}!",
        "hello_anon": "Вітаємо!",
        "body": (
            "Дякуємо, що розповіли нам про подію. «{title}» ({when}) схвалено й опубліковано в афіші {site}:\n"
            "{url}\n\n"
            "Опис ми могли трохи скоротити. Якщо треба щось виправити — дату, час, опис чи посилання, — "
            "просто дайте відповідь на цей лист.\n\n"
            "Редакція {site}\n{site_url}\n"
        ),
    },
}


def ready() -> bool:
    from inbox.conf import email_ready

    return email_ready()


def build(event: Event, to: str) -> EmailMessage:
    lang = "uk" if event.language == "uk" else "ru"
    texts = TEXTS[lang]
    with override(lang):
        when = date_format(event.starts_on, "j E Y")
        if event.starts_at:
            when += f", {event.starts_at:%H:%M}"
    site = getattr(settings, "SITE_NAME", "") or "TutFlorida"
    values = {"title": event.title, "when": when, "site": site, "site_url": settings.SITE_URL,
              "url": f"{settings.SITE_URL}{event.get_absolute_url()}"}
    name = (event.contact_name or "").strip()
    hello = texts["hello"].format(name=name) if name else texts["hello_anon"]
    return EmailMessage(subject=texts["subject"].format(**values),
                        body=f"{hello}\n\n{texts['body'].format(**values)}",
                        from_email=settings.DEFAULT_FROM_EMAIL, to=[to])


def send_published(event: Event, to: str = "") -> str:
    """Отправляет письмо (на to или на контакт из заявки) и запоминает время. Возвращает адрес."""
    to = (to or event.contact_email or "").strip()
    if event.status != Event.Status.APPROVED:
        raise NotReady("Событие не опубликовано")
    if not to:
        raise NotReady("Нет адреса: в заявке не указан e-mail")
    if not ready():
        raise NotReady("Почта сайта не настроена: «Почта → Настройки почты» в админке")
    build(event, to).send()
    event.organizer_notified_at = timezone.now()
    event.save(update_fields=["organizer_notified_at"])
    log.info("Афиша %s: письмо о публикации отправлено на %s", event.pk, to)
    return to


def notify_once(event: Event) -> None:
    """Само после одобрения: один раз, на адрес из заявки. Сбой почты не мешает публикации."""
    if event.organizer_notified_at or not event.contact_email:
        return
    try:
        send_published(event)
    except NotReady as exc:
        log.info("Афиша %s: письмо о публикации не отправлено — %s", event.pk, exc)
    except Exception:  # SMTP недоступен и т. п.: событие уже опубликовано, письмо можно повторить
        log.exception("Афиша %s: письмо о публикации не отправлено", event.pk)
