"""Слой 1 для ИИ-агентов: /llms.txt и RSS-ленты (общая, по регионам, по темам; ru и uk).

Правило из docs/SEO_RULES.md: в ленты и llms.txt попадает только то, что открыто для поиска.
"""

import feedparser
import pytest
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from guides.models import Guide
from news.models import MIN_INDEX_WORDS, Article, Region, Topic
from stats.tracking import SKIP_PATHS, SKIP_PREFIXES

pytestmark = pytest.mark.django_db
CANON = {"SITE_URL": "https://tutflorida.com", "ALLOWED_HOSTS": ["tutflorida.com", "testserver"]}


@pytest.fixture(autouse=True)
def _fresh_cache():
    cache.clear()  # ленты и llms.txt кэшируются страницей
    yield
    cache.clear()


def article(title, *, region="orlando", topic="laws", words=MIN_INDEX_WORDS, status=Article.Status.PUBLISHED, **kw):
    return Article.objects.create(
        title=title, teaser=f"Анонс: {title}", body=("слово " * words).strip(), status=status,
        region=Region.objects.get(slug=region), topic=Topic.objects.get(slug=topic),
        published_at=timezone.now() if status == Article.Status.PUBLISHED else None, **kw)


def entries(client, url):
    resp = client.get(url)
    assert resp.status_code == 200 and resp["Content-Type"].startswith("application/rss+xml")
    parsed = feedparser.parse(resp.content)
    assert not parsed.bozo, parsed.bozo_exception  # лента корректна для программы чтения RSS
    return parsed


@override_settings(**CANON)
def test_feed_has_only_indexable_articles_with_teaser_not_full_text(client):
    long = article("Новые правила продления прав")
    short = article("Короткая заметка", words=40)
    kept = article("Короткая, но оставлена в индексе", words=40, keep_indexed=True)
    draft = article("Черновик", status=Article.Status.DRAFT)
    feed = entries(client, "/rss/")
    titles = [e.title for e in feed.entries]
    assert long.title in titles and kept.title in titles
    assert short.title not in titles and draft.title not in titles
    item = next(e for e in feed.entries if e.title == long.title)
    assert item.summary == long.teaser and "слово слово" not in item.summary  # анонс, а не текст
    assert item.link == f"https://tutflorida.com{long.get_absolute_url()}"
    assert {t.term for t in item.tags} == {"Законы и правила", "Орландо"}


@override_settings(**CANON)
def test_ukrainian_feed_only_translated_articles(client):
    translated = article("Переведённая", title_uk="Перекладена", teaser_uk="Анонс українською")
    article("Без перевода")
    feed = entries(client, "/uk/rss/")
    assert [e.title for e in feed.entries] == ["Перекладена"]
    assert feed.entries[0].summary == "Анонс українською"
    assert feed.feed.language == "uk" and feed.feed.title == "TutFlorida — новини штату"
    assert translated.title in [e.title for e in entries(client, "/rss/").entries]


@override_settings(**CANON)
def test_region_feed_includes_statewide_news_and_topic_feed_merged_topics(client):
    orlando = article("Орландо: новая дорога", region="orlando", topic="roads")
    statewide = article("Закон для всего штата", region="florida", topic="laws")
    tampa = article("Тампа: пробки", region="tampa", topic="roads")
    titles = [e.title for e in entries(client, "/rss/region/orlando/").entries]
    assert orlando.title in titles and statewide.title in titles and tampa.title not in titles
    feed = entries(client, "/rss/topic/roads/")
    assert {e.title for e in feed.entries} == {orlando.title, tampa.title}
    assert feed.feed.link == "https://tutflorida.com/topic/roads/"
    incident = article("Пожар на складе", topic="incidents")  # «Происшествия» влиты в «ЧП»
    assert incident.title in [e.title for e in entries(client, "/rss/topic/safety/").entries]
    assert client.get("/rss/topic/incidents/").status_code == 404  # у влитой темы нет своей страницы и ленты
    assert client.get("/rss/region/nowhere/").status_code == 404
    assert entries(client, "/uk/rss/region/orlando/").feed.language == "uk"


def test_region_and_topic_pages_announce_their_feed(client):
    html = client.get("/region/tampa/").content.decode()
    assert 'type="application/rss+xml"' in html and 'href="/rss/region/tampa/"' in html
    assert 'href="/rss/topic/weather/"' in client.get("/topic/weather/").content.decode()


@override_settings(**CANON)
def test_llms_txt_lists_sections_from_database(client):
    Guide.objects.create(title="Как получить Florida ID", slug="test-florida-id", teaser="Документы и очередь",
                         body="Текст", status=Guide.Status.PUBLISHED, published_at=timezone.now(), human_reviewed=True)
    Guide.objects.create(title="Секретный черновик гайда", slug="test-draft", body="Текст")
    Region.objects.create(slug="keys", name="Кис", name_locative="на Кис", order=9)
    resp = client.get("/llms.txt")
    assert resp.status_code == 200 and resp["Content-Type"] == "text/plain; charset=utf-8"
    text = resp.content.decode()
    assert text.startswith("# TutFlorida\n\n> TutFlorida (tutflorida.com) is an independent news")
    assert "https://tutflorida.com/uk/guides/" in text  # про украинскую версию
    assert "[Новости: Кис](https://tutflorida.com/region/keys/)" in text  # регионы — из базы
    assert "RSS https://tutflorida.com/rss/region/keys/" in text
    assert "https://tutflorida.com/rss/topic/weather/" in text
    assert "/topic/incidents/" not in text and "/rss/topic/money/" not in text  # влитые темы
    assert "[Как получить Florida ID](https://tutflorida.com/guides/test-florida-id/)" in text
    assert "Секретный черновик" not in text
    for path in ("/afisha/", "/immigraciya/", "/about/", "/corrections/", "/links/", "/uragany/"):
        assert f"https://tutflorida.com{path}" in text
    # Мало проверенных заведений — раздел закрыт noindex, и в llms.txt его нет.
    assert "/zhivaya-muzyka/" not in text and "/gde-poest/" not in text


def test_machine_addresses_do_not_count_as_reader_visits():
    for path in ("/llms.txt", "/rss/", "/uk/rss/topic/weather/"):
        assert path in SKIP_PATHS or path.startswith(SKIP_PREFIXES)
