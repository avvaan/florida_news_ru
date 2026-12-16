"""Ежедневная отправка: до N писем в день, каждому бизнесу один раз, без отписавшихся."""

import logging
import smtplib
import threading
import time
from dataclasses import dataclass, field

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import close_old_connections
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from core.models import SiteSettings
from directory.models import Category, Listing
from inbox import conf as inbox_conf
from inbox.backend import mailbox_connection

from . import finder
from .models import OptOut, OutreachEmail, OutreachSettings

log = logging.getLogger(__name__)

LOOKUP_PER_RUN = 100  # сколько сайтов бизнесов без почты проверяем за ежедневный запуск
LOOKUP_IN_ADMIN = 50  # кнопка «Найти e-mail» в админке (идёт в фоне)
# Много писем подряд — и почтовый сервер закрывает ящик на несколько часов, а с него же уходят коды входа на сайт.
PAUSE = 60  # секунд между письмами в ежедневном запуске
SEND_IN_ADMIN = 5  # писем за одно нажатие кнопки: запрос не может ждать с паузами


@dataclass
class Result:
    sent: int = 0
    failed: int = 0
    looked_up: int = 0
    emails_found: int = 0
    notes: list[str] = field(default_factory=list)


def sent_today() -> int:
    start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    return OutreachEmail.objects.filter(status=OutreachEmail.Status.SENT, created_at__gte=start).count()


def queue():
    """Кому ещё не писали: активные бизнесы с почтой, не от владельца, адрес не отписан и не использован."""
    used = OutreachEmail.objects.values("email")
    opted_out = OptOut.objects.values("email")
    return (Listing.objects.filter(is_active=True, category__kind=Category.Kind.BUSINESS, from_owner=False)
            .exclude(email="").exclude(outreach__isnull=False)
            .exclude(email__in=used).exclude(email__in=opted_out)
            .select_related("category").order_by("created_at", "pk"))


def needs_lookup():
    return (Listing.objects.filter(is_active=True, category__kind=Category.Kind.BUSINESS, from_owner=False,
                                   email="", email_checked_at__isnull=True)
            .exclude(url="").order_by("created_at", "pk"))


def postal_address(conf: OutreachSettings) -> str:
    return conf.postal_address.strip() or " ".join(SiteSettings.load().dmca_agent_address.split())


def mailbox():
    """Настройки почтового ящика из админки («Почта → Настройки почты»), если они заполнены."""
    try:
        ms = inbox_conf.mail_settings()
    except Exception:  # noqa: BLE001 — до миграций таблицы нет
        return None
    return ms if ms.can_send else None


def smtp_ready() -> bool:
    """Ящик настроен в админке. Сервис писем сайта (EMAIL_HOST) не годится: он запрещает такие рассылки."""
    return mailbox() is not None


def sender(conf: OutreachSettings) -> str:
    if conf.from_email:
        return conf.from_email
    ms = mailbox()
    return ms.from_header if ms else settings.DEFAULT_FROM_EMAIL


def mailbox_blocked(exc: Exception) -> bool:
    """Сервер закрыл отправку всему ящику (Zoho: 550 5.4.6 Unusual sending activity), адрес получателя ни при чём."""
    return "5.4.6" in str(exc) or "unusual sending activity" in str(exc).lower()


def unsubscribe_url(record: OutreachEmail) -> str:
    return settings.SITE_URL + reverse("outreach:unsubscribe", args=[record.token])


def render(conf: OutreachSettings, listing: Listing, record: OutreachEmail) -> tuple[str, str]:
    values = {"name": listing.name, "listing_url": settings.SITE_URL + listing.get_absolute_url(),
              "update_url": settings.SITE_URL + listing.get_update_url()}
    body = conf.body
    for key, value in values.items():
        body = body.replace("{" + key + "}", value)
    footer = ["", "—", "Вы получили это письмо, потому что ваш бизнес есть в справочнике tutflorida.com.",
              f"Больше не писать вам: {unsubscribe_url(record)}"]
    if address := postal_address(conf):
        footer.append(address)
    return conf.subject.replace("{name}", listing.name), body.rstrip() + "\n" + "\n".join(footer) + "\n"


def build_message(conf: OutreachSettings, listing: Listing, record: OutreachEmail, connection=None) -> EmailMessage:
    subject, body = render(conf, listing, record)
    link = unsubscribe_url(record)
    from_addr = sender(conf)
    return EmailMessage(
        subject=subject, body=body, from_email=from_addr, to=[record.email], reply_to=[from_addr],
        connection=connection,
        headers={"List-Unsubscribe": f"<{link}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"},
    )


def lookup(result: Result, limit: int = LOOKUP_PER_RUN) -> None:
    """Пополняет очередь: ищет почту на сайтах бизнесов, пока её меньше чем на два дня рассылки."""
    if queue().count() >= OutreachSettings.load().per_day * 2:
        return
    batch = list(needs_lookup()[:limit])
    result.looked_up = len(batch)
    result.emails_found = finder.fill_emails(batch)


def run(dry_run: bool = False, force: bool = False, find: bool = True, pause: int = 0,
        limit: int | None = None) -> Result:
    """find=False — без поиска почты (кнопка в админке: долгий поиск не держит запрос).

    pause — секунд между письмами, limit — не больше стольких писем за этот запуск.
    """
    conf = OutreachSettings.load()
    result = Result()
    # Адреса ищем и при выключенной рассылке: к включению очередь уже готова.
    if find and not dry_run:
        lookup(result)
    if not conf.enabled and not force:
        result.notes.append("Рассылка выключена в настройках — ничего не отправлено")
        return result
    if not smtp_ready() and not dry_run:
        result.notes.append("Почта не настроена (Админка → Почта → Настройки почты) — ничего не отправлено")
        return result
    if not postal_address(conf):
        result.notes.append("Нет почтового адреса отправителя в подвале письма (требование CAN-SPAM)")

    left = max(conf.per_day - sent_today(), 0)
    if left == 0:
        result.notes.append(f"Сегодня уже отправлено {conf.per_day} — лимит исчерпан")
        return result
    if limit is not None and left > limit:
        result.notes.append(f"За одно нажатие — не больше {limit} писем, остальные уйдут по расписанию с паузами")
        left = limit

    listings = []
    for listing in queue():
        if len(listings) >= left:
            break
        if listing.email.lower() not in {x.email.lower() for x in listings}:
            listings.append(listing)
    if dry_run:
        for listing in listings:
            result.notes.append(f"отправили бы: {listing.name} <{listing.email}>")
        return result

    connection = mailbox_connection()
    try:
        if not pause:  # с паузами у каждого письма своё соединение: простаивающее сервер закроет сам
            connection.open()
        for n, listing in enumerate(listings):
            if pause and n:
                time.sleep(pause)
                # За время паузы письмо могла отправить кнопка в админке, а бизнес — отписаться.
                if not queue().filter(pk=listing.pk).exists():
                    continue
            record = OutreachEmail(listing=listing, email=listing.email.lower(), status=OutreachEmail.Status.SENT)
            try:
                build_message(conf, listing, record, connection).send()
            except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as exc:
                if mailbox_blocked(exc):  # бизнес остаётся в очереди, следующие письма только продлят блокировку
                    log.error("outreach: почтовый сервер закрыл отправку с ящика: %s", exc)
                    result.notes.append("Почтовый сервер временно закрыл отправку с ящика (слишком много писем "
                                        "подряд). Остальные письма уйдут в следующие дни")
                    break
                record.status, record.error = OutreachEmail.Status.FAILED, str(exc)[:1000]
                result.failed += 1
            else:
                result.sent += 1
            record.save()
    finally:
        connection.close()
    log.info("outreach: отправлено %s, не принято %s", result.sent, result.failed)
    return result


_lookup_lock = threading.Lock()


def lookup_running() -> bool:
    return _lookup_lock.locked()


def _lookup_in_background(limit: int) -> None:
    close_old_connections()
    try:
        found = finder.fill_emails(list(needs_lookup()[:limit]))
        log.info("outreach: поиск из админки, найдено e-mail: %s", found)
    except Exception:  # noqa: BLE001 — сайты бизнесов бывают какими угодно
        log.exception("outreach: сбой фонового поиска e-mail")
    finally:
        _lookup_lock.release()
        close_old_connections()


def start_lookup(limit: int = LOOKUP_IN_ADMIN) -> bool:
    """Поиск почты в фоне (кнопка в админке). False — поиск уже идёт."""
    if not _lookup_lock.acquire(blocking=False):
        return False
    if getattr(settings, "OUTREACH_LOOKUP_SYNC", False):
        _lookup_in_background(limit)
    else:
        threading.Thread(target=_lookup_in_background, args=(limit,), daemon=True).start()
    return True


def unsubscribe(record: OutreachEmail) -> None:
    OptOut.objects.get_or_create(email=record.email.strip().lower())


def stats() -> dict:
    conf = OutreachSettings.load()
    businesses = Listing.objects.filter(is_active=True, category__kind=Category.Kind.BUSINESS, from_owner=False)
    return {
        "conf": conf,
        "smtp_ready": smtp_ready(),
        "sender": sender(conf),
        "postal_address": postal_address(conf),
        "sent_today": sent_today(),
        "sent_total": OutreachEmail.objects.filter(status=OutreachEmail.Status.SENT).count(),
        "failed_total": OutreachEmail.objects.filter(status=OutreachEmail.Status.FAILED).count(),
        "optouts": OptOut.objects.count(),
        "queue_count": queue().count(),
        "queue_next": list(queue()[: conf.per_day]),
        "businesses": businesses.count(),
        "with_email": businesses.exclude(email="").count(),
        "to_lookup": needs_lookup().count(),
        "lookup_running": lookup_running(),
        "lookup_batch": LOOKUP_IN_ADMIN,
        "no_site": businesses.filter(email="").filter(Q(url="") | Q(email_checked_at__isnull=False)).count(),
    }
