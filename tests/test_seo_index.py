"""SEO-аудит 31.12.2026: что открыто для поиска, а что нет (docs/SEO_RULES.md).

Фильтры и страницы 2+ лент — noindex; теги и почти пустые разделы — по числу полноценных заметок;
robots.txt закрывает формы, у которых адресов столько же, сколько страниц на сайте; заголовки и описания.
"""

import json
import re
import xml.etree.ElementTree as ET
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from core.models import Author
from news.models import MIN_INDEX_WORDS, Article, Region, Tag, Topic
from news.templatetags.news_extras import TITLE_MAX, seo_description, seo_title

pytestmark = pytest.mark.django_db

SM = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
NEWS = "{http://www.google.com/schemas/sitemap-news/0.9}"
LONG = " ".join(["слово"] * (MIN_INDEX_WORDS + 50))
SHORT = " ".join(["слово"] * 60)


def article(title, *, body=LONG, region="tampa", topic="weather", minutes=0, **kw):
    return Article.objects.create(
        title=title, teaser=f"Анонс: {title}", body=body, status=Article.Status.PUBLISHED,
        region=Region.objects.get(slug=region) if region else None,
        topic=Topic.objects.get(slug=topic) if topic else None,
        published_at=timezone.now() - timedelta(minutes=minutes), **kw)


def head(client, url) -> dict:
    """Мета-теги страницы: robots, canonical, title, description и адреса hreflang."""
    response = client.get(url)
    assert response.status_code == 200, (url, response.status_code)
    html = response.content.decode()
    find = lambda pattern: (m.group(1) if (m := re.search(pattern, html)) else "")  # noqa: E731
    return {
        "html": html.replace("\u00a0", " "),  # видимый текст идёт через nbsp_ru; meta ниже — из исходного HTML
        "robots": find(r'<meta name="robots" content="([^"]*)"'),
        "canonical": find(r'<link rel="canonical" href="([^"]*)"').replace("&amp;", "&"),
        "title": find(r"<title>([^<]*)</title>"),
        "description": find(r'<meta name="description" content="([^"]*)"'),
        "hreflang": dict(re.findall(r'<link rel="alternate" hreflang="([^"]+)" href="([^"]+)"', html)),
        "og_url": find(r'<meta property="og:url" content="([^"]*)"').replace("&amp;", "&"),
    }


def sitemap_locs(client) -> list[str]:
    cache.clear()
    root = ET.fromstring(client.get("/sitemap.xml").content)
    cache.clear()
    return [el.text for el in root.iter(f"{SM}loc")]


# --- фильтры в адресе главной ----------------------------------------------------------------------------

def test_region_topic_filter_is_noindex_with_its_own_canonical(client):
    article("Шторм идёт на Тампу")
    page = head(client, "/?region=tampa&topic=weather")
    assert page["robots"] == "noindex, follow"
    # раньше canonical вёл на главную: Google получал «эта страница — копия главной» при другом содержании
    assert page["canonical"] == page["og_url"] == "http://localhost:8000/?region=tampa&topic=weather"
    assert page["hreflang"] == {}
    assert "<h1" in page["html"] and "Погода и ураганы в Тампе</h1>" in page["html"]
    assert page["title"].startswith("Погода и ураганы в Тампе")
    assert "Шторм идёт на Тампу" in page["html"]
    assert 'application/ld+json">{"@context": "https://schema.org", "@type": "CollectionPage"' not in page["html"]


def test_links_to_filter_pages_are_nofollow(client):
    article("Шторм идёт на Тампу")
    html = client.get("/region/tampa/").content.decode()
    link = re.search(r'<a class="chip[^"]*" href="/\?region=tampa&amp;topic=weather"[^>]*>', html).group(0)
    assert 'rel="nofollow"' in link


def test_single_filter_redirects_to_the_section_page(client):
    """Один фильтр — это уже страница региона или темы: одна страница — один адрес."""
    response = client.get("/?region=tampa")
    assert response.status_code == 301 and response["Location"] == "/region/tampa/"
    response = client.get("/?topic=weather")
    assert response.status_code == 301 and response["Location"] == "/topic/weather/"
    response = client.get("/?region=tampa&page=2")
    assert response.status_code == 301 and response["Location"] == "/region/tampa/?page=2"
    assert client.get("/?region=net-takogo").status_code == 200  # неизвестный регион — просто главная
    response = client.get("/?region=net-takogo&topic=weather")  # от неизвестного региона остаётся одна тема
    assert response.status_code == 301 and response["Location"] == "/topic/weather/"


# --- страницы 2+ --------------------------------------------------------------------------------------------

def test_second_page_of_a_feed_is_noindex_with_page_in_title_and_canonical(client):
    for n in range(25):
        article(f"Новость {n}", minutes=n)
    first = head(client, "/region/tampa/")
    assert first["robots"].startswith("index, follow") and first["canonical"] == "http://localhost:8000/region/tampa/"
    assert set(first["hreflang"]) == {"ru", "uk", "x-default"}
    second = head(client, "/region/tampa/?page=2")
    assert second["robots"] == "noindex, follow"
    assert second["canonical"] == "http://localhost:8000/region/tampa/?page=2"
    assert "страница 2" in second["title"] and second["title"] != first["title"]
    assert second["description"].endswith("Страница 2.") and second["description"] != first["description"]
    # hreflang и og:url вели на первую страницу при canonical на вторую — теперь везде один и тот же ?page=2
    assert second["hreflang"] == {"ru": "http://localhost:8000/region/tampa/?page=2",
                                  "uk": "http://localhost:8000/uk/region/tampa/?page=2",
                                  "x-default": "http://localhost:8000/region/tampa/?page=2"}
    assert second["og_url"] == second["canonical"]
    assert first["og_url"] == first["canonical"] and "page" not in first["hreflang"]["uk"]
    home = head(client, "/?page=2")
    assert home["robots"] == "noindex, follow" and home["canonical"] == "http://localhost:8000/?page=2"
    topic = head(client, "/topic/weather/?page=2")
    assert topic["robots"] == "noindex, follow" and "страница 2" in topic["title"]


def test_second_page_in_ukrainian(client):
    for n in range(25):
        article(f"Новость {n}", minutes=n)
    page = head(client, "/uk/region/tampa/?page=2")
    assert page["robots"] == "noindex, follow" and "сторінка 2" in page["title"]
    assert page["canonical"] == page["og_url"] == page["hreflang"]["uk"] == "http://localhost:8000/uk/region/tampa/?page=2"
    assert page["hreflang"]["ru"] == page["hreflang"]["x-default"] == "http://localhost:8000/region/tampa/?page=2"


# --- теги ---------------------------------------------------------------------------------------------------

def test_tag_page_needs_three_substantial_articles(client):
    short_tag, long_tag = Tag.objects.create(name="короткие"), Tag.objects.create(name="полноценные")
    for n in range(4):  # четыре коротких пересказа (они сами noindex) — страница тега тонкая
        article(f"Коротко {n}", body=SHORT, minutes=n).tags.add(short_tag)
    for n in range(3):
        article(f"Подробно {n}", minutes=n).tags.add(long_tag)
    assert head(client, short_tag.get_absolute_url())["robots"] == "noindex, follow"
    page = head(client, long_tag.get_absolute_url())
    assert page["robots"].startswith("index, follow")
    assert '"@type": "CollectionPage"' in page["html"]

    locs = sitemap_locs(client)
    assert f"http://localhost:8000{long_tag.get_absolute_url()}" in locs
    assert not any(loc.endswith(short_tag.get_absolute_url()) for loc in locs)  # noindex в sitemap — противоречие

    # со страницы заметки ссылаемся только на открытый тег
    both = article("Заметка с двумя тегами")
    both.tags.add(short_tag, long_tag)
    html = client.get(both.get_absolute_url()).content.decode()
    assert f'href="{long_tag.get_absolute_url()}"' in html and f'href="{short_tag.get_absolute_url()}"' not in html


def test_short_article_kept_in_index_by_editor_counts_for_the_tag(client):
    tag = Tag.objects.create(name="оставлены редактором")
    for n in range(3):
        article(f"Коротко, но важно {n}", body=SHORT, keep_indexed=True, minutes=n).tags.add(tag)
    assert head(client, tag.get_absolute_url())["robots"].startswith("index, follow")


def test_tag_second_page_canonical_is_itself(client):
    tag = Tag.objects.create(name="много")
    for n in range(23):
        article(f"Заметка {n}", minutes=n).tags.add(tag)
    page = head(client, f"{tag.get_absolute_url()}?page=2")
    assert page["robots"] == "noindex, follow"
    assert page["canonical"] == page["og_url"] == f"http://localhost:8000{tag.get_absolute_url()}?page=2"
    assert page["hreflang"]["ru"] == page["canonical"]


# --- sitemap ------------------------------------------------------------------------------------------------

def test_sitemap_sections_have_lastmod(client):
    fresh = article("Свежая заметка о погоде")
    cache.clear()
    root = ET.fromstring(client.get("/sitemap.xml").content)
    cache.clear()
    lastmod = {url.find(f"{SM}loc").text: url.find(f"{SM}lastmod") for url in root.iter(f"{SM}url")}
    for path in ("/region/tampa/", "/topic/weather/", "/region/florida/"):
        node = lastmod[f"http://localhost:8000{path}"]
        if path == "/region/florida/":  # в ленте штата своих заметок нет — даты нет
            assert node is None
        else:
            assert node is not None and node.text[:10] == f"{timezone.localtime(fresh.published_at):%Y-%m-%d}"


def test_news_sitemap_lists_ukrainian_version_of_translated_articles(client):
    translated = article("Заметка с переводом", title_uk="Нотатка з перекладом", teaser_uk="Анонс",
                         body_uk=LONG.replace("слово", "слово-українською"))
    article("Заметка без перевода", minutes=1)
    cache.clear()
    news = ET.fromstring(client.get("/news-sitemap.xml").content)
    cache.clear()
    rows = {u.find(f"{SM}loc").text: (u.find(f"{NEWS}news/{NEWS}publication/{NEWS}language").text,
                                      u.find(f"{NEWS}news/{NEWS}title").text) for u in news.findall(f"{SM}url")}
    assert rows[f"http://localhost:8000{translated.get_absolute_url()}"] == ("ru", "Заметка с переводом")
    assert rows[f"http://localhost:8000/uk{translated.get_absolute_url()}"] == ("uk", "Нотатка з перекладом")
    assert len(rows) == 3  # у заметки без перевода страница /uk/ закрыта noindex — в sitemap только русская


def test_author_without_bio_and_articles_is_noindex_and_not_in_sitemap(client):
    empty = Author.objects.create(name="Пустой Автор", slug="pustoy", is_active=True)
    writer = Author.objects.create(name="Пишущий Автор", slug="pishushchiy", is_active=True)
    article("Заметка автора", author=writer)
    assert head(client, empty.get_absolute_url())["robots"] == "noindex, follow"
    page = head(client, writer.get_absolute_url())
    assert page["robots"].startswith("index, follow") and "Материалы автора" in page["description"]
    locs = sitemap_locs(client)
    assert any(loc.endswith(writer.get_absolute_url()) for loc in locs)
    assert not any(loc.endswith(empty.get_absolute_url()) for loc in locs)


# --- лента читателей на украинской версии --------------------------------------------------------------------

def test_community_pages_are_russian_only_for_search(client):
    ru, uk = head(client, "/lenta/"), head(client, "/uk/lenta/")
    assert ru["robots"].startswith("index, follow") and uk["robots"] == "noindex, follow"
    # посты читателей не переводятся: украинский адрес в hreflang не объявляем
    assert set(ru["hreflang"]) == {"ru", "x-default"} and set(uk["hreflang"]) == {"ru", "x-default"}
    assert head(client, "/uk/blogi/")["robots"] == "noindex, follow"


# --- robots.txt и favicon -----------------------------------------------------------------------------------

def test_robots_txt_blocks_forms_but_not_content(client):
    """Закрыты формы и адреса только для POST; листинги, карточки, статьи и формы «добавить» открыты."""
    lines = client.get("/robots.txt").content.decode().splitlines()
    for rule in ("Disallow: /admin/", "Disallow: /api/", "Disallow: /cdn-cgi/", "Disallow: /lenta/vhod/",
                 "Disallow: /uk/lenta/vhod/", "Disallow: /kabinet/", "Disallow: /uk/kabinet/",
                 "Disallow: /links/*/update/", "Disallow: /uk/links/*/update/", "Disallow: /*/oshibka/",
                 "Disallow: /comments/", "Disallow: /uk/comments/", "Disallow: /obyavleniya/*/contacts/",
                 "Disallow: /uk/obyavleniya/*/contacts/"):
        assert rule in lines, rule
    disallowed = [line.split(": ", 1)[1] for line in lines if line.startswith("Disallow:")]
    # ни одно правило не задевает содержание: главную, новости, гайды, справочник, ленту
    as_regex = [re.compile("^" + re.escape(rule).replace(r"\*", ".*")) for rule in disallowed]
    for path in ("/", "/uk/", "/news/zametka/", "/guides/", "/links/", "/links/vrachi/", "/links/vrachi/miami/",
                 "/links/vrachi/12-doktor/", "/lenta/", "/blogi/", "/tag/orlando/", "/region/miami/?page=2",
                 "/gde-poest/", "/deti/kruzhok/shkola/", "/static/css/site.css", "/sitemap.xml",
                 "/obyavleniya/", "/obyavleniya/add/", "/obyavleniya/12-divan/", "/obyavleniya/rabota/",
                 "/uk/obyavleniya/add/", "/links/add/", "/uk/links/add/", "/links/vrachi/12-doktor/"):
        assert not any(rule.match(path) for rule in as_regex), path
    for path in ("/lenta/vhod/?next=/news/zametka/", "/uk/lenta/vhod/", "/links/vrachi/12-doktor/update/",
                 "/gde-poest/mesto/kafe/oshibka/", "/uk/deti/kruzhok/shkola/oshibka/", "/kabinet/posty/",
                 "/cdn-cgi/l/email-protection", "/comments/article/15/", "/comments/listing/7/",
                 "/uk/comments/report/3/", "/obyavleniya/12/contacts/", "/uk/obyavleniya/12/contacts/"):
        assert any(rule.match(path) for rule in as_regex), path


def test_login_link_in_header_is_nofollow(client):
    html = client.get("/guides/").content.decode()
    link = re.search(r'<a class="tg-link member-link" href="/lenta/vhod/\?next=/guides/"[^>]*>', html).group(0)
    assert 'rel="nofollow"' in link


def test_every_login_link_outside_login_pages_is_nofollow(client):
    """Вход и регистрация: ссылки с ?next=<адрес страницы> есть в шапке, в ленте, в блогах, под постами."""
    for url in ("/", "/lenta/", "/blogi/", "/uk/lenta/"):
        html = client.get(url).content.decode()
        links = re.findall(r'<a [^>]*href="(?:/uk)?/lenta/(?:vhod|registraciya)/[^"]*"[^>]*>', html)
        assert links, url
        assert all('rel="nofollow"' in link for link in links), (url, links)


def test_favicon_ico_is_served(client):
    response = client.get("/favicon.ico")
    assert response.status_code == 200 and response["Content-Type"] == "image/x-icon"
    assert response.content[:4] == b"\x00\x00\x01\x00"  # заголовок .ico
    html = client.get("/").content.decode()
    assert 'sizes="192x192"' in html


# --- заголовок и описание -----------------------------------------------------------------------------------

def test_long_title_drops_site_name_short_keeps_it(client):
    assert seo_title("Короткий заголовок — TutFlorida") == "Короткий заголовок — TutFlorida"
    long = "Очень длинный заголовок новости про ураган, эвакуацию и закрытые школы в округах штата"
    assert seo_title(f"{long} — TutFlorida") == long
    assert seo_title("Новости в Тампе — TutFlorida", page=3) == "Новости в Тампе — страница 3 — TutFlorida"
    assert seo_title("Без названия сайта", page=2) == "Без названия сайта — страница 2"
    # длина считается по видимым знакам, а не по &quot; и &amp;
    escaped = "«Ураган» &amp; &quot;шторм&quot;: что закрыто во Флориде сегодня — TutFlorida"
    assert len(escaped) > TITLE_MAX and seo_title(escaped) == escaped

    # у новостей и гайдов названия сайта в заголовке нет никогда — и у длинных, и у коротких
    short = article("Короткий заголовок")
    assert head(client, short.get_absolute_url())["title"] == "Короткий заголовок"
    wordy = article("В округах Хиллсборо и Пинеллас закрывают школы из-за урагана: что нужно знать родителям")
    assert head(client, wordy.get_absolute_url())["title"] == wordy.title
    assert head(client, "/")["title"].endswith("— TutFlorida")


def test_guide_title_has_no_site_name(client):
    from guides.models import Guide

    guide = Guide.objects.create(title="Права работника во Флориде", slug="test-guide-title", teaser="Анонс",
                                 body="Текст. " * 300, status=Guide.Status.PUBLISHED, published_at=timezone.now(),
                                 human_reviewed=True)
    url = guide.get_absolute_url()
    assert head(client, url)["title"] == "Права работника во Флориде"
    assert "TutFlorida" not in head(client, f"/uk{url}")["title"]


def test_statewide_region_has_its_own_title_and_h1(client):
    """«Новости во Флориде сегодня на русском» спорило с главной («Новости Флориды сегодня на русском»)."""
    article("Закон для всего штата", region="florida", topic="laws")
    page = head(client, "/region/florida/")
    assert page["title"] == "Новости штата: события по всей Флориде — TutFlorida"
    assert ">Новости штата: события по всей Флориде</h1>" in page["html"]
    assert page["title"] != head(client, "/")["title"]
    assert head(client, "/region/tampa/")["title"] == "Новости в Тампе сегодня на русском — TutFlorida"
    uk = head(client, "/uk/region/florida/")
    assert uk["title"] == "Новини штату: події по всій Флориді — TutFlorida"
    assert ">Новини штату: події по всій Флориді</h1>" in uk["html"]


def test_description_is_one_line_and_not_endless(client):
    assert seo_description("Первая строка.\n\nВторая   строка.") == "Первая строка. Вторая строка."
    cut = seo_description("слово " * 100)
    assert len(cut) <= 155 and cut.endswith("слово…")  # по границе слова, с многоточием — не длиннее 155
    assert seo_description("я" * 155) == "я" * 155  # ровно 155 — не трогаем
    long_teaser = ("Компания согласилась выплатить $350 млн и усилить защиту подростков. " * 4).strip()
    item = article("Заметка с длинным анонсом")
    Article.objects.filter(pk=item.pk).update(teaser=long_teaser)
    shown = head(client, item.get_absolute_url())["description"]
    assert len(shown) <= 155 and shown.endswith("…") and long_teaser.startswith(shown[:-1])
    assert len(head(client, "/")["description"]) <= 155 and not head(client, "/")["description"].endswith("…")
    assert seo_description("Текст &quot;в кавычках&quot;") == "Текст &quot;в кавычках&quot;"
    item = article("Заметка с переносами")
    Article.objects.filter(pk=item.pk).update(teaser="Первая строка анонса.\n\nВторая строка анонса.")
    assert head(client, item.get_absolute_url())["description"] == "Первая строка анонса. Вторая строка анонса."


def test_region_description_is_not_a_stub(client):
    article("Шторм идёт на Тампу")
    tampa = head(client, "/region/tampa/")["description"]
    assert tampa.startswith(Region.objects.get(slug="tampa").description.rstrip(" ."))
    assert "со ссылкой на первоисточник" in tampa and 100 < len(tampa) <= 155
    miami = head(client, "/region/miami/")["description"]  # длинное описание — короткий перечень, без обрыва
    assert miami.endswith("со ссылкой на первоисточник.") and len(miami) <= 155
    state = head(client, "/region/florida/")["description"]
    assert "со ссылкой на первоисточник" in state and "ЧП" not in state


def test_ukrainian_topic_description_names_the_language(client):
    article("Шторм идёт на Тампу")
    description = head(client, "/uk/topic/laws/")["description"]
    assert "українською" in description and "мовою," not in description


# --- разметка -----------------------------------------------------------------------------------------------

def jsonld(html: str) -> dict:
    return {d["@type"]: d for d in map(json.loads, re.findall(
        r'<script type="application/ld\+json">(.*?)</script>', html, re.S))}


def test_statewide_article_location_is_florida(client):
    statewide = article("Закон для всего штата", region="florida", topic="laws")
    local = article("Новость Тампы")
    assert jsonld(client.get(statewide.get_absolute_url()).content.decode())["NewsArticle"]["contentLocation"] == {
        "@type": "Place", "name": "Florida"}
    assert jsonld(client.get(local.get_absolute_url()).content.decode())["NewsArticle"]["contentLocation"][
        "name"] == "Тампа, Florida"


def test_organization_markup_names_social_profiles(client, settings):
    article("Главная новость")
    settings.TELEGRAM_CHANNEL_URL = "https://t.me/tutflorida"
    settings.FACEBOOK_PAGE_ID = "1413784355153517"
    org = jsonld(client.get("/").content.decode())["NewsMediaOrganization"]
    assert org["sameAs"] == ["https://t.me/tutflorida", "https://www.facebook.com/1413784355153517"]
    assert org["knowsLanguage"] == ["ru", "uk"] and org["areaServed"]["name"] == "Florida"
    assert org["contactPoint"]["email"]


# --- перелинковка -------------------------------------------------------------------------------------------

def test_related_articles_prefer_substantial_ones(client):
    main = article("Главная заметка", minutes=30)
    for n in range(5):
        article(f"Короткий пересказ {n}", body=SHORT, minutes=n)  # свежее, но закрыты noindex
    for n in range(2):
        article(f"Полноценная заметка {n}", minutes=60 + n)
    html = client.get(main.get_absolute_url()).content.decode()
    related = re.search(r'<div class="related">(.*?)</div>\s*</section>', html, re.S).group(1)
    titles = re.findall(r'class="tile__title"><a [^>]*>\s*([^<]+)</a>', related)
    assert titles[:2] == ["Полноценная заметка 0", "Полноценная заметка 1"]
    assert len(titles) == 4  # колонка не пустеет: добираем свежими короткими


# --- баннер: место под картинку --------------------------------------------------------------------------------

def test_banner_image_has_dimensions(client, settings, tmp_path):
    from django.core.files.base import ContentFile
    from PIL import Image

    from ads.models import AdBanner, image_dimensions

    settings.MEDIA_ROOT = tmp_path
    image_dimensions.cache_clear()
    buffer = tmp_path / "banner.png"
    Image.new("RGB", (640, 200), "white").save(buffer)
    banner = AdBanner(advertiser="Цветы", slot=AdBanner.Slot.SIDEBAR, url="https://flowers.example/")
    banner.image.save("banner.png", ContentFile(buffer.read_bytes()), save=True)
    assert banner.image_size == (640, 200)
    html = client.get("/topic/weather/").content.decode()
    assert re.search(r'<img src="[^"]*banner[^"]*"[^>]* width="640" height="200"', html)
    image_dimensions.cache_clear()


# --- листание ------------------------------------------------------------------------------------------------

def test_pager_links_keep_filters_and_first_page_has_clean_address(client):
    for n in range(45):
        article(f"Погода {n}", minutes=n)
    second = client.get("/region/tampa/?page=2").content.decode()
    pager = re.search(r'<nav class="pager".*?</nav>', second, re.S).group(0)
    # «Новее» со второй страницы ведёт на /region/tampa/, а не на её двойника /region/tampa/?page=1
    assert 'href="/region/tampa/" rel="prev"' in pager and 'href="/region/tampa/?page=3" rel="next"' in pager
    # на ленте «тема в регионе» листание раньше теряло фильтр и уводило на вторую страницу главной
    filtered = client.get("/?region=tampa&topic=weather").content.decode()
    pager = re.search(r'<nav class="pager".*?</nav>', filtered, re.S).group(0)
    assert 'href="/?region=tampa&amp;topic=weather&amp;page=2" rel="next"' in pager
    second = head(client, "/?region=tampa&topic=weather&page=2&utm_source=tg")
    assert second["canonical"] == second["og_url"] == "http://localhost:8000/?region=tampa&topic=weather&page=2"
    assert second["hreflang"] == {}  # фильтр закрыт noindex — пары на другом языке не объявляем


def test_ukrainian_tag_page_without_translation_is_noindex(client):
    plain, translated = Tag.objects.create(name="без перевода"), Tag.objects.create(name="школы", name_uk="школи")
    for n in range(3):
        item = article(f"Подробно {n}", minutes=n)
        item.tags.add(plain, translated)
    plain_url, translated_url = plain.get_absolute_url(), translated.get_absolute_url()  # пока язык — русский
    assert set(head(client, plain_url)["hreflang"]) == {"ru", "x-default"}
    assert head(client, f"/uk{plain_url}")["robots"] == "noindex, follow"
    page = head(client, f"/uk{translated_url}")
    assert page["robots"].startswith("index, follow") and set(page["hreflang"]) == {"ru", "uk", "x-default"}
    locs = sitemap_locs(client)
    assert f"http://localhost:8000/uk{translated_url}" in locs
    assert f"http://localhost:8000/uk{plain_url}" not in locs


def test_russian_only_page_is_linked_by_its_russian_address_from_ukrainian_pages(client, monkeypatch):
    from kids import seo

    monkeypatch.setattr(seo, "ESA_PAGE_VERIFIED", True)
    html = client.get("/uk/deti/").content.decode()
    assert 'href="/deti/stipendii-pep-fes/" hreflang="ru"' in html
    assert "/uk/deti/stipendii-pep-fes/" not in html  # такого адреса нет: 404
    assert client.get("/deti/stipendii-pep-fes/").status_code == 200


def test_translation_identical_to_the_original_is_not_a_translation(client):
    """Сбой переводчика: в украинских полях тот же русский текст. Страница /uk/ — копия русской: noindex."""
    copied = article("Заметка без настоящего перевода", title_uk="Заметка без настоящего перевода",
                     teaser_uk="Анонс", body_uk=LONG)
    real = article("Заметка с переводом", title_uk="Нотатка з перекладом", teaser_uk="Анонс",
                   body_uk=LONG.replace("слово", "слово-українською"), minutes=1)
    copied_url, real_url = copied.get_absolute_url(), real.get_absolute_url()
    assert not copied.has_uk and real.has_uk
    assert set(head(client, copied_url)["hreflang"]) == {"ru", "x-default"}
    assert head(client, f"/uk{copied_url}")["robots"] == "noindex, follow"
    assert head(client, f"/uk{real_url}")["robots"].startswith("index, follow")
    locs = sitemap_locs(client)
    assert f"http://localhost:8000/uk{real_url}" in locs and f"http://localhost:8000/uk{copied_url}" not in locs
    # в лентах тексты не загружены (defer) — проверка не должна тянуть их по запросу на заметку
    card = Article.objects.defer("body", "body_uk").get(pk=copied.pk)
    assert card.has_uk and not {"body", "body_uk"} - card.get_deferred_fields()


# --- e-mail и защита Cloudflare --------------------------------------------------------------------------------

def test_whole_page_is_shielded_from_cloudflare_email_obfuscation(client):
    """Cloudflare (Email Obfuscation) подменяет адреса почты ссылкой /cdn-cgi/l/email-protection, которая отдаёт
    404. Внутри <!--email_off--> он адрес не трогает. Обёртка одна, на всё содержимое страницы: так закрыты и
    ссылки mailto: в шаблонах, и адреса, написанные прямо в текстах из базы (гайды, новости, карточки)."""
    item = article("Заметка с почтой в тексте")
    Article.objects.filter(pk=item.pk).update(body=f"Жалобы принимают по адресу help@agency.example. {LONG}")
    for url in ("/", item.get_absolute_url(), f"/uk{item.get_absolute_url()}", "/about/", "/guides/"):
        html = client.get(url).content.decode()
        assert html.count("<!--email_off-->") == 1 and html.count("<!--/email_off-->") == 1, url
        opened, closed = html.index("<!--email_off-->"), html.index("<!--/email_off-->")
        assert html.index("<body") < opened < html.index("<header") and html.index("</footer>") < closed, url
        emails = [m.start() for m in re.finditer(r"[\w.+-]+@[\w-]+\.[\w.]+", html[html.index("<body"):])]
        assert emails and all(opened < html.index("<body") + pos < closed for pos in emails), url
        assert "email-protection" not in html


def test_templates_do_not_add_their_own_email_shield():
    """Свой <!--email_off--> в шаблоне оказался бы внутри общего, и его закрывающий комментарий снова включил бы
    подмену до конца страницы. Обёртка живёт только в base.html."""
    from pathlib import Path

    from django.conf import settings

    templates = Path(settings.BASE_DIR) / "templates"
    for path in templates.rglob("*.html"):
        text = path.read_text(encoding="utf-8")
        if path == templates / "base.html":
            assert text.count("<!--email_off-->") == 1 and text.count("<!--/email_off-->") == 1
        else:
            assert "email_off" not in text, f"{path.relative_to(templates)}: обёртка уже есть в base.html"


def test_footer_email_is_a_plain_mailto_link(client):
    html = client.get("/").content.decode()
    footer = html[html.index('<footer class="footer">'):]
    assert re.search(r'<a href="mailto:([^"]+)">\1</a>', footer)


# --- разметка по аудиту Ahrefs 27.12.2026 ------------------------------------------------------------------------

def all_jsonld(html: str) -> list[dict]:
    return [json.loads(m) for m in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)]


def test_listing_without_address_is_an_organization(client):
    """LocalBusiness и его подтипы Google принимает только с адресом; без адреса запись — Organization."""
    from directory.models import Category, Listing

    category = Category.objects.create(slug="test-markup", name="Тест", kind=Category.Kind.BUSINESS,
                                       schema_type="Dentist")
    Listing.objects.create(category=category, name="С адресом", address="1 Main St, Orlando, FL 32801", city="Орландо")
    nomad = Listing.objects.create(category=category, name="Без адреса", city="Майами")
    Listing.objects.create(category=category, name="Третья", address="2 Main St, Tampa, FL 33602", city="Тампа")
    items = {i["item"]["name"]: i["item"] for i in jsonld(client.get("/links/test-markup/").content.decode())[
        "ItemList"]["itemListElement"]}
    assert items["С адресом"]["@type"] == "Dentist"
    assert items["С адресом"]["address"]["streetAddress"] == "1 Main St, Orlando, FL 32801"
    assert items["С адресом"]["address"]["addressLocality"] == "Орландо"
    assert items["Без адреса"]["@type"] == "Organization" and "streetAddress" not in items["Без адреса"]["address"]
    card = jsonld(client.get(nomad.get_absolute_url()).content.decode())
    assert "Organization" in card and "Dentist" not in card


def test_movie_markup_has_poster_and_no_incomplete_trailer(client):
    from cinema.seo import itemlist_jsonld

    from .test_cinema import make_film

    with_poster = make_film(poster_url="https://upload.wikimedia.org/poster.jpg",
                            trailer_url="https://www.youtube.com/embed/abc123")
    bare = make_film(title="Без постера", original="No Poster")
    first, second = (row["item"] for row in itemlist_jsonld("Кино", [with_poster, bare])["itemListElement"])
    assert first["@type"] == "Movie" and first["image"] == "https://upload.wikimedia.org/poster.jpg"
    assert "image" not in second
    # VideoObject без thumbnailUrl и uploadDate — ошибка в отчёте Google; даты загрузки трейлера в базе нет
    assert "trailer" not in first and "trailer" not in second


def test_state_markup_has_no_address_country(client):
    """У типа State нет свойства addressCountry: страна указывается через containedInPlace."""
    from guides.models import Guide

    guide = Guide.objects.create(title="Гайд о правах", slug="test-state-markup", teaser="Анонс", body="Текст. " * 300,
                                 status=Guide.Status.PUBLISHED, published_at=timezone.now(), human_reviewed=True)
    article("Главная новость")
    coverage = jsonld(client.get(guide.get_absolute_url()).content.decode())["Article"]["spatialCoverage"]
    served = jsonld(client.get("/").content.decode())["NewsMediaOrganization"]["areaServed"]
    for place in (coverage, served):
        assert place == {"@type": "State", "name": "Florida",
                         "containedInPlace": {"@type": "Country", "name": "United States"}}


def test_hub_pages_have_collection_markup_with_date(client):
    from guides.models import Guide

    revised = timezone.now() - timedelta(days=2)
    # гайд из стартового набора (черновик) публикуем и «правим» позавчера
    assert Guide.objects.filter(slug="podgotovka-k-uraganu").update(
        status=Guide.Status.PUBLISHED, published_at=revised - timedelta(days=30), revised_at=revised,
        human_reviewed=True) == 1
    for url in ("/uragany/", "/immigraciya/", "/pereezd/", "/uk/uragany/"):
        html = client.get(url).content.decode()
        page = jsonld(html)["CollectionPage"]
        title = re.search(r"<title>([^<]*)</title>", html).group(1).removesuffix(" — TutFlorida")
        assert page["name"] == title and len(page["description"]) > 80, url
        assert "BreadcrumbList" in jsonld(html)
        if "uragany" in url:  # дата — последняя правка гайда хаба или проверка его данных, что позже
            assert page["dateModified"] >= f"{timezone.localtime(revised):%Y-%m-%d}"
            assert [i["name"] for i in page["mainEntity"]["itemListElement"]]


# --- мелочи из аудита: архив новостей, адреса без названия, фото автора ----------------------------------------

def test_news_archive_lists_everything_and_paginates(client):
    for n in range(25):
        article(f"Новость {n}", minutes=n)
    article("Заметка о бизнесе", topic="business", minutes=30)  # в общей ленте главной её нет, в архиве есть
    first = head(client, "/news/")
    assert first["robots"].startswith("index, follow") and first["canonical"] == "http://localhost:8000/news/"
    assert first["title"] == "Все новости Флориды на русском: архив — TutFlorida"
    assert ">Все новости</h1>" in first["html"] and "Новость 0" in first["html"]
    assert set(first["hreflang"]) == {"ru", "uk", "x-default"}
    assert {"BreadcrumbList", "CollectionPage"} <= set(jsonld(first["html"]))
    second = head(client, "/news/?page=2")
    assert second["robots"] == "noindex, follow" and "страница 2" in second["title"]
    assert "Заметка о бизнесе" in second["html"]
    uk = head(client, "/uk/news/")
    assert uk["title"] == "Усі новини Флориди українською: архів — TutFlorida"
    assert "http://localhost:8000/news/" in sitemap_locs(client)
    assert 'href="/news/"' in client.get("/guides/").content.decode()  # ссылка в подвале каждой страницы


def test_section_addresses_without_a_name_redirect_home(client):
    for path in ("/tag/", "/topic/", "/region/", "/author/"):
        response = client.get(path)
        assert response.status_code == 301 and response["Location"] == "/", path
    for path in ("/uk/tag/", "/uk/topic/", "/uk/region/", "/uk/author/"):
        response = client.get(path)
        assert response.status_code == 301 and response["Location"] == "/uk/", path


def test_missing_author_photo_falls_back_to_placeholder(client, settings, tmp_path):
    from django.core.files.base import ContentFile

    settings.MEDIA_ROOT = tmp_path
    author = Author.objects.create(name="Автор с фото", slug="s-foto", bio="О себе.", is_active=True)
    author.photo.save("portrait.png", ContentFile(b"\x89PNG\r\n"), save=True)
    url = author.get_absolute_url()
    html = client.get(url).content.decode()
    assert author.photo_url and f'src="{author.photo.url}"' in html
    assert jsonld(html)["Person"]["image"].endswith(author.photo.url)

    (tmp_path / author.photo.name).unlink()  # запись в базе осталась, файла на диске нет
    author = Author.objects.get(pk=author.pk)
    assert author.photo and author.photo_url == ""
    for page in (url, "/about/"):
        html = client.get(page).content.decode()
        assert "/static/img/author.svg" in html and author.photo.url not in html, page
    assert "image" not in jsonld(client.get(url).content.decode())["Person"]


def test_local_business_markup_needs_a_street_address_in_every_catalog():
    """«Детям», «Где поесть», «Живая музыка»: то же правило, что в справочнике, — LocalBusiness и его подтипы
    только с адресом (улица и дом); где известен один город — тип без требований к адресу."""
    from food import seo as food_seo
    from kids import seo as kids_seo
    from livemusic import seo as music_seo

    from .test_food import make as make_restaurant
    from .test_kids import make as make_club
    from .test_livemusic import make as make_venue

    club = kids_seo.club_schema(make_club("Шахматы с адресом", address="1 Main St, Orlando, FL 32801"))
    roaming = kids_seo.club_schema(make_club("Шахматы без адреса"))
    assert club["@type"] == ["EducationalOrganization", "LocalBusiness"] and club["address"]["streetAddress"]
    assert roaming["@type"] == ["EducationalOrganization"] and "streetAddress" not in roaming["address"]

    cafe = food_seo.restaurant_schema(make_restaurant("Кафе с адресом", address="2 Main St, Orlando, FL 32801"))
    popup = food_seo.restaurant_schema(make_restaurant("Кафе без адреса", price="2"))
    assert cafe["@type"] != "Organization" and cafe["address"]["streetAddress"]
    assert popup["@type"] == "Organization" and popup["address"]["addressLocality"]
    # свойства ресторана и места у Organization не выводим: валидатор считает их ошибкой
    assert not {"servesCuisine", "priceRange", "geo"} & set(popup)

    bar = music_seo.venue_schema(make_venue("Бар с адресом", address="3 Main St, Orlando, FL 32801"))
    nomad = music_seo.venue_schema(make_venue("Бар без адреса"))
    assert bar["@type"] != "Organization" and nomad["@type"] == "Organization" and "geo" not in nomad
