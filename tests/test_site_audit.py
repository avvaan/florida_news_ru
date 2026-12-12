"""Правки по аудиту сайта 11.12.2026: поиск, афиша, главная, конвейер, «Только переехали», рассылка."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.core import mail
from django.utils import timezone

from directory.models import Category, Listing
from events.models import Event
from guides.models import Guide
from news.models import Article
from newsletter.models import Subscriber

pytestmark = pytest.mark.django_db

LONG = "Слово " * 400  # полноценная заметка (больше MIN_INDEX_WORDS)


# --- Поиск -----------------------------------------------------------------------------

def test_search_puts_title_matches_before_directory_descriptions(client):
    Guide.objects.create(title="Страховка дома и от наводнения", slug="test-strah", teaser="Citizens и NFIP",
                         body="Текст", status=Guide.Status.PUBLISHED, published_at=timezone.now())
    listing = Listing.objects.active().filter(category__kind=Category.Kind.BUSINESS).first()
    listing.description = "Хендимен; работает со страховками"
    listing.save()
    html = client.get("/poisk/", {"q": "страховка"}).content.decode()
    assert listing.get_absolute_url() in html
    assert html.index('id="s-guides"') < html.index('id="s-dir"')


def test_search_news_sorted_by_title_match(client):
    now = timezone.now()
    Article.objects.create(title="Свежая заметка о погоде", teaser="t", body="про страховку в тексте",
                           status="published", published_at=now)
    Article.objects.create(title="Страховка жилья дешевеет", teaser="t", body="b", status="published",
                           published_at=now - timedelta(days=3))
    html = client.get("/poisk/", {"q": "страховка"}).content.decode()
    assert html.index("Страховка жилья дешевеет") < html.index("Свежая заметка о погоде")


# --- Афиша -----------------------------------------------------------------------------

def make_event(words: int, **kw) -> Event:
    data = {"title": "Фестиваль", "description": " ".join(["слово"] * words),
            "starts_on": timezone.localdate() + timedelta(days=10), "venue": "Парк", "address": "1 Main St",
            "city": "Орландо", "organizer": "Миссия", "contact_name": "Иван", "contact_email": "i@example.com",
            "status": Event.Status.APPROVED}
    data.update(kw)
    event = Event(**data)
    event.slug = event.make_unique_slug()
    event.save()
    return event


def test_event_with_price_and_tickets_is_indexed_from_40_words():
    assert make_event(45, price="Бесплатно", url="https://example.com/fest").is_indexable
    assert not make_event(45, price="", url="https://example.com/fest").is_indexable  # нет цены — мало данных
    assert not make_event(30, price="$20", url="https://example.com/fest").is_indexable
    assert make_event(85).is_indexable
    assert not make_event(85, starts_on=timezone.localdate() - timedelta(days=2)).is_indexable


# --- Конвейер ------------------------------------------------------------------------------

def test_too_few_facts_waits_for_editor_even_without_review():
    from pipeline.decisions import REVIEW, decide

    args = dict(score=8, is_sensitive=False, has_official_source=True, verified_ok=True, verifier_confidence=0.9,
                issues=[], auto_publish_enabled=True, auto_publish_min_score=5, min_confidence=Decimal("0.6"),
                publish_without_review=True, word_count=500, min_words=75)
    decision = decide(is_urgent=False, insufficient_facts=True, **args)
    assert decision.action == REVIEW and "фактов" in decision.reason
    assert decide(is_urgent=True, insufficient_facts=True, **args).publish  # срочное выходит сразу


# --- Главная -------------------------------------------------------------------------------

def test_lead_prefers_full_article_over_short_note(client):
    now = timezone.now()
    Article.objects.create(title="Короткая важная", teaser="t", body="Подробностей пока нет.", score=9,
                           status="published", published_at=now - timedelta(hours=1))
    Article.objects.create(title="Полноценная заметка", teaser="t", body=LONG, score=6, status="published",
                           published_at=now - timedelta(hours=2))
    html = client.get("/").content.decode()
    lead = html[html.index('class="lead'):html.index('class="lead__teaser')]
    assert "Полноценная заметка" in lead and "Короткая важная" in html


def test_home_has_no_business_block_and_newsletter_instead_of_telegram(client):
    Article.objects.create(title="Новость", teaser="t", body=LONG, status="published", published_at=timezone.now())
    html = client.get("/").content.decode()
    assert 'id="biz-h"' not in html and 'id="nl-cta-h"' in html and 'id="topics-h"' not in html


def test_diary_date_title_is_not_shown_as_headline():
    from lenta.models import Post

    assert Post(title="22 ноября, воскресенье", text="Утром всей семьёй в церковь.").teaser_title == \
        "Утром всей семьёй в церковь."
    assert Post(title="Главное за сутки", text="…").teaser_title == "Главное за сутки"


def test_article_shows_share_links_and_summary_box_title(client):
    a = Article.objects.create(title="Ипотека дорожает", teaser="t", body=LONG, for_you="Пункт", status="published",
                               published_at=timezone.now())
    html = client.get(a.get_absolute_url()).content.decode()
    assert "https://t.me/share/url?url=" in html and "wa.me" in html and "Коротко о главном" in html


# --- Где поесть --------------------------------------------------------------------------

def test_address_key_matches_same_place_under_other_city_or_site():
    from food.collector import address_key

    assert address_key("9723 Eagle Creek Center Blvd, Orlando, FL") == \
        address_key("9723 Eagle Creek Center Blvd, Lake Nona, FL 32832")
    assert address_key("Panama City Beach, FL") == ""  # без номера дома не сравниваем


# --- «Только переехали» ----------------------------------------------------------------------

def test_newcomers_hub_lists_published_guides_in_order(client):
    for slug, title in [("arenda-zhilya-prava-arendatora", "Аренда жилья"), ("florida-id", "Florida ID")]:
        Guide.objects.update_or_create(slug=slug, defaults={"title": title, "teaser": "t", "body": "Текст",
                                                            "status": Guide.Status.PUBLISHED,
                                                            "published_at": timezone.now()})
    html = client.get("/pereezd/").content.decode()
    assert html.index("/guides/arenda-zhilya-prava-arendatora/") < html.index("/guides/florida-id/")
    assert 'content="noindex' not in html
    assert client.get("/uk/pereezd/").status_code == 200
    assert 'href="/pereezd/"' in client.get("/").content.decode()


# --- Рассылка --------------------------------------------------------------------------------

def test_subscribe_confirm_send_and_unsubscribe(client):
    resp = client.post("/rassylka/", {"email": "Reader@Example.com"})
    assert resp.status_code == 200 and "Почти готово" in resp.content.decode()
    sub = Subscriber.objects.get(email="reader@example.com")
    assert not sub.is_active and len(mail.outbox) == 1 and str(sub.token) in mail.outbox[0].body

    client.get(sub.confirm_path())
    sub.refresh_from_db()
    assert sub.is_active

    Article.objects.create(title="Главная новость недели", teaser="Тизер", body=LONG, status="published",
                           published_at=timezone.now() - timedelta(days=1))
    from newsletter.mailer import send_weekly

    assert send_weekly().sent == 1
    letter = mail.outbox[-1]
    assert "Главная новость недели" in letter.body and letter.extra_headers["List-Unsubscribe"].startswith("<http")
    assert send_weekly().sent == 0  # повторный запуск в ту же неделю — без дублей

    client.get(sub.unsubscribe_path())  # почтовый сканер открыл ссылку — это ещё не отписка
    sub.refresh_from_db()
    assert sub.is_active
    client.post(sub.unsubscribe_path())
    sub.refresh_from_db()
    assert not sub.is_active


def test_subscribe_honeypot_and_repeat_do_not_send_twice(client):
    client.post("/rassylka/", {"email": "bot@example.com", "website": "http://spam"})
    assert not Subscriber.objects.filter(email="bot@example.com").exists() and not mail.outbox
    client.post("/rassylka/", {"email": "twice@example.com"})
    client.post("/rassylka/", {"email": "twice@example.com"})
    assert len(mail.outbox) == 1  # второе письмо-подтверждение — не раньше чем через 10 минут
