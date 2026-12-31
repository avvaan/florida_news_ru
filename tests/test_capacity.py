"""Запас прочности под нагрузкой: общий кэш для всех процессов, сжатие ответов, постраничный справочник,
число запросов к базе на главной и в рубрике справочника."""

import gzip
import json
import re
import shutil
from datetime import timedelta
from unittest import mock

import pytest
from django.conf import settings
from django.core.cache import CacheHandler, cache, caches
from django.core.cache.backends.db import DatabaseCache
from django.db import connection
from django.utils import timezone

from ads.models import AdBanner
from classifieds.models import Ad, Category as AdCategory
from directory.models import Listing
from directory.views import PER_PAGE
from guides.models import Guide
from news.models import Article, Region, Topic
from sources.models import WeatherAlert

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def fresh_cache():
    cache.clear()
    yield
    cache.clear()


def other_worker_cache():
    """Кэш так, как его видит другой процесс gunicorn: свой объект подключения, без общей памяти с этим."""
    return CacheHandler()["default"]


# --- общий кэш ---------------------------------------------------------------


def test_default_cache_is_shared_by_all_processes():
    """Кэш по умолчанию — таблица в базе, а не память процесса: лимиты одинаковы при любом числе процессов."""
    assert isinstance(caches["default"], DatabaseCache)
    cache.set("probe", 7, 60)
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT COUNT(*) FROM {settings.CACHES['default']['LOCATION']}")
        assert cursor.fetchone()[0] == 1
    assert other_worker_cache().get("probe") == 7


def make_ad() -> Ad:
    Ad.objects.all().delete()
    now = timezone.now()
    return Ad.objects.create(category=AdCategory.objects.exclude(parent=None).first(), title="Диван", city="Miami",
                             description="Хороший диван", contact_name="Анна", phone="+13055551234",
                             status=Ad.Status.APPROVED, published_at=now, expires_at=now + timedelta(days=30))


def test_contacts_limit_is_one_for_all_workers(client):
    """«Показать контакты»: 40 в час с одного адреса, даже если запросы попадают в разные процессы."""
    from classifieds import views

    ad = make_ad()
    workers = [views.cache, other_worker_cache(), other_worker_cache()]
    codes = []
    for n in range(views.CONTACTS_PER_HOUR + 2):
        with mock.patch.object(views, "cache", workers[n % len(workers)]):
            codes.append(client.post(f"/obyavleniya/{ad.pk}/contacts/").status_code)
    assert codes == [200] * views.CONTACTS_PER_HOUR + [429, 429]


def test_edits_per_day_limit_is_one_for_all_workers(client):
    from classifieds import views

    ad = make_ad()
    workers = [views.cache, other_worker_cache()]
    for n in range(views.EDITS_PER_DAY):
        workers[n % 2].set(f"ad-edits:{ad.pk}", workers[n % 2].get(f"ad-edits:{ad.pk}", 0) + 1, 24 * 3600)
    with mock.patch.object(views, "cache", other_worker_cache()):
        html = client.post(ad.get_manage_url() + "edit/", {"title": "x"}).content.decode()
    assert "Сегодня объявление уже правили много раз" in html


def test_beacon_rate_limit_is_one_for_all_workers(rf):
    from stats import tracking

    request = rf.post("/stats/hit/", REMOTE_ADDR="203.0.113.7")
    workers = [tracking.cache, other_worker_cache()]
    results = []
    for n in range(tracking.RATE_LIMIT + 1):
        with mock.patch.object(tracking, "cache", workers[n % 2]):
            results.append(tracking.rate_limited(request))
    assert results == [False] * tracking.RATE_LIMIT + [True]


def test_immigration_purge_runs_once_an_hour_for_all_workers():
    from immigration import privacy

    with mock.patch.object(privacy, "purge_expired") as purge:
        privacy.purge_expired_throttled()
        with mock.patch.object(privacy, "cache", other_worker_cache()):
            privacy.purge_expired_throttled()
    assert purge.call_count == 1


# --- сжатие ------------------------------------------------------------------


def test_middleware_order_gzip_right_after_whitenoise():
    middleware = settings.MIDDLEWARE
    assert middleware.index("core.middleware.TextGZipMiddleware") == middleware.index(
        "whitenoise.middleware.WhiteNoiseMiddleware") + 1


def test_html_is_gzipped_and_varies_on_accept_encoding(client):
    response = client.get("/", HTTP_ACCEPT_ENCODING="gzip, deflate, br")
    assert response.status_code == 200 and response["Content-Encoding"] == "gzip"
    assert "Accept-Encoding" in response["Vary"]
    assert "<html" in gzip.decompress(response.content).decode()

    plain = client.get("/")  # браузер без gzip получает обычную страницу, кэш различает их по Vary
    assert not plain.has_header("Content-Encoding") and "Accept-Encoding" in plain["Vary"]
    assert "<html" in plain.content.decode()


def test_xml_is_gzipped(client):
    response = client.get("/sitemap.xml", HTTP_ACCEPT_ENCODING="gzip")
    assert response["Content-Encoding"] == "gzip"
    assert b"<urlset" in gzip.decompress(b"".join(response.streaming_content) if response.streaming
                                         else response.content)


@pytest.fixture
def built_static(settings, tmp_path):
    """STATIC_ROOT, как после сборки. Его наполняет collectstatic (build.sh, Dockerfile) — на чистом checkout
    папки staticfiles/ нет, а в тестах (DEBUG выключен) WhiteNoise отдаёт файлы только из неё. Тест от сборки
    не зависит: стили сайта кладём во временную папку. WhiteNoise читает STATIC_ROOT при создании, а тестовый
    клиент создаёт middleware на первом запросе — уже с этой настройкой."""
    shutil.copytree(settings.BASE_DIR / "static" / "css", tmp_path / "css")
    settings.STATIC_ROOT = tmp_path


def test_static_from_whitenoise_never_reaches_gzip(client, built_static):
    """Статику отдаёт WhiteNoise (на проде — заранее сжатый .gz из сборки); middleware сжатия её не видит."""
    from core.middleware import TextGZipMiddleware

    seen = []
    original = TextGZipMiddleware.process_response

    def spy(self, request, response):
        seen.append(request.path)
        return original(self, request, response)

    with mock.patch.object(TextGZipMiddleware, "process_response", spy):
        static = client.get("/static/css/site.css", HTTP_ACCEPT_ENCODING="gzip")
        page = client.get("/", HTTP_ACCEPT_ENCODING="gzip")
    assert static.status_code == 200 and page["Content-Encoding"] == "gzip"
    assert seen == ["/"]


@pytest.mark.parametrize("content_type, compressed", [
    ("text/html; charset=utf-8", True), ("application/json", True), ("text/csv; charset=utf-8", True),
    ("image/png", False), ("image/jpeg", False), ("font/woff2", False), ("application/zip", False),
])
def test_only_text_is_compressed(rf, content_type, compressed):
    """Картинки из /media/ (их отдаёт сам Django), шрифты и архивы уже сжаты — второй раз их не жмём."""
    from django.http import HttpResponse

    from core.middleware import TextGZipMiddleware

    middleware = TextGZipMiddleware(lambda request: HttpResponse(b"a" * 5000, content_type=content_type))
    response = middleware(rf.get("/", HTTP_ACCEPT_ENCODING="gzip"))
    assert (response.get("Content-Encoding") == "gzip") is compressed
    assert len(response.content) < 500 if compressed else len(response.content) == 5000


# --- справочник: постраничный вывод ------------------------------------------------


def cards(html: str) -> int:
    return html.count('class="dir__card"')


def robots(html: str) -> str:
    return re.search(r'<meta name="robots" content="([^"]+)"', html).group(1)


def test_big_directory_category_is_paginated(client):
    doctors = Listing.objects.active().filter(category__slug="vrachi").count()
    assert doctors > 2 * PER_PAGE  # рубрика из миграций — больше двух страниц
    first = client.get("/links/vrachi/").content.decode()
    assert cards(first) == PER_PAGE
    pages = -(-doctors // PER_PAGE)
    assert f"Страница 1 из {pages}" in first and 'href="?page=2" rel="next"' in first
    assert "noindex" not in robots(first)  # первая страница рубрики — в индексе, как и была
    jsonld = [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', first, re.S)]
    item_list = next(d for d in jsonld if d["@type"] == "ItemList")
    assert len(item_list["itemListElement"]) == PER_PAGE

    second = client.get("/links/vrachi/?page=2").content.decode()
    assert cards(second) == PER_PAGE and robots(second) == "noindex, follow"
    assert 'href="?" rel="prev"' in second  # «Назад» на первую страницу — адрес без ?page, как в «Где поесть»

    last = client.get(f"/links/vrachi/?page={pages}").content.decode()
    assert cards(last) == doctors - (pages - 1) * PER_PAGE and "rel=\"next\"" not in last
    assert cards(client.get("/links/vrachi/?page=999").content.decode()) == cards(last)  # за краем — последняя
    assert cards(client.get("/links/vrachi/?page=abc").content.decode()) == PER_PAGE


def test_all_doctors_reachable_across_pages(client):
    doctors = set(Listing.objects.active().filter(category__slug="vrachi").values_list("name", flat=True))
    seen, page = set(), 1
    while True:
        html = client.get(f"/links/vrachi/?page={page}").content.decode()
        seen |= set(re.findall(r'<h2 class="dir__card-h"><a [^>]*>([^<]+)</a>', html))
        if 'rel="next"' not in html:
            break
        page += 1
    from django.utils.html import escape
    assert {escape(name) for name in doctors} == seen


def test_filters_keep_working_with_pages_and_reset_page(client):
    kids = Listing.objects.active().filter(category__slug="vrachi", specialty="kids").count()
    html = client.get("/links/vrachi/?page=2").content.decode()
    # кнопки направлений и регионов со второй страницы ведут на первую страницу выборки
    assert 'href="?spec=kids"' in html and "page=2&amp;spec" not in html and "spec=kids&amp;page" not in html
    filtered = client.get("/links/vrachi/?spec=kids").content.decode()
    assert cards(filtered) == min(kids, PER_PAGE) and robots(filtered) == "noindex, follow"


def test_region_page_counts_all_places_not_just_page(client):
    region = (Listing.objects.active().filter(category__slug="vrachi").exclude(region=None)
              .values_list("region__slug", flat=True))
    from collections import Counter
    slug, count = Counter(region).most_common(1)[0]
    html = client.get(f"/links/vrachi/{slug}/").content.decode()
    assert cards(html) == min(count, PER_PAGE)
    assert re.search(rf"{count} (место|места|мест) ", html)


def test_directory_category_queries_do_not_grow_with_listings(client, django_assert_max_num_queries):
    """Раньше каждая карточка тянула свою рубрику отдельным запросом: 232 запроса на «Врачей»."""
    client.get("/links/vrachi/")  # настройки сайта создаются при первом запросе
    with django_assert_max_num_queries(10):
        client.get("/links/vrachi/")
    with django_assert_max_num_queries(10):
        client.get("/links/vrachi/?page=3")


def test_big_category_page_is_light(client):
    html = client.get("/links/vrachi/").content
    assert len(html) < 150_000  # было 520 КБ на всю рубрику


# --- главная: число запросов -------------------------------------------------------


def fill_home(n_articles: int):
    now = timezone.now()
    miami, money = Region.objects.get(slug="miami"), Topic.objects.get(slug="money")
    for i in range(n_articles):
        Article.objects.create(title=f"Заметка {i}", teaser="Анонс", body="Абзац.\n\nЕщё абзац. " * 200,
                               region=miami if i % 2 else None, topic=money, score=i,
                               status=Article.Status.PUBLISHED, published_at=now - timedelta(minutes=i))
    for i, section in enumerate(Guide.Section.values):
        Guide.objects.create(title=f"Гайд {i}", slug=f"guide-{i}", teaser="t", body="Текст гайда. " * 3000,
                             section=section, cover=f"guides/guide-{i}" if i == 0 else "",
                             status=Guide.Status.PUBLISHED, published_at=now)
    for slot in ("top", "sidebar", "infeed"):
        AdBanner.objects.create(advertiser="A", slot=slot, headline=f"Баннер {slot}", url="https://example.com")
    WeatherAlert.objects.create(external_id="x", event="Flood Watch", event_ru="Угроза наводнения",
                                severity="Moderate", expires=now + timedelta(hours=5))
    make_ad()


def home_queries(client) -> int:
    from django.test.utils import CaptureQueriesContext

    client.get("/")
    with CaptureQueriesContext(connection) as queries:
        assert client.get("/").status_code == 200
    return len(queries)


def test_home_query_count_has_a_ceiling(client):
    fill_home(30)
    assert home_queries(client) <= 18  # до 7.12.2026 на этих же данных было 21; +1 — фото в блоке объявлений


def test_home_query_count_does_not_grow_with_content(client):
    fill_home(25)
    few = home_queries(client)
    for i in range(40):
        Article.objects.create(title=f"Ещё {i}", teaser="t", body="b", status=Article.Status.PUBLISHED,
                               published_at=timezone.now() - timedelta(hours=1, minutes=i))
    assert home_queries(client) == few


def test_home_does_not_load_full_texts(client):
    fill_home(30)
    from django.test.utils import CaptureQueriesContext

    client.get("/")
    with CaptureQueriesContext(connection) as queries:
        client.get("/")
    # LENGTH(body) — число, а не текст: так главная отличает полноценные заметки от коротких (news.views).
    sqls = [q["sql"].replace('LENGTH("news_article"."body")', "") for q in queries.captured_queries]
    heavy = [sql for sql in sqls if '"news_article"."body"' in sql or '"guides_guide"."body"' in sql]
    assert heavy == []


def test_banners_one_per_slot_in_one_query(client, django_assert_num_queries):
    from news.views import ads_for

    AdBanner.objects.create(advertiser="A", slot="top", headline="Верх", url="https://example.com", priority=5)
    AdBanner.objects.create(advertiser="B", slot="top", headline="Верх попроще", url="https://example.com")
    AdBanner.objects.create(advertiser="C", slot="sidebar", headline="Сбоку", url="https://example.com")
    with django_assert_num_queries(1):
        found = ads_for()
    assert found["top"].headline == "Верх" and found["sidebar"].headline == "Сбоку" and found["infeed"] is None


# --- gunicorn ------------------------------------------------------------------


def load_gunicorn_conf(monkeypatch, **env):
    import runpy

    for key in ("WEB_CONCURRENCY", "GUNICORN_THREADS", "GUNICORN_BIND"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return runpy.run_path(str(settings.BASE_DIR / "deploy" / "gunicorn.conf.py"))


def test_gunicorn_workers_from_environment(monkeypatch):
    conf = load_gunicorn_conf(monkeypatch)
    assert (conf["workers"], conf["threads"], conf["bind"]) == (6, 4, "0.0.0.0:8000")
    conf = load_gunicorn_conf(monkeypatch, WEB_CONCURRENCY="3", GUNICORN_THREADS="2")
    assert (conf["workers"], conf["threads"]) == (3, 2)


def test_dockerfile_uses_gunicorn_conf():
    dockerfile = (settings.BASE_DIR / "Dockerfile").read_text()
    assert '"-c", "deploy/gunicorn.conf.py"' in dockerfile and '"--workers"' not in dockerfile
