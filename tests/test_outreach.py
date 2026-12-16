"""Рассылка бизнесам: поиск e-mail, лимит в день, один раз каждому, отписка, страница в админке."""

import smtplib
from datetime import timedelta
from unittest import mock

import pytest
from django.contrib.auth.models import User
from django.core import mail
from django.test import override_settings
from django.utils import timezone

from directory.models import Category, Listing
from inbox import conf as inbox_conf
from inbox.models import MailSettings
from outreach import finder, mailer
from outreach.models import OptOut, OutreachEmail, OutreachSettings

from .helpers import FakeResponse

pytestmark = pytest.mark.django_db
REAL_FIND_EMAIL = finder.find_email


@pytest.fixture(autouse=True)
def no_network():
    """Справочник засеян настоящими бизнесами — в тестах их сайты не открываем."""
    with mock.patch.object(finder, "find_email", return_value="") as fake:
        yield fake


@pytest.fixture
def enabled():
    conf = OutreachSettings.load()
    conf.enabled, conf.per_day, conf.postal_address = True, 3, "1 Test St, Orlando, FL 32801"
    conf.save()
    ms = MailSettings(address="info@tutflorida.com")
    ms.password = "x"
    ms.save()
    inbox_conf.forget()
    yield conf
    inbox_conf.forget()


def business(n, email="", **kw):
    cat = Category.objects.filter(kind=Category.Kind.BUSINESS).first()
    return Listing.objects.create(category=cat, name=f"Бизнес {n}", email=email, **kw)


def test_extract_emails_prefers_own_domain_and_drops_junk():
    page = ('<a href="mailto:Info@Smile.com?subject=hi">x</a> anna@gmail.com someone@other.com '
            'logo@2x.png bad@sentry.io')
    assert finder.extract_emails(page, "smile.com") == ["info@smile.com", "anna@gmail.com"]


def test_platform_and_deep_pages_are_not_scanned():
    assert not finder.scannable("https://www.facebook.com/smile")
    assert not finder.scannable("https://www.adventhealth.com/doctors/someone-123")
    assert not finder.scannable("https://big.org/a/b/c")
    assert finder.scannable("https://smile.com/")


def test_find_email_follows_contact_link():
    pages = {
        "https://smile.com/": FakeResponse(b'<a href="/contact-us">Contact</a>', headers={"Content-Type": "text/html"}),
        "https://smile.com/contact-us": FakeResponse(b"Write: hello@smile.com", headers={"Content-Type": "text/html"}),
    }
    session = mock.Mock()
    session.get.side_effect = lambda url, **kw: pages.get(url, FakeResponse(b"", status=404))
    robots = mock.Mock(allowed=lambda url: True)
    assert REAL_FIND_EMAIL("https://smile.com/", session, robots) == "hello@smile.com"


def test_sends_daily_limit_once_per_business_with_unsubscribe(enabled):
    for n in range(5):
        business(n, email=f"b{n}@shop{n}.com")
    business(9, email="owner@x.com", from_owner=True)

    result = mailer.run()
    assert result.sent == 3 and len(mail.outbox) == 3
    msg = mail.outbox[0]
    assert msg.to == ["b0@shop0.com"]
    assert "Бизнес 0" in msg.body and "/otpiska/" in msg.body and "1 Test St" in msg.body
    assert msg.extra_headers["List-Unsubscribe"].startswith("<http")

    # Повторный запуск в тот же день — лимит исчерпан.
    assert mailer.run().sent == 0
    # Назавтра — только оставшиеся, тем, кому писали, второй раз не пишем; «от владельца» — никогда.
    OutreachEmail.objects.update(created_at=timezone.now() - timedelta(days=1))
    assert mailer.run().sent == 2
    assert sorted(m.to[0] for m in mail.outbox[3:]) == ["b3@shop3.com", "b4@shop4.com"]
    assert mailer.queue().count() == 0


BLOCKED = smtplib.SMTPDataError(550, b"5.4.6 Unusual sending activity detected. Please try after sometime.")


def test_blocked_mailbox_stops_run_and_keeps_queue(enabled):
    for n in range(3):
        business(n, email=f"b{n}@shop{n}.com")
    with mock.patch("django.core.mail.EmailMessage.send", side_effect=[1, BLOCKED, 1]) as send:
        result = mailer.run()
    assert send.call_count == 2  # после отказа ящику больше не пробуем
    assert (result.sent, result.failed) == (1, 0)
    assert "закрыл отправку" in result.notes[-1]
    assert mailer.queue().count() == 2


def test_refused_address_does_not_stop_run(enabled):
    for n in range(2):
        business(n, email=f"b{n}@shop{n}.com")
    refused = smtplib.SMTPRecipientsRefused({"b0@shop0.com": (550, b"5.1.1 User unknown")})
    with mock.patch("django.core.mail.EmailMessage.send", side_effect=[refused, 1]):
        result = mailer.run()
    assert (result.sent, result.failed) == (1, 1)


def test_pause_between_letters_rechecks_queue(enabled):
    items = [business(n, email=f"b{n}@shop{n}.com") for n in range(3)]

    def meanwhile(_seconds):  # пока ждали, второму бизнесу написала кнопка в админке
        OutreachEmail.objects.get_or_create(listing=items[1], email=items[1].email, status="sent")

    with mock.patch.object(mailer.time, "sleep", side_effect=meanwhile) as sleep:
        mailer.run(pause=60)
    assert sleep.call_count == 2
    assert [m.to[0] for m in mail.outbox] == ["b0@shop0.com", "b2@shop2.com"]


def test_admin_button_sends_only_a_few(enabled):
    for n in range(3):
        business(n, email=f"b{n}@shop{n}.com")
    result = mailer.run(limit=2)
    assert result.sent == 2 and "по расписанию" in result.notes[0]


def test_disabled_or_no_smtp_sends_nothing(enabled):
    business(1, email="a@a.com")
    enabled.enabled = False
    enabled.save()
    assert mailer.run().sent == 0
    enabled.enabled = True
    enabled.save()
    MailSettings.objects.all().delete()
    inbox_conf.forget()
    with override_settings(EMAIL_HOST="smtp.resend.com"):  # сервис писем сайта для рассылки не годится
        assert "Почта не настроена" in mailer.run().notes[0]
    assert mail.outbox == []


def test_unsubscribe_needs_post_and_blocks_future_mail(client, enabled):
    listing = business(1, email="a@a.com")
    mailer.run()
    record = OutreachEmail.objects.get()
    assert client.get(f"/otpiska/{record.token}/").status_code == 200
    assert not OptOut.objects.exists()
    client.post(f"/otpiska/{record.token}/")
    assert OptOut.objects.filter(email="a@a.com").exists()

    other = business(2, email="A@a.com")  # тот же адрес у другой записи
    assert other.email == "a@a.com"
    assert listing not in mailer.queue() and other not in mailer.queue()


def test_run_looks_up_emails_when_queue_is_short(enabled, no_network):
    Listing.objects.update(email_checked_at=timezone.now())  # засеянные уже проверены
    listing = business(1, url="https://shop.com/")
    no_network.return_value = "hi@shop.com"
    result = mailer.run()
    listing.refresh_from_db()
    assert listing.email == "hi@shop.com" and listing.email_checked_at
    assert result.emails_found == 1 and result.sent == 1


def test_admin_page_shows_queue_and_preview(client, enabled):
    business(1, email="a@a.com")
    admin = User.objects.create_superuser("boss", "boss@tutflorida.com", "pw")
    client.force_login(admin)
    page = client.get("/admin/outreach/outreachemail/")
    assert page.status_code == 200
    html = page.content.decode()
    assert "Рассылка бизнесам" in html and "a@a.com" in html and "Здравствуйте!" in html

    client.post("/admin/outreach/outreachemail/send-test/")
    assert mail.outbox[-1].to == ["boss@tutflorida.com"] and mail.outbox[-1].subject.startswith("[ТЕСТ]")
    assert not OutreachEmail.objects.exists()


def test_disabled_outreach_still_finds_emails(enabled, no_network):
    """Выключенная рассылка не пишет, но очередь к включению уже готова."""
    Listing.objects.update(email_checked_at=timezone.now())
    listing = business(1, url="https://shop.com/")
    enabled.enabled = False
    enabled.save()
    no_network.return_value = "hi@shop.com"
    result = mailer.run()
    listing.refresh_from_db()
    assert listing.email == "hi@shop.com" and result.sent == 0 and mail.outbox == []
    assert listing in mailer.queue()


@override_settings(OUTREACH_LOOKUP_SYNC=True)
def test_admin_find_emails_button(client, enabled, no_network):
    Listing.objects.update(email_checked_at=timezone.now())
    listing = business(1, url="https://shop.com/")
    no_network.return_value = "hi@shop.com"
    client.force_login(User.objects.create_superuser("boss", "boss@tutflorida.com", "pw"))
    page = client.post("/admin/outreach/outreachemail/find-emails/", follow=True)
    listing.refresh_from_db()
    assert listing.email == "hi@shop.com"
    assert "Ищем e-mail" in page.content.decode() and not mailer.lookup_running()
    # «Отправить сейчас» не ищет почту в запросе: только шлёт.
    with mock.patch.object(mailer, "lookup") as fake_lookup:
        client.post("/admin/outreach/outreachemail/send-now/")
    fake_lookup.assert_not_called()
