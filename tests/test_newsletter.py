"""Рассылка: утренний и недельный выпуск, город подписчика, срочные письма, настройки подписки."""

import time
from datetime import datetime, timedelta
from io import StringIO
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from django.core import mail
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

from core.models import Page, SiteSettings
from events.models import Event
from news.models import Article, ArticleSource, Region, Topic
from newsletter import digest, guard, mailer
from newsletter.models import Mailing, Subscriber
from sources.models import WeatherAlert

pytestmark = pytest.mark.django_db

DAILY, WEEKLY = Mailing.Kind.DAILY, Mailing.Kind.WEEKLY
LONG = "Слово " * 400  # полноценная заметка (больше MIN_INDEX_WORDS)


def region(slug):
    return Region.objects.get(slug=slug)


def make_article(title, region_slug="florida", *, score=6, hours_ago=2, topic="laws", **kw):
    defaults = dict(
        title=title, teaser=f"Анонс: {title}", body=LONG, region=region(region_slug),
        topic=Topic.objects.get(slug=topic), status=Article.Status.PUBLISHED, score=score,
        published_at=timezone.now() - timedelta(hours=hours_ago),
    )
    defaults.update(kw)
    return Article.objects.create(**defaults)


def make_subscriber(email, region_slug="miami", **kw):
    defaults = dict(email=email, region=region(region_slug) if region_slug else None, confirmed_at=timezone.now())
    defaults.update(kw)
    return Subscriber.objects.create(**defaults)


def join(client, email, **data):
    """Подписка так, как её отправляет браузер: с одноразовым ключом от newsletter.js (newsletter/guard.py)."""
    return client.post("/rassylka/", {"email": email, "key": guard.make_key(time.time() - 5), **data},
                       HTTP_USER_AGENT="Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0 Safari/537.36")


def three_articles():
    return [make_article(f"Заметка {n}", score=5 - n) for n in range(3)]


def html_of(message) -> str:
    return message.alternatives[0][0]


def collect_at(kind, now):
    """Выпуск, собранный в момент now, — часы сайта стоят на том же моменте, как при настоящей отправке.
    Афиша (Event.objects.upcoming) и заметки (Article.objects.published) отсчитываются от timezone.now(),
    а не от переданного now: без подмены часов тест с зашитой датой зависел бы от календаря."""
    with mock.patch("django.utils.timezone.now", return_value=now):
        return digest.collect(kind, now)


# --- Подписка с городом ----------------------------------------------------------

def test_form_asks_city_and_subscription_keeps_it(client):
    page = client.get("/rassylka/").content.decode()
    assert 'name="region"' in page and "Город: вся Флорида" in page and "Тампа" in page
    assert "Весь штат" not in page.split('name="region"')[1].split("</select>")[0]  # «весь штат» — это пустой выбор

    join(client, "Anna@Example.com", region=region("tampa").pk)
    sub = Subscriber.objects.get(email="anna@example.com")
    assert (sub.region.slug, sub.frequency, sub.urgent_alerts) == ("tampa", "daily", True) and not sub.is_active
    assert "утреннее письмо" in mail.outbox[0].body and "раз в неделю" not in mail.outbox[0].body

    join(client, "nocity@example.com")  # город необязателен
    assert Subscriber.objects.get(email="nocity@example.com").region is None
    resp = join(client, "bad@example.com", region="999")
    assert "Почти готово" not in resp.content.decode() and not Subscriber.objects.filter(email="bad@example.com").exists()


def test_city_is_preselected_on_city_page(client):
    make_article("Новость Орландо", "orlando")
    html = client.get("/region/orlando/").content.decode()
    if "newsletter-form" in html:  # форма есть не на каждой странице города
        assert f'<option value="{region("orlando").pk}" selected>' in html


def test_confirm_sends_welcome_once(client):
    join(client, "anna@example.com", region=region("miami").pk)
    sub = Subscriber.objects.get()
    page = client.get(sub.confirm_path()).content.decode()
    sub.refresh_from_db()
    assert sub.is_active and "завтра в 7 утра" in page and sub.manage_path() in page
    welcome = mail.outbox[-1]
    assert "что и когда будет приходить" in welcome.subject and "Ваш город: Майами." in welcome.body
    assert f"/rassylka/nastroyki/{sub.token}/" in welcome.body and ".invalid" not in welcome.body
    assert welcome.extra_headers["List-Unsubscribe"].endswith(f"/rassylka/otpisatsya/{sub.token}/>")
    n = len(mail.outbox)
    client.get(sub.confirm_path())
    assert len(mail.outbox) == n


def test_active_subscribers_city_cannot_be_changed_through_the_form(client):
    sub = make_subscriber("anna@example.com", "orlando")
    join(client, "anna@example.com", region=region("tampa").pk)
    sub.refresh_from_db()
    assert sub.region.slug == "orlando" and not mail.outbox


def test_resubscribe_after_unsubscribe_becomes_daily(client):
    sub = make_subscriber("old@example.com", None, frequency="weekly", urgent_alerts=False,
                          unsubscribed_at=timezone.now())
    join(client, "old@example.com", region=region("tampa").pk)
    sub.refresh_from_db()
    assert (sub.region.slug, sub.frequency, sub.urgent_alerts, sub.is_active) == ("tampa", "daily", True, False)


# --- Настройки --------------------------------------------------------------------

def test_manage_changes_city_frequency_and_alerts():
    sub = make_subscriber("anna@example.com")
    client = Client(enforce_csrf_checks=True)
    url = sub.manage_path()
    page = client.get(url).content.decode()
    assert "anna@example.com" in page and "hit.js" not in page  # адрес с личным ключом в статистику не попадает
    assert 'name="referrer" content="same-origin"' in page  # no-referrer дал бы «Origin: null» и отказ CSRF
    token = client.cookies["csrftoken"].value
    resp = client.post(url, {"region": "", "frequency": "weekly", "csrfmiddlewaretoken": token},
                       HTTP_ORIGIN="http://testserver")
    sub.refresh_from_db()
    assert "Сохранено" in resp.content.decode()
    assert (sub.region, sub.frequency, sub.urgent_alerts) == (None, "weekly", False)
    assert client.post(url, {"frequency": "daily"}).status_code == 403  # без токена — отказ
    assert client.get("/rassylka/nastroyki/00000000-0000-0000-0000-000000000000/").status_code == 404

    sub.unsubscribed_at = timezone.now()
    sub.save()
    client.post(url, {"region": "", "frequency": "daily", "csrfmiddlewaretoken": token},
                HTTP_ORIGIN="http://testserver")
    sub.refresh_from_db()
    assert sub.frequency == "weekly"  # отписавшемуся настройки не меняем
    assert "ничего не отправляем" in client.get(url).content.decode()


# --- Что в выпуске ----------------------------------------------------------------

def test_issue_blocks_for_city_and_state():
    top = make_article("Новый закон о страховке", score=9)
    local_big = make_article("В Майами закрывают мост", "miami", score=7, topic="roads")
    local_small = make_article("Фестиваль в Санни-Айлс", "miami", score=4, topic="events")
    tampa = make_article("В Тампе чинят дорогу", "tampa", score=8, topic="roads")
    make_article("Короткая, но громкая", score=10, body="Пара слов.")  # короткая заметка главной темой не станет
    make_article("Сделка недели", topic="business", score=10)  # у бизнеса свой раздел — в выпуск не идёт
    make_article("Позавчерашняя новость", hours_ago=30, score=10)
    make_article("Черновик", status=Article.Status.REVIEW, score=10)

    content = digest.collect()
    miami = digest.build(region("miami"), content)
    assert miami.lead == top and miami.local == [local_big, local_small]
    assert [a.title for a in miami.rest] == ["В Тампе чинят дорогу", "Короткая, но громкая"]
    state = digest.build(None, content)
    assert state.lead == top and state.local == [] and state.rest[:3] == [tampa, local_big, local_small]

    # Главная тема — важное для читателя, а не чужая городская новость с высокой оценкой.
    top.delete()
    assert digest.build(region("miami"), digest.collect()).lead == local_big
    assert digest.build(region("tampa"), digest.collect()).lead == tampa


def test_lead_is_an_excerpt_with_link_to_the_rest():
    short = make_article("Короткая", body="Первый абзац.\n\nВторой абзац.")
    assert digest.lead_excerpt(short) == (["Первый абзац.", "Второй абзац."], False)
    body = "\n\n".join(["## Подзаголовок", "[[photo:7|Подпись]]", *["слово " * 60] * 4])
    long = make_article("Длинная", body=body)
    paragraphs, more = digest.lead_excerpt(long)
    assert len(paragraphs) == 2 and more and not any(p.startswith(("##", "[[")) for p in paragraphs)


def test_urgent_and_severe_alerts_in_issue():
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
    subject, _text, _html = mailer.render_issue(tampa, "ru")
    assert tampa.lead == storm and subject == "🚨 Шторм идёт к Тампе" and tampa.urgent == []
    # В другом городе шторм — в полосе «Срочно», а не главной темой и не повтором в ленте.
    miami = digest.build(region("miami"), content)
    assert miami.lead != storm and miami.urgent == [storm] and storm not in miami.rest
    subject, text, html = mailer.render_issue(miami, "ru")
    assert "Шторм идёт к Тампе" in html and "Ураганное предупреждение" in html and "Rip Current" not in html
    assert usual.title in text and not subject.startswith("🚨")


def test_weekday_blocks_weekly_edition_and_window():
    eastern = ZoneInfo("America/New_York")
    thursday = datetime(2026, 12, 17, 7, 0, tzinfo=eastern)
    common = dict(description="Музыка", venue="Парк", address="1 Main St", organizer="Клуб", contact_name="Иван",
                  contact_email="i@example.com", status=Event.Status.APPROVED)
    Event.objects.create(title="Концерт в Орландо", starts_on=thursday.date() + timedelta(days=2), city="Орландо",
                         region=region("orlando"), slug="koncert", **common)
    Event.objects.create(title="Через две недели", starts_on=thursday.date() + timedelta(days=14), city="Майами",
                         slug="potom", **common)
    Event.objects.create(title="Тільки українською", starts_on=thursday.date() + timedelta(days=1), city="Тампа",
                         slug="uk-only", language="uk", **common)
    wednesday = thursday - timedelta(days=1)
    assert collect_at(DAILY, wednesday).events == []  # в среду афиши нет
    content = collect_at(DAILY, thursday)
    ru = [e.title for e in digest.build(region("orlando"), content, "ru").events]
    uk = [e.title for e in digest.build(None, content, "uk").events]
    assert ru[0] == "Концерт в Орландо" and len(ru) <= 3  # сначала события в городе подписчика
    assert "Тільки українською" not in ru and "Тільки українською" in uk  # событие только для одной версии
    assert "Через две недели" not in [e.title for e in content.events]  # утренний выпуск — на неделю вперёд
    # Недельный выпуск: афиша на три недели и заметки за семь дней — в любой день.
    old = make_article("Новость пятидневной давности", published_at=wednesday - timedelta(days=5))
    weekly = collect_at(WEEKLY, wednesday)
    assert weekly.articles == [old] and weekly.worth_sending
    assert "Через две недели" in [e.title for e in weekly.events]
    assert not collect_at(DAILY, wednesday).articles

    # Окно утреннего выпуска — с прошлого выпуска: заметка, вышедшая после него 30 часов назад, не теряется.
    Mailing.objects.create(kind=DAILY, sent=5, created_at=thursday - timedelta(hours=31))
    article = make_article("Между выпусками", published_at=thursday - timedelta(hours=30))
    assert collect_at(DAILY, thursday).articles == [article]


# --- Отправка ---------------------------------------------------------------------

def test_send_issue_by_city_language_and_once_a_day():
    conf = SiteSettings.load()
    conf.newsletter_postal_address = "123 Main St, Miami, FL 33101"
    conf.save()
    lead = make_article("Главная новость дня", score=9, for_you="- Проверьте полис", title_uk="Головна новина дня",
                        body="Первый абзац о «полисе» & страховке.\n\n" + LONG)
    ArticleSource.objects.create(article=lead, name="FDEM", url="https://www.floridadisaster.org/x")
    make_article("В Майами закрывают мост", "miami")
    make_article("В Тампе чинят дорогу", "tampa")
    anna = make_subscriber("anna@example.com", "miami")
    boris = make_subscriber("boris@example.com", None, lang="uk")
    make_subscriber("weekly@example.com", frequency="weekly")
    make_subscriber("pending@example.com", confirmed_at=None)
    make_subscriber("gone@example.com", unsubscribed_at=timezone.now())

    result = mailer.send_issue()
    assert (result.sent, result.failed) == (2, 0)
    to_anna, to_boris = mail.outbox
    assert to_anna.to == ["anna@example.com"] and to_anna.subject == "Главная новость дня"
    unsubscribe = f"/rassylka/otpisatsya/{anna.token}/"
    assert to_anna.extra_headers["List-Unsubscribe"].endswith(unsubscribe + ">")
    assert to_anna.extra_headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    for body in (to_anna.body, html_of(to_anna)):
        assert unsubscribe in body and f"/rassylka/nastroyki/{anna.token}/" in body and ".invalid" not in body
        assert "Проверьте полис" in body and "123 Main St, Miami, FL 33101" in body and "utm_source=email" in body
    assert "«полисе» & страховке" in to_anna.body and "&quot;" not in to_anna.body  # текст письма не экранируется
    assert "«полисе» &amp; страховке" in html_of(to_anna) and "Читать дальше на сайте" in html_of(to_anna)
    assert "https://www.floridadisaster.org/x" in html_of(to_anna)
    assert "Ваш город: Майами" in html_of(to_anna) and "Реклама" not in html_of(to_anna)
    # Украинский подписчик без города: свой язык, ссылки на /uk/, блока города нет.
    assert to_boris.subject == "Головна новина дня" and "Головна тема дня" in to_boris.body
    assert "/uk/news/" in to_boris.body and "Ваше місто" not in to_boris.body and str(anna.token) not in to_boris.body

    log = Mailing.objects.get()
    assert (log.kind, log.sent, log.article) == ("daily", 2, lead)
    anna.refresh_from_db()
    assert anna.sent_count == 1 and anna.last_sent_at
    assert mailer.send_issue().sent == 0 and len(mail.outbox) == 2  # второй запуск в тот же день никому не шлёт
    # Завтра выпуск уйдёт снова.
    tomorrow = timezone.now() + timedelta(days=1)
    assert list(Subscriber.objects.due(DAILY, tomorrow)) != [] and Subscriber.objects.due(DAILY).count() == 0


def test_quiet_day_is_skipped_and_weekly_subscribers_get_monday_issue():
    make_article("Одна"), make_article("Вторая")
    daily = make_subscriber("daily@example.com")
    weekly = make_subscriber("weekly@example.com", frequency="weekly")
    result = mailer.send_issue()
    assert result.sent == 0 and "пропущен" in result.notes[0] and not mail.outbox
    assert Mailing.objects.get().note == result.notes[0]
    daily.refresh_from_db()
    assert daily.last_sent_at is None

    assert mailer.send_issue(WEEKLY).sent == 1  # недельному выпуску хватает и двух заметок
    (letter,) = mail.outbox
    assert letter.to == ["weekly@example.com"] and letter.subject.startswith("Главное о Флориде за неделю")
    assert "Главная тема недели" in letter.body
    assert mailer.send_issue(WEEKLY).sent == 0  # и не чаще раза в шесть дней
    weekly.refresh_from_db()
    assert weekly.sent_count == 1


def test_one_bad_address_does_not_stop_the_rest(monkeypatch):
    three_articles()
    good, bad = make_subscriber("good@example.com"), make_subscriber("bad@example.com")
    real_send = mail.EmailMultiAlternatives.send

    def send(message, *args, **kwargs):
        if message.to == ["bad@example.com"]:
            raise OSError("550 mailbox unavailable")
        return real_send(message, *args, **kwargs)

    monkeypatch.setattr(mail.EmailMultiAlternatives, "send", send)
    result = mailer.send_issue()
    assert (result.sent, result.failed) == (1, 1) and "550" in result.notes[0]
    good.refresh_from_db(), bad.refresh_from_db()
    assert good.last_sent_at and bad.last_sent_at is None  # не получивший получит при повторном запуске
    assert Mailing.objects.get().failed == 1


def test_command_hour_gate_monday_and_test_letter(monkeypatch):
    three_articles()
    make_subscriber("daily@example.com")
    make_subscriber("weekly@example.com", frequency="weekly")
    out = StringIO()
    hour = timezone.localtime().hour
    call_command("send_digest", at_hour=(hour + 1) % 24, stdout=out)
    assert "пропускаю" in out.getvalue() and not mail.outbox

    call_command("send_digest", "--dry-run", stdout=out)
    assert "отправили бы: daily@example.com" in out.getvalue() and not mail.outbox

    call_command("send_digest", to="owner@example.com", region="tampa", stdout=out)
    (test,) = mail.outbox
    assert test.to == ["owner@example.com"] and test.subject.startswith("[Проверка]")
    assert not Subscriber.objects.filter(email="owner@example.com").exists() and not Mailing.objects.exists()

    # В понедельник тем же запуском уходит и недельный выпуск.
    monday = datetime(2026, 12, 14, 7, 0, tzinfo=ZoneInfo("America/New_York"))
    monkeypatch.setattr("newsletter.management.commands.send_digest.florida_now", lambda: monday)
    call_command("send_digest", at_hour=7, stdout=out)
    assert sorted(m.to[0] for m in mail.outbox[1:]) == ["daily@example.com", "weekly@example.com"]
    assert set(Mailing.objects.values_list("kind", flat=True)) == {"daily", "weekly"}


# --- Срочные письма ---------------------------------------------------------------

def test_urgent_article_mails_its_city_once_a_day():
    from pipeline.services import publish_article

    tampa = make_subscriber("tampa@example.com", "tampa")
    make_subscriber("state@example.com", None, lang="uk")
    make_subscriber("miami@example.com", "miami")
    make_subscriber("quiet@example.com", "tampa", urgent_alerts=False)
    make_subscriber("gone@example.com", "tampa", unsubscribed_at=timezone.now())

    storm = make_article("Эвакуация зоны A", "tampa", is_urgent=True, status=Article.Status.REVIEW,
                         published_at=None, for_you="Уезжайте заранее", title_uk="Евакуація зони A")
    publish_article(storm)
    assert sorted(m.to[0] for m in mail.outbox) == ["state@example.com", "tampa@example.com"]
    to_tampa = next(m for m in mail.outbox if m.to == ["tampa@example.com"])
    to_state = next(m for m in mail.outbox if m.to == ["state@example.com"])
    assert to_tampa.subject == "🚨 Эвакуация зоны A" and "Уезжайте заранее" in to_tampa.body
    assert "utm_medium=alert" in html_of(to_tampa) and f"/rassylka/nastroyki/{tampa.token}/" in html_of(to_tampa)
    assert to_state.subject == "🚨 Евакуація зони A" and "Терміново" in to_state.body
    tampa.refresh_from_db()
    assert tampa.last_alert_at and Mailing.objects.get().kind == "alert"

    # Та же заметка повторно — ничего; новая срочная в тот же день этим подписчикам не уходит.
    assert mailer.send_alert(storm) == "уже отправлено"
    again = make_article("Шторм усилился", "florida", is_urgent=True, hours_ago=0)
    mailer.send_alert(again)
    assert [m.to[0] for m in mail.outbox[2:]] == ["miami@example.com"]


def test_no_alert_for_regular_old_or_expired():
    make_subscriber("anna@example.com", None)
    assert "не срочное" in mailer.send_alert(make_article("Обычная новость"))
    assert "старая" in mailer.send_alert(make_article("Старая тревога", is_urgent=True, hours_ago=8))
    expired = make_article("Отбой", is_urgent=True, hours_ago=1, expires_at=timezone.now() - timedelta(minutes=5))
    assert "не срочное" in mailer.send_alert(expired)
    assert not mail.outbox and not Mailing.objects.exists()


# --- Переход с недельного письма, редактору ----------------------------------------

def test_existing_subscribers_go_daily_and_are_told_once():
    """Миграция 0003: кто подписался на «письмо раз в неделю», получает ежедневное, как все. В первом таком
    письме — строка о перемене и ссылка на настройки, чтобы вернуть одно письмо в неделю."""
    from importlib import import_module

    from django.apps import apps

    old = make_subscriber("old@example.com", None)
    old_uk = make_subscriber("old.uk@example.com", None, lang="uk")
    import_module("newsletter.migrations.0003_newsletter_daily").notice_for_existing(apps, None)
    new = make_subscriber("new@example.com", None)
    old.refresh_from_db()
    assert (old.frequency, old.urgent_alerts, old.switch_notice) == ("daily", True, True) and not new.switch_notice

    three_articles()
    assert mailer.send_issue().sent == 3
    letters = {m.to[0]: m for m in mail.outbox}
    notice = "теперь приходит каждое утро, а не раз в неделю"
    for body in (letters["old@example.com"].body, html_of(letters["old@example.com"])):
        assert notice in body and "Вернуть письмо раз в неделю" in body and f"/rassylka/nastroyki/{old.token}/" in body
    assert "тепер надходить щоранку" in letters["old.uk@example.com"].body
    for body in (letters["new@example.com"].body, html_of(letters["new@example.com"])):
        assert notice not in body and "switch-notice" not in body  # новым подписчикам строка не нужна

    # Строка — один раз: в завтрашнем письме её уже нет.
    old.refresh_from_db()
    assert not old.switch_notice
    mail.outbox.clear()
    make_article("Завтрашняя новость", hours_ago=0)
    assert mailer.send_issue(now=timezone.now() + timedelta(days=1), force=True).sent == 3
    assert all(notice not in m.body and "switch-notice" not in html_of(m) for m in mail.outbox)


def test_preview_is_for_staff_only(client, admin_client):
    make_article("Главная новость дня", is_urgent=True, title_uk="Головна новина дня")
    url = "/rassylka/predprosmotr/"
    assert client.get(url).status_code == 302
    assert "Главная новость дня" in admin_client.get(url + "?region=miami").content.decode()
    assert "Головна новина дня" in admin_client.get(url + "?lang=uk").content.decode()
    assert "Главная тема недели" in admin_client.get(url + "?kind=weekly").content.decode()
    plain = admin_client.get(url).content.decode()
    assert "switch-notice" not in plain and "а не раз в неделю" not in plain
    assert "а не раз в неделю" in admin_client.get(url + "?notice=1").content.decode()
    assert "Обстановка меняется" in admin_client.get(url + "?kind=alert").content.decode()
    assert admin_client.get(url + "?kind=welcome")["Content-Type"].startswith("text/plain")
    assert "утренний выпуск" in admin_client.get("/admin/newsletter/mailing/").content.decode()


def test_site_texts_and_privacy_say_daily(client):
    html = client.get("/").content.decode()
    assert "Флорида за сутки — в 7 утра на почту" in html and "Письмо раз в неделю" not in html
    body = Page.objects.get(slug="privacy").body
    assert "Если вы подписываетесь на рассылку" in body and "Resend" in body
    assert body.index("подписываетесь на рассылку") < body.index("По вопросам, связанным с данными")
    uk = client.get("/uk/rassylka/").content.decode()
    assert "Флорида за добу — о 7 ранку на пошту" in uk and "Місто: уся Флорида" in uk
