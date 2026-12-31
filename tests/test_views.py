import re
import pytest
from django.contrib.auth.models import User
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from ads.models import AdBanner
from news.models import Article, ArticleSource, Region, Topic
from sources.models import WeatherAlert

pytestmark = pytest.mark.django_db


@pytest.fixture
def article():
    a = Article.objects.create(
        title="Налоговые каникулы на товары к урагану", teaser="Что входит в список",
        body="Первый абзац.\n\nВторой абзац.", region=Region.objects.get(slug="miami"),
        topic=Topic.objects.get(slug="money"), status=Article.Status.PUBLISHED, published_at=timezone.now(),
        keep_indexed=True,
    )
    ArticleSource.objects.create(article=a, name="Florida Phoenix", url="https://floridaphoenix.com/x")
    return a


@override_settings(TELEGRAM_CHANNEL_URL="https://t.me/florida_ru")
def test_home_and_sections(client, article):
    for url in ("/", "/region/miami/", "/region/florida/", "/topic/safety/", "/business/", "/about/", "/rss/"):
        assert client.get(url).status_code == 200, url
    html = client.get("/").content.decode()
    assert article.title in html and "Подписаться" in html and "https://t.me/florida_ru" in html


@override_settings(TELEGRAM_CHANNEL_URL="")
def test_telegram_button_hidden_without_channel_url(client, article):
    from core.models import SiteSettings

    SiteSettings.objects.update(telegram_channel_url="https://t.me/")
    for url in ("/", article.get_absolute_url()):
        html = client.get(url).content.decode()
        html = re.sub(r'href="https://t\.me/share/[^"]*"', "", html)  # «Поделиться в Telegram» — не канал
        assert "t.me/" not in html and "Подписаться в Telegram" not in html and "Подписаться на канал" not in html, url


def test_digest_not_repeated_in_feed(client):
    now = timezone.now()
    for i in range(14):
        Article.objects.create(title=f"Заметка номер {i}", teaser="t", body="b", topic=Topic.objects.get(slug="laws"),
                               score=i, status=Article.Status.PUBLISHED, published_at=now - timezone.timedelta(minutes=i))
    ctx = client.get("/").context
    digest = {a.pk for a in ctx["most_important"]}
    assert len(digest) == 5 and not digest & {a.pk for a in ctx["feed"]}
    from news.views import LEAD_MORE

    # главная тема, три плитки, заметки под главной и дайджест — каждая заметка один раз
    assert len(ctx["feed"]) == 14 - 1 - 3 - LEAD_MORE - 5


def test_region_filter_includes_statewide(client, article):
    statewide = Article.objects.create(title="Закон для всего штата", teaser="t", body="b",
                                       region=Region.objects.get(slug="florida"),
                                       status=Article.Status.PUBLISHED, published_at=timezone.now())
    tampa_html = client.get("/region/tampa/").content.decode()
    assert statewide.title in tampa_html and article.title not in tampa_html


def test_article_page_has_seo_and_sources(client, article):
    html = client.get(article.get_absolute_url()).content.decode()
    assert '"@type": "NewsArticle"' in html
    assert 'rel="canonical"' in html and 'property="og:image"' in html
    assert "Florida Phoenix" in html and "https://floridaphoenix.com/x" in html
    assert "не юридическая и не финансовая консультация" in html
    assert html.count("<p>Первый абзац.</p>") == 1


def test_unpublished_article_hidden_from_public(client, article):
    article.status = Article.Status.REVIEW
    article.save()
    assert client.get(article.get_absolute_url()).status_code == 404
    staff = User.objects.create_user("ed", password="x", is_staff=True)
    client.force_login(staff)
    assert "Предпросмотр" in client.get(article.get_absolute_url()).content.decode()


def test_sitemaps(client, article):
    xml = client.get("/sitemap.xml").content.decode()
    assert article.get_absolute_url() in xml
    news = client.get("/news-sitemap.xml").content.decode()
    assert "<news:language>ru</news:language>" in news and article.title in news
    assert "Sitemap:" in client.get("/robots.txt").content.decode()


def test_weather_block_only_with_active_alerts(client, article):
    assert 'id="weather-h"' not in client.get("/").content.decode()
    WeatherAlert.objects.create(external_id="x", event="Hurricane Warning", event_ru="Предупреждение об урагане",
                                severity="Extreme", expires=timezone.now() + timezone.timedelta(hours=5))
    html = client.get("/").content.decode()
    assert 'id="weather-h"' in html and "Предупреждение об урагане" in html


def test_ads_respect_dates_and_region(client, article):
    AdBanner.objects.create(advertiser="Clinic Miami", slot="sidebar", headline="Врач в Майами",
                            url="https://example.com", region=Region.objects.get(slug="miami"))
    AdBanner.objects.create(advertiser="Old", slot="sidebar", headline="Просроченная реклама",
                            url="https://example.com", ends_at=timezone.now() - timezone.timedelta(days=1))
    assert "Врач в Майами" in client.get("/region/miami/").content.decode()
    assert "Врач в Майами" not in client.get("/region/tampa/").content.decode()
    assert "Просроченная реклама" not in client.get("/").content.decode()


def test_top_banner_markup_survives_ad_blockers_and_sits_after_lead(client, article):
    """Блок слота top: без классов и адресов из списков блокировщиков; на главной выведен и сразу после
    главной новости (для узкого экрана), и после «Главного» (для широкого), но не под шапкой."""
    banner = AdBanner.objects.create(advertiser="Церковь", slot="top", headline="Ярмарка", url="https://example.com")
    assert banner._meta.get_field("image").upload_to == "promo/"
    html = client.get("/").content.decode()
    assert html.count("Ярмарка") == 2
    assert html.index('id="main"') < html.index('class="lead') < html.index('promo-top--lead')
    assert html.index('promo-top--lead') < html.index('class="digest"') < html.index('promo-top--inline')
    for blocked in ('class="ad-top', 'ad-top"', "ad__label", "/media/ads/"):
        assert blocked not in html
    other = client.get(article.get_absolute_url()).content.decode()  # на прочих страницах блок один, под шапкой
    assert other.count("Ярмарка") == 1 and "promo-top--lead" not in other


@pytest.fixture
def home_memo():
    from guides.models import Guide

    return Guide.objects.create(
        slug="memo-dentist", title="Меняю стоматолога во Флориде", teaser="Снимки и план лечения",
        section="health", status=Guide.Status.PUBLISHED, published_at=timezone.now(), human_reviewed=True,
        author_name="MD Dental", author_about="стоматологическая клиника", on_home=True,
    )


def test_top_banner_beside_home_memo_on_wide_screen(client, article, home_memo):
    """Памятка + баннер top: на широком экране один ряд (баннер справа от памятки), на узком —
    баннер после главной новости. Нижний блок (после калькулятора) уходит: в разметке два блока,
    и CSS оставляет видимым ровно один."""
    AdBanner.objects.create(advertiser="Lucky Lady Bloom", slot="top", headline="Цветы", url="https://example.com",
                            region=Region.objects.get(slug="orlando"))
    html = client.get("/").content.decode()
    assert html.count("Цветы") == 2 and "promo-top--inline" not in html
    assert "{#" not in html  # многострочный {# #} Django печатает как текст
    assert html.index("promo-top--lead") < html.index('class="digest"') < html.index("memo-row--promo")
    assert html.index('class="memo-card"') < html.index('class="promo-beside"') < html.index('class="vc-banner"')
    row = html.split('class="memo-row memo-row--promo"', 1)[1].split('class="vc-banner"', 1)[0]
    assert "Реклама · Lucky Lady Bloom" in row and "Цветы" in row
    for blocked in ('class="ad-', "ad__", "ad-card", "/media/ads/"):
        assert blocked not in row

    # Регион, тема и заметка — как раньше: памятки там нет, ряда тоже.
    region = client.get("/region/orlando/").content.decode()
    assert "Цветы" in region and 'class="promo-top' in region
    assert "promo-beside" not in region
    assert "memo-row" not in region
    topic = client.get("/topic/safety/").content.decode()
    assert "Цветы" in topic and "promo-beside" not in topic and "memo-row" not in topic
    other = client.get(article.get_absolute_url()).content.decode()  # заметка из Майами: баннера Орландо нет
    assert "Цветы" not in other and "promo-beside" not in other


def test_memo_row_css_rules_are_not_swallowed_by_comments():
    """«*/» в тексте комментария (например, «promo*/memo*») закрывает его раньше и съедает следующее правило."""
    from pathlib import Path

    css = re.sub(r"/\*.*?\*/", "", (Path(__file__).parent.parent / "static/css/site.css").read_text(), flags=re.S)
    assert "*/" not in css and css.count("{") == css.count("}")
    assert re.search(r"(^|\})\s*\.memo-row \{ margin-top: 32px; \}", css)
    assert re.search(r"(^|\})\s*\.promo-beside \{ display: none; \}", css)


def test_home_memo_full_width_without_top_banner(client, article, home_memo):
    html = client.get("/").content.decode()
    assert 'class="memo-row"' in html and "memo-row--promo" not in html and "promo-beside" not in html
    # баннер для другого места (sidebar) или выключенный ряд не собирает
    AdBanner.objects.create(advertiser="Off", slot="top", headline="Выключен", url="https://example.com", is_active=False)
    AdBanner.objects.create(advertiser="Side", slot="sidebar", headline="Сбоку", url="https://example.com")
    html = client.get("/").content.decode()
    assert "memo-row--promo" not in html and "promo-beside" not in html and "Выключен" not in html


def test_top_banner_stays_below_without_home_memo(client, article):
    AdBanner.objects.create(advertiser="Lucky Lady Bloom", slot="top", headline="Цветы", url="https://example.com")
    html = client.get("/").content.decode()
    assert "memo-row" not in html and "promo-beside" not in html
    assert html.count("Цветы") == 2 and html.index("promo-top--lead") < html.index("promo-top--inline")


def test_admin_review_queue_publish_button(client, article):
    article.status = Article.Status.REVIEW
    article.review_reason = "Чувствительная тема"
    article.published_at = None
    article.save()
    admin = User.objects.create_superuser("admin", "a@example.com", "x")
    client.force_login(admin)
    queue = client.get(reverse("admin:news_reviewarticle_changelist")).content.decode()
    assert article.title in queue
    url = reverse("admin:news_reviewarticle_change", args=[article.pk])
    assert "Опубликовать" in client.get(url).content.decode()

    data = {
        "title": article.title, "teaser": article.teaser, "body": article.body, "region": article.region_id,
        "topic": article.topic_id, "status": "review", "slug": article.slug, "review_reason": "",
        "sources-TOTAL_FORMS": "0", "sources-INITIAL_FORMS": "0", "_publish": "1",
    }
    response = client.post(url, data)
    assert response.status_code == 302
    article.refresh_from_db()
    assert article.status == Article.Status.PUBLISHED and article.published_at is not None


def test_admin_pages_render(client):
    admin = User.objects.create_superuser("admin", "a@example.com", "x")
    client.force_login(admin)
    for name in ("admin:pipeline_aicall_changelist", "admin:sources_source_changelist",
                 "admin:ads_adbanner_changelist", "admin:news_article_changelist"):
        assert client.get(reverse(name)).status_code == 200, name
    assert client.get(reverse("admin:core_sitesettings_changelist")).status_code == 302


def test_merged_topics_share_pages(client):
    """«ЧП» + «Происшествия», «Деньги» + «Бизнес», «Афиша» + «Куда сходить»: один пункт меню, одна страница."""
    def make(title, slug):
        return Article.objects.create(title=title, teaser="t", body="Текст.", topic=Topic.objects.get(slug=slug),
                                      status=Article.Status.PUBLISHED, published_at=timezone.now())

    make("Пожар на складе в Хайалиа", "safety")
    make("Ограбление магазина в Тампе", "incidents")
    make("Цены на бензин снизились", "money")
    make("Фестиваль в парке Орландо", "events")
    safety = client.get("/topic/safety/").content.decode()
    assert "Пожар на складе" in safety and "Ограбление магазина" in safety and "ЧП и происшествия" in safety
    assert "Цены на бензин снизились" in client.get("/business/").content.decode()
    assert "Фестиваль в парке Орландо" in client.get("/afisha/").content.decode()
    for old, new in [("/topic/incidents/", "/topic/safety/"), ("/topic/money/", "/business/"),
                     ("/topic/events/", "/afisha/"), ("/topic/business/", "/business/")]:
        resp = client.get(old)
        assert resp.status_code == 301 and resp["Location"] == new, old
    nav = client.get("/").content.decode().split('aria-label="Темы"')[1].split("</nav>")[0]
    assert ">ЧП<" in nav and ">Деньги и бизнес<" in nav and ">Афиша<" in nav and ">Справочник<" in nav
    for gone in (">Происшествия<", ">Деньги<", ">Бизнес<", ">Ссылки и бизнесы<", 'href="/topic/events/"'):
        assert gone not in nav, gone
    # «Куда сходить» — теперь только заголовок группы разделов (Афиша, Живая музыка, Что посетить), не рубрика
    assert nav.count(">Куда сходить<") == 1 and 'section">Куда сходить</summary>' in nav
    assert nav.count('href="/afisha/"') == 1


def test_featured_pick_right_of_lead_on_home_only(client):
    from datetime import timedelta

    from core.models import SiteSettings

    now = timezone.now()
    lead = Article.objects.create(title="Главная тема дня", teaser="t", body="b", score=9, status="published",
                                  published_at=now - timedelta(hours=1))
    pick = Article.objects.create(title="Из Майами в Орландо вдоль океана", teaser="t", body="b", score=1,
                                  title_uk="З Маямі до Орландо вздовж океану", status="published",
                                  published_at=now - timedelta(hours=2))
    site = SiteSettings.load()
    assert "Выбор редакции" not in client.get("/").content.decode()

    site.featured_article = pick
    site.save()
    page = client.get("/").content.decode()
    assert 'class="pick"' in page and "Выбор редакции" in page
    assert page.count(pick.get_absolute_url()) == 2  # картинка и заголовок карточки, в ленте не повторяется
    assert page.index('class="lead') < page.index('class="pick"') < page.index('id="digest-h"')
    page_uk = client.get("/uk/").content.decode()
    assert "Вибір редакції" in page_uk and "З Маямі до Орландо вздовж океану" in page_uk
    assert 'class="pick"' not in client.get(reverse("news:topic", args=["weather"])).content.decode()

    site.featured_until = now - timedelta(minutes=1)  # срок вышел
    site.save()
    assert 'class="pick"' not in client.get("/").content.decode()
    site.featured_until = None
    site.featured_article = lead  # сама главная тема — карточка не дублирует её
    site.save()
    assert 'class="pick"' not in client.get("/").content.decode()
    pick.status = "rejected"
    pick.save()
    site.featured_article = pick
    site.save()
    assert 'class="pick"' not in client.get("/").content.decode()


def test_guide_of_the_day_right_of_lead_when_no_editorial_pick(client):
    from datetime import date, timedelta

    from core.models import SiteSettings
    from guides.models import Guide

    Guide.objects.all().delete()
    now = timezone.now()
    Article.objects.create(title="Главная тема дня", teaser="t", body="b", score=9, status="published",
                           published_at=now - timedelta(hours=1))
    guides = [Guide.objects.create(title=f"Гайд {n}", slug=f"daily-{n}", cover=f"guides/daily-{n}",
                                   status=Guide.Status.PUBLISHED, published_at=now) for n in range(5)]
    Guide.objects.create(title="Без обложки", slug="daily-nocover", status=Guide.Status.PUBLISHED, published_at=now)
    Guide.objects.create(title="Черновик", slug="daily-draft", cover="guides/x")

    # Один и тот же гайд весь день, за круг из 5 дней — каждый ровно по разу, черновик и гайд без обложки — никогда.
    start = date(2026, 11, 30) - timedelta(days=date(2026, 11, 30).toordinal() % 5)
    lap = [Guide.objects.of_the_day(start + timedelta(days=i)) for i in range(5)]
    assert sorted(g.pk for g in lap) == sorted(g.pk for g in guides)
    assert Guide.objects.of_the_day(start) == Guide.objects.of_the_day(start)

    today = Guide.objects.of_the_day()
    page = client.get("/").content.decode()
    assert 'class="pick pick--guide"' in page and "Гайд дня" in page and today.title in page
    assert page.index('class="lead') < page.index("pick--guide") < page.index('id="digest-h"')
    assert "pick--guide" not in client.get(reverse("news:topic", args=["weather"])).content.decode()

    # Выбор редакции важнее гайда дня.
    pick = Article.objects.create(title="Выбранная заметка", teaser="t", body="b", score=1, status="published",
                                  published_at=now - timedelta(hours=2))
    site = SiteSettings.load()
    site.featured_article = pick
    site.save()
    page = client.get("/").content.decode()
    assert 'class="pick"' in page and "pick--guide" not in page

    Guide.objects.all().delete()
    site.featured_article = None
    site.save()
    assert "class=\"pick" not in client.get("/").content.decode().split('class="digest"')[1].split("</aside>")[0]


def test_guide_banner_shows_new_guide_for_a_week_then_random_guides(client):
    from datetime import timedelta

    from guides.models import BANNER_RANDOM, Guide

    Guide.objects.all().delete()
    now = timezone.now()
    for n in range(4):
        Article.objects.create(title=f"Заметка {n}", teaser="t", body="b", status="published",
                               published_at=now - timedelta(hours=n + 1))
    old = [Guide.objects.create(title=f"Старый гайд {n}", slug=f"old-{n}", cover=f"guides/old-{n}",
                                status=Guide.Status.PUBLISHED, published_at=now - timedelta(days=30)) for n in range(5)]
    new = Guide.objects.create(title="Домашний бюджет", slug="budget", cover="guides/budget", teaser="Как считать деньги",
                               status=Guide.Status.PUBLISHED, published_at=now - timedelta(days=2))
    Guide.objects.create(title="Черновик", slug="draft", cover="guides/draft", published_at=now)

    banner = Guide.objects.banner()
    assert banner == {"fresh": new, "guides": []}
    page = client.get("/").content.decode()
    assert 'class="guide-banner"' in page and "Новый гайд" in page and new.get_absolute_url() in page
    assert "guide-banner" not in client.get(reverse("news:topic", args=["weather"])).content.decode()

    # Через неделю после публикации — случайные опубликованные гайды, без «Гайда дня».
    later = now + timedelta(days=6)
    banner = Guide.objects.banner(now=later, exclude=[old[0]])
    assert banner["fresh"] is None and len(banner["guides"]) == BANNER_RANDOM
    assert old[0] not in banner["guides"] and all(g.is_published for g in banner["guides"])

    new.published_at = now - timedelta(days=8)
    new.save()
    page = client.get("/").content.decode()
    assert "guide-banner--list" in page and "Полезные гайды" in page and "Новый гайд" not in page

    Guide.objects.all().delete()
    assert Guide.objects.banner() is None
    assert "guide-banner" not in client.get("/").content.decode()


def test_lead_more_under_lead_not_repeated_in_feed(client):
    from datetime import timedelta

    from news.views import LEAD_MORE

    now = timezone.now()
    made = [Article.objects.create(title=f"Заметка номер {i:02d}", teaser="t", body="b", score=1, status="published",
                                   published_at=now - timedelta(days=2, minutes=i)) for i in range(30)]
    page = client.get("/").content.decode()
    assert page.count('class="lead-more__item"') == LEAD_MORE
    assert 'class="lead-more lead-more--spill" hidden' in page and "js/front." in page
    block = page[page.index('class="lead-more"'):page.index("</ul>", page.index('class="lead-more"'))]
    shown = [a for a in made if a.title in block]
    assert len(shown) == LEAD_MORE
    for a in shown:  # под главной — значит не в ленте ниже
        assert page.count(a.get_absolute_url()) == 2  # картинка и заголовок
    assert 'class="lead-more"' not in client.get("/?page=2").content.decode()


def test_useful_links_to_immigration_assistant(client, article):
    page = client.get("/").content.decode()
    assert reverse("immigration:page") in page and "Иммиграционный помощник" in page
