"""Рассылка по e-mail: подписка с подтверждением, дайджест, срочные письма, отписка, вебхук Resend."""

import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta
from io import StringIO
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import Client, override_settings
from django.utils import timezone

from core.models import Page, SiteSettings
from events.models import Event
from news.models import Article, ArticleSource, Region, Topic
from newsletter import digest, mailer, resend
from newsletter.forms import make_stamp
from newsletter.models import Mailing, Subscriber
from sources.models import WeatherAlert

from .helpers import FakeResponse

pytestmark = pytest.mark.django_db

SECRET = "whsec_" + base64.b64encode(b"test-signing-secret").decode()


@pytest.fixture
def outbox():
    """Рассылка включена, Resend подменён: возвращает список запросов (адрес, тело, заголовки)."""
    conf = SiteSettings.load()
    conf.newsletter_enabled = True
    conf.newsletter_postal_address = "123 Main St, Miami, FL 33101"
    conf.save()
    calls = []

    def post(url, json=None, headers=None, timeout=None):
        calls.append((url.removeprefix(resend.API_URL), json, headers))
        return FakeResponse(status=200, json_data={"data": []})

    with override_settings(RESEND_API_KEY="re_test", SITE_URL="https://florida-ru.test"), \
            mock.patch("newsletter.resend.requests.post", side_effect=post), \
            mock.patch("newsletter.resend.time.sleep"):
        yield calls


def region(slug):
    return Region.objects.get(slug=slug)


def make_article(title, region_slug="florida", *, score=6, hours_ago=2, topic="laws", **kw):
    defaults = dict(
        title=title, teaser=f"Анонс: {title}", body="Первый абзац.\n\nВторой абзац.", region=region(region_slug),
        topic=Topic.objects.get(slug=topic), status=Article.Status.PUBLISHED, score=score,
        published_at=timezone.now() - timedelta(hours=hours_ago),
    )
    defaults.update(kw)
    return Article.objects.create(**defaults)


def make_subscriber(email, region_slug="miami", **kw):
    defaults = dict(email=email, region=region(region_slug), status=Subscriber.Status.ACTIVE,
                    confirmed_at=timezone.now())
    defaults.update(kw)
    return Subscriber.objects.create(**defaults)


def form_data(**kw):
    data = {"email": "Anna@Example.com", "region": region("miami").pk, "website": "",
            "stamp": make_stamp(time.time() - 10)}
    data.update(kw)
    return data


def sent_messages(calls):
    """Все письма из запросов: пачка — список, одиночное письмо — словарь."""
    return [m for _, body, _ in calls for m in (body if isinstance(body, list) else [body])]


# --- Включение ---------------------------------------------------------------------

def test_off_by_default_no_form_no_page(client):
    assert resend.not_ready_reason() == "рассылка выключена в настройках сайта"
    html = client.get("/").content.decode()
    assert "mail-cta" not in html and "/subscribe/" not in html
    assert client.get("/subscribe/").status_code == 404


def test_enabling_requires_postal_address_and_key():
    conf = SiteSettings.load()
    conf.newsletter_enabled = True
    with pytest.raises(ValidationError):
        conf.full_clean()
    conf.newsletter_postal_address = "123 Main St, Miami, FL 33101"
    conf.full_clean()
    conf.save()
    assert resend.not_ready_reason() == "не задан RESEND_API_KEY"
    with override_settings(RESEND_API_KEY="re_test"):
        assert resend.ready()


def test_form_is_on_site_when_enabled(client, outbox):
    html = client.get("/").content.decode()
    assert 'class="mail-cta"' in html and 'action="/subscribe/"' in html and "Рассылка на e-mail" in html
    assert client.get("/subscribe/").status_code == 200


# --- Подписка ------------------------------------------------------------------------

def test_subscribe_confirm_welcome(client, outbox):
    resp = client.post("/subscribe/", form_data())
    assert resp.status_code == 302 and resp["Location"] == "/subscribe/sent/"
    sub = Subscriber.objects.get()
    assert (sub.email, sub.status, sub.region.slug) == ("anna@example.com", "pending", "miami")
    assert sub.confirm_sent_at and sub.ip_hash

    path, message, headers = outbox[0]
    confirm_url = f"https://florida-ru.test/subscribe/confirm/{sub.token}/"
    assert path == "/emails" and headers["Authorization"] == "Bearer re_test"
    assert message["to"] == ["anna@example.com"] and "Подтвердите подписку" in message["subject"]
    assert confirm_url in message["html"] and confirm_url in message["text"]
    assert "123 Main St, Miami, FL 33101" in message["html"]
    assert "headers" not in message  # письмо-подтверждение — не рассылка

    # Пока не подтвердил — дайджест не уходит.
    for n in range(3):
        make_article(f"Заметка {n}")
    assert "некому" in str(mailer.send_digest())

    page = client.get(f"/subscribe/confirm/{sub.token}/").content.decode()
    sub.refresh_from_db()
    assert sub.status == "active" and sub.confirmed_at and "вы подписаны" in page
    welcome = outbox[-1][1]
    assert "Вы подписаны" in welcome["subject"] and "«Майами»" in welcome["html"]
    assert welcome["headers"]["List-Unsubscribe"] == f"<https://florida-ru.test/subscribe/unsubscribe/{sub.token}/>"

    # Повторный переход по ссылке ничего не шлёт.
    n = len(outbox)
    assert client.get(f"/subscribe/confirm/{sub.token}/").status_code == 200
    assert len(outbox) == n


@pytest.mark.parametrize("change, error", [
    (lambda: {"stamp": make_stamp()}, "Слишком быстро"),
    (lambda: {"stamp": "подделка"}, "Обновите страницу"),
    (lambda: {"stamp": make_stamp(time.time() - 2 * 24 * 3600)}, "Форма устарела"),
    (lambda: {"region": ""}, "Выберите город"),
    (lambda: {"email": "не адрес"}, "адрес электронной почты"),
])
def test_form_validation(client, outbox, change, error):
    resp = client.post("/subscribe/", form_data(**change()))
    assert resp.status_code == 400 and error in resp.content.decode()
    assert not Subscriber.objects.exists() and not outbox


def test_honeypot_saves_nothing(client, outbox):
    resp = client.post("/subscribe/", form_data(website="https://spam.example"))
    assert resp.status_code == 302 and not Subscriber.objects.exists() and not outbox


def test_repeat_requests_do_not_spam_or_reveal_subscribers(client, outbox):
    client.post("/subscribe/", form_data())
    assert len(outbox) == 1
    # Тот же адрес ещё раз: ответ тот же, второго письма в течение часа нет.
    assert client.post("/subscribe/", form_data(region=region("tampa").pk)).status_code == 302
    assert len(outbox) == 1 and Subscriber.objects.get().region.slug == "tampa"

    # Уже подписанный адрес: ответ тот же, город чужой рукой не меняется, приходит напоминание.
    active = make_subscriber("old@example.com", "orlando")
    assert client.post("/subscribe/", form_data(email="old@example.com")).status_code == 302
    active.refresh_from_db()
    assert active.status == "active" and active.region.slug == "orlando"
    assert "уже подписаны" in outbox[-1][1]["subject"] and len(outbox) == 2
    client.post("/subscribe/", form_data(email="old@example.com"))
    assert len(outbox) == 2


def test_ip_limit(client, outbox):
    for n in range(5):
        assert client.post("/subscribe/", form_data(email=f"a{n}@example.com")).status_code == 302
    resp = client.post("/subscribe/", form_data(email="a6@example.com"))
    assert resp.status_code == 400 and "много заявок" in resp.content.decode()
    assert Subscriber.objects.count() == 5


def test_failed_confirmation_is_reported(client, outbox):
    with mock.patch("newsletter.resend.requests.post",
                    return_value=FakeResponse(status=422, json_data={"message": "Invalid `to` field"})):
        resp = client.post("/subscribe/", form_data())
    assert resp.status_code == 400 and "Не получилось отправить письмо" in resp.content.decode()
    assert Subscriber.objects.get().confirm_sent_at is None


# --- Настройки и отписка -------------------------------------------------------------

def test_unsubscribe_one_click_without_csrf(outbox):
    sub = make_subscriber("anna@example.com")
    client = Client(enforce_csrf_checks=True)
    url = f"/subscribe/unsubscribe/{sub.token}/"
    page = client.get(url).content.decode()
    sub.refresh_from_db()
    assert sub.status == "active" and "Да, отписаться" in page  # GET только спрашивает
    assert "hit.js" not in page and 'content="no-referrer"' in page  # ключ из адреса никуда не утекает

    resp = client.post(url, {"List-Unsubscribe": "One-Click"})
    sub.refresh_from_db()
    assert resp.status_code == 200 and sub.status == "unsubscribed" and sub.unsubscribed_at
    for n in range(3):
        make_article(f"Заметка {n}")
    assert "некому" in str(mailer.send_digest())

    # Старая ссылка подтверждения отписавшегося не возвращает.
    assert "больше не" in client.get(f"/subscribe/confirm/{sub.token}/").content.decode()
    sub.refresh_from_db()
    assert sub.status == "unsubscribed"


def test_resubscribe_after_unsubscribe(client, outbox):
    sub = make_subscriber("anna@example.com", status=Subscriber.Status.UNSUBSCRIBED)
    client.post("/subscribe/", form_data())
    sub.refresh_from_db()
    assert sub.status == "pending" and len(outbox) == 1
    client.get(f"/subscribe/confirm/{sub.token}/")
    sub.refresh_from_db()
    assert sub.status == "active" and sub.unsubscribed_at is None


def test_manage_changes_city_and_alerts(client, outbox):
    sub = make_subscriber("anna@example.com")
    url = f"/subscribe/manage/{sub.token}/"
    assert "anna@example.com" in client.get(url).content.decode()
    resp = client.post(url, {"region": region("florida").pk})  # галочка «срочные» снята
    sub.refresh_from_db()
    assert "Сохранено" in resp.content.decode()
    assert sub.region.slug == "florida" and sub.local_region is None and not sub.urgent_alerts
    assert client.get("/subscribe/manage/00000000-0000-0000-0000-000000000000/").status_code == 404


# --- Что в дайджесте -------------------------------------------------------------------

def test_digest_blocks_for_city_and_state():
    top = make_article("Новый закон о страховке", score=9)
    local_big = make_article("В Майами закрывают мост", "miami", score=7, topic="roads")
    local_small = make_article("Фестиваль в Санни-Айлс", "miami", score=4, topic="events")
    tampa = make_article("В Тампе чинят дорогу", "tampa", score=8, topic="roads")
    make_article("Сделка недели", topic="business", score=10)  # у бизнеса свой раздел — в дайджест не идёт
    make_article("Позавчерашняя новость", hours_ago=30, score=10)
    make_article("Черновик", status=Article.Status.REVIEW, score=10)

    content = digest.collect()
    miami = digest.build(region("miami"), content)
    assert miami.lead == top and miami.subject == "Новый закон о страховке"
    assert miami.local == [local_big, local_small] and miami.rest == [tampa]
    assert miami.preheader == "Ещё в выпуске: В Майами закрывают мост; Фестиваль в Санни-Айлс"

    state = digest.build(None, content)
    assert state.lead == top and state.local == [] and state.rest == [tampa, local_big, local_small]

    # Главная тема — важное для читателя, а не чужая городская новость с высокой оценкой.
    top.delete()
    assert digest.build(region("miami"), digest.collect()).lead == local_big
    assert digest.build(region("tampa"), digest.collect()).lead == tampa


def test_digest_urgent_and_severe_alerts():
    storm = make_article("Шторм идёт к Тампе", "tampa", is_urgent=True, score=10, topic="weather",
                         expires_at=timezone.now() + timedelta(hours=5))
    make_article("Вчерашняя тревога", is_urgent=True, hours_ago=20, expires_at=timezone.now() - timedelta(hours=3))
    usual = make_article("Обычная новость", score=5)
    WeatherAlert.objects.create(external_id="a1", event="Hurricane Warning", event_ru="Ураганное предупреждение",
                                area="Pinellas", severity="Extreme", expires=timezone.now() + timedelta(hours=9))
    WeatherAlert.objects.create(external_id="a2", event="Rip Current Statement", severity="Minor")
    content = digest.collect()
    assert content.worth_sending and [a.event for a in content.alerts] == ["Hurricane Warning"]

    tampa = digest.build(region("tampa"), content)
    assert tampa.lead == storm and tampa.subject == "🚨 Шторм идёт к Тампе" and tampa.urgent == []
    # В другом городе шторм — в полосе «Срочно», а не главной темой и не повтором в ленте.
    miami = digest.build(region("miami"), content)
    assert miami.lead != storm and miami.urgent == [storm] and storm not in miami.rest
    html, text = mailer.render_digest(miami)
    assert "Шторм идёт к Тампе" in html and "Ураганное предупреждение" in html and "Rip Current" not in html
    assert usual.title in text


def test_weekday_blocks_and_window():
    eastern = ZoneInfo("America/New_York")
    thursday = datetime(2026, 12, 17, 7, 0, tzinfo=eastern)
    Event.objects.create(
        title="Концерт в Орландо", description="Музыка", starts_on=thursday.date() + timedelta(days=2),
        venue="Парк", address="1 Main St", city="Орландо", region=region("orlando"), organizer="Клуб",
        contact_name="Иван", contact_email="i@example.com", status=Event.Status.APPROVED, slug="koncert",
    )
    Event.objects.create(
        title="Через месяц", description="Потом", starts_on=thursday.date() + timedelta(days=30),
        venue="Парк", address="1 Main St", city="Майами", organizer="Клуб", contact_name="Иван",
        contact_email="i@example.com", status=Event.Status.APPROVED, slug="potom",
    )
    assert [e.title for e in digest.collect(thursday).events] == ["Концерт в Орландо"]
    assert digest.collect(thursday - timedelta(days=1)).events == []  # в среду афиши нет

    # Окно — с прошлого выпуска: заметка, вышедшая после него 30 часов назад, не теряется.
    Mailing.objects.create(kind=Mailing.Kind.DIGEST, sent=5, created_at=thursday - timedelta(hours=31))
    article = make_article("Между выпусками", published_at=thursday - timedelta(hours=30))
    assert digest.collect(thursday).articles == [article]


# --- Отправка дайджеста ----------------------------------------------------------------

def test_send_digest_personal_links_and_no_repeats(outbox):
    lead = make_article("Главная новость дня", score=9, for_you="- Проверьте полис\n- Сфотографируйте дом")
    ArticleSource.objects.create(article=lead, name="FDEM", url="https://www.floridadisaster.org/x")
    make_article("В Майами закрывают мост", "miami")
    make_article("В Тампе чинят дорогу", "tampa")
    anna = make_subscriber("anna@example.com", "miami")
    boris = make_subscriber("boris@example.com", "florida")
    make_subscriber("pending@example.com", status=Subscriber.Status.PENDING)

    outcome = mailer.send_digest()
    assert (outcome.sent, outcome.failed, outcome.dry_run) == (2, 0, False)
    (path, batch, headers), = outbox
    assert path == "/emails/batch" and headers["Idempotency-Key"].startswith("digest/")
    to_anna, to_boris = batch
    assert to_anna["to"] == ["anna@example.com"] and to_anna["subject"] == "Главная новость дня"
    assert to_anna["from"] == "Florida RU <news@florida-ru.com>" and to_anna["reply_to"] == "info@florida-ru.com"
    unsubscribe = f"https://florida-ru.test/subscribe/unsubscribe/{anna.token}/"
    assert to_anna["headers"] == {"List-Unsubscribe": f"<{unsubscribe}>",
                                  "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}
    for body in (to_anna["html"], to_anna["text"]):
        assert unsubscribe in body and f"/subscribe/manage/{anna.token}/" in body and ".invalid" not in body
        assert "Проверьте полис" in body and "https://www.floridadisaster.org/x" in body
        assert "123 Main St, Miami, FL 33101" in body and "utm_source=email" in body
    assert "Ваш город: Майами" in to_anna["html"] and "Ваш город" not in to_boris["html"]
    assert str(boris.token) in to_boris["html"] and str(anna.token) not in to_boris["html"]
    assert f"https://florida-ru.test/static/{lead.cover}.jpg" in to_anna["html"]

    log = Mailing.objects.get()
    assert (log.kind, log.sent, log.article, log.dry_run) == ("digest", 2, lead, False)
    # Второй запуск в тот же день никому ничего не шлёт.
    assert "некому" in str(mailer.send_digest()) and len(outbox) == 1


def test_digest_skipped_when_quiet(outbox):
    make_subscriber("anna@example.com")
    make_article("Одна"), make_article("Вторая")
    outcome = mailer.send_digest()
    assert "выпуск пропущен" in outcome.note and not outbox
    assert Subscriber.objects.get().last_digest_on is None
    assert mailer.send_digest(force=True).sent == 1


def test_dry_run_when_disabled():
    for n in range(3):
        make_article(f"Заметка {n}")
    make_subscriber("anna@example.com")
    with mock.patch("newsletter.resend.requests.post") as post:
        outcome = mailer.send_digest()
        post.assert_not_called()
    assert outcome.dry_run and outcome.sent == 0
    assert Subscriber.objects.get().last_digest_on is None and Mailing.objects.get().dry_run


def test_rejected_batch_falls_back_to_single_emails(outbox):
    for n in range(3):
        make_article(f"Заметка {n}")
    good, bad = make_subscriber("good@example.com"), make_subscriber("bad@example.com")

    def post(url, json=None, headers=None, timeout=None):
        outbox.append((url.removeprefix(resend.API_URL), json, headers))
        if url.endswith("/batch") or json["to"] == ["bad@example.com"]:
            return FakeResponse(status=422, json_data={"message": "Invalid `to` field"})
        return FakeResponse(status=200, json_data={"id": "1"})

    with mock.patch("newsletter.resend.requests.post", side_effect=post):
        outcome = mailer.send_digest()
    assert (outcome.sent, outcome.failed) == (1, 1) and "Invalid `to` field" in outcome.note
    assert [path for path, _, _ in outbox] == ["/emails/batch", "/emails", "/emails"]
    good.refresh_from_db(), bad.refresh_from_db()
    assert good.last_digest_on and bad.last_digest_on is None  # не получивший получит при повторном запуске


def test_server_errors_are_retried_and_bad_key_stops_early(outbox):
    messages = [{"to": [f"a{n}@example.com"], "subject": "s"} for n in range(3)]
    replies = iter([FakeResponse(status=503), FakeResponse(status=200, json_data={})])
    with mock.patch("newsletter.resend.requests.post", side_effect=lambda *a, **kw: next(replies)) as post:
        assert resend.send_many(messages, "k") == ["", "", ""] and post.call_count == 2
    with mock.patch("newsletter.resend.requests.post",
                    return_value=FakeResponse(status=401, json_data={"message": "API key is invalid"})) as post:
        errors = resend.send_many(messages)
        assert post.call_count == 1 and all("API key is invalid" in e for e in errors)


def test_command_runs_only_at_the_hour(outbox):
    for n in range(3):
        make_article(f"Заметка {n}")
    make_subscriber("anna@example.com")
    out = StringIO()
    call_command("send_digest", at_hour=(timezone.localtime().hour + 1) % 24, stdout=out)
    assert "пропускаю" in out.getvalue() and not outbox
    call_command("send_digest", at_hour=timezone.localtime().hour, stdout=out)
    assert len(outbox) == 1 and "отправлено 1 из 1" in out.getvalue()
    call_command("send_digest", to="owner@example.com", region="tampa", stdout=out)
    test = outbox[-1][1]
    assert test["to"] == ["owner@example.com"] and test["subject"].startswith("[Проверка]")
    assert not Subscriber.objects.filter(email="owner@example.com").exists()


# --- Срочные письма ------------------------------------------------------------------

def test_urgent_article_mails_its_city_once_a_day(outbox):
    from pipeline.services import publish_article

    tampa = make_subscriber("tampa@example.com", "tampa")
    state = make_subscriber("state@example.com", "florida")
    make_subscriber("miami@example.com", "miami")
    make_subscriber("quiet@example.com", "tampa", urgent_alerts=False)
    make_subscriber("gone@example.com", "tampa", status=Subscriber.Status.UNSUBSCRIBED)

    storm = make_article("Эвакуация зоны A", "tampa", is_urgent=True, status=Article.Status.REVIEW,
                         published_at=None, for_you="Уезжайте заранее")
    publish_article(storm)
    (path, batch, _), = outbox
    assert path == "/emails/batch" and sorted(m["to"][0] for m in batch) == ["state@example.com", "tampa@example.com"]
    assert batch[0]["subject"] == "🚨 Эвакуация зоны A" and "Что делать" in batch[0]["html"]
    assert "Уезжайте заранее" in batch[0]["text"] and "utm_medium=alert" in batch[0]["html"]
    tampa.refresh_from_db()
    assert tampa.last_alert_at and Mailing.objects.get().kind == "alert"

    # Та же заметка повторно — ничего; новая срочная в тот же день этим подписчикам не уходит.
    assert str(mailer.send_alert(storm)) == "уже отправлено"
    again = make_article("Шторм усилился", "florida", is_urgent=True, hours_ago=0)
    outcome = mailer.send_alert(again)
    assert sorted(m["to"][0] for m in sent_messages(outbox[1:])) == ["miami@example.com"] and outcome.sent == 1
    state.refresh_from_db()
    assert state.last_alert_at < timezone.now()


def test_no_alert_for_regular_old_or_expired(outbox):
    make_subscriber("anna@example.com", "florida")
    assert not mailer.send_alert(make_article("Обычная новость")).recipients
    assert not mailer.send_alert(make_article("Старая тревога", is_urgent=True, hours_ago=8)).recipients
    expired = make_article("Отбой", is_urgent=True, hours_ago=1, expires_at=timezone.now() - timedelta(minutes=5))
    assert not mailer.send_alert(expired).recipients
    assert not outbox and not Mailing.objects.exists()


# --- Вебхук Resend -------------------------------------------------------------------

def signed(body: bytes, secret: str = SECRET, stamp: int | None = None) -> dict:
    stamp = str(stamp or int(time.time()))
    key = base64.b64decode(secret.removeprefix("whsec_"))
    signature = base64.b64encode(hmac.new(key, f"msg_1.{stamp}.".encode() + body, hashlib.sha256).digest()).decode()
    return {"HTTP_SVIX_ID": "msg_1", "HTTP_SVIX_TIMESTAMP": stamp, "HTTP_SVIX_SIGNATURE": f"v1,{signature}"}


def webhook(client, event: dict, **headers):
    body = json.dumps(event).encode()
    return client.post("/subscribe/webhook/resend/", body, content_type="application/json",
                       **(headers or signed(body)))


@override_settings(RESEND_WEBHOOK_SECRET=SECRET)
def test_webhook_stops_bounced_and_complained(client):
    bounced, angry = make_subscriber("Bounce@Example.com"), make_subscriber("angry@example.com")
    slow, ok = make_subscriber("slow@example.com"), make_subscriber("ok@example.com")
    assert webhook(client, {"type": "email.bounced", "data": {
        "to": ["bounce@example.com"], "bounce": {"type": "Permanent", "message": "Mailbox does not exist"},
    }}).status_code == 204
    webhook(client, {"type": "email.complained", "data": {"to": ["angry@example.com"]}})
    webhook(client, {"type": "email.bounced", "data": {"to": ["slow@example.com"], "bounce": {"type": "Transient"}}})
    webhook(client, {"type": "email.delivered", "data": {"to": ["ok@example.com"]}})
    for sub in (bounced, angry, slow, ok):
        sub.refresh_from_db()
    assert (bounced.status, bounced.note) == ("bounced", "Mailbox does not exist")
    assert angry.status == "complained" and slow.status == "active" and ok.status == "active"


def test_webhook_rejects_bad_signature(client):
    sub = make_subscriber("anna@example.com")
    event = {"type": "email.complained", "data": {"to": ["anna@example.com"]}}
    body = json.dumps(event).encode()
    assert webhook(client, event).status_code == 403  # секрет не задан — вебхук закрыт
    with override_settings(RESEND_WEBHOOK_SECRET=SECRET):
        other = "whsec_" + base64.b64encode(b"other").decode()
        assert webhook(client, event, **signed(body, other)).status_code == 403
        assert webhook(client, event, **signed(body, stamp=int(time.time()) - 3600)).status_code == 403
        assert client.post("/subscribe/webhook/resend/", body, content_type="application/json").status_code == 403
        assert client.get("/subscribe/webhook/resend/").status_code == 405
    sub.refresh_from_db()
    assert sub.status == "active"


# --- Редактору -----------------------------------------------------------------------

def test_preview_is_for_staff_only(client, admin_client):
    make_article("Главная новость дня", is_urgent=True)
    assert client.get("/subscribe/preview/").status_code == 302
    assert "Главная новость дня" in admin_client.get("/subscribe/preview/?region=miami").content.decode()
    assert "Что делать" not in admin_client.get("/subscribe/preview/?kind=alert").content.decode()
    assert "Подтвердить подписку" in admin_client.get("/subscribe/preview/?kind=confirm").content.decode()
    assert admin_client.get("/subscribe/preview/?kind=welcome&format=txt")["Content-Type"].startswith("text/plain")
    page = admin_client.get("/admin/newsletter/mailing/").content.decode()
    assert "Письма сейчас не отправляются" in page and "рассылка выключена" in page


def test_privacy_policy_mentions_newsletter():
    body = Page.objects.get(slug="privacy").body
    assert "Если вы подписываетесь на рассылку" in body and "Resend" in body
    assert body.index("оставляете комментарий") < body.index("подписываетесь на рассылку") < body.index("По вопросам")
