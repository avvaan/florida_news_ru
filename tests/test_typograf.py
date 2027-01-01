"""Типографика при выводе (core/typograf.py, фильтр nbsp_ru): предлоги и короткие слова не висят в конце строки.

Неразрывный пробел — только в видимом тексте. В <title>, meta, alt/title и JSON-LD — обычные пробелы,
тексты в базе не меняются, экранирование HTML сохраняется.
"""

import json
import re
from datetime import timedelta

import pytest
from django.template import Context, Template
from django.utils import timezone, translation
from django.utils.html import escape
from django.utils.safestring import mark_safe

from core.typograf import NBSP, typograf_html, typograf_text
from news.models import Article, ArticleSource, Region, Topic

def nb(text: str) -> str:
    """«в·Майами» → «в\u00a0Майами»: так ожидания в тестах читаются глазами."""
    return text.replace("·", NBSP)


# --- русский текст ------------------------------------------------------------------------------------

@pytest.mark.parametrize("source, expected", [
    # предлоги и союзы, в том числе цепочкой и с большой буквы
    ("В Майами и в Тампе закрыли школы", "В·Майами и·в·Тампе закрыли школы"),
    ("Из-за урагана рейсы перенесли на завтра", "Из-за·урагана рейсы перенесли на·завтра"),
    ("Налог с продаж для семей без детей", "Налог с·продаж для·семей без·детей"),
    ("Новости о погоде, но не о политике", "Новости о·погоде, но·не·о·политике"),
    ("Что делать, как подать заявку через сайт", "Что·делать, как·подать заявку через·сайт"),
    # частицы не начинают строку: пробел перед ними
    ("Он же сказал, что если бы не дождь", "Он·же сказал, что·если·бы не·дождь"),
    ("Знают ли об этом жильцы", "Знают·ли об·этом жильцы"),
    # число и единица, знак и число, разряды
    ("Пробка 10 км, рост на 5 %", "Пробка 10·км, рост на·5·%"),
    ("Штраф $ 100, взнос № 5", "Штраф $·100, взнос №·5"),
    ("Бюджет 25 000 долларов", "Бюджет 25·000·долларов"),
    ("С 15 января за 3 часа", "С·15·января за·3·часа"),
    ("До 2026 г. было 150 млн", "До·2026·г. было 150·млн"),
    # инициалы, сокращения
    ("Мэр А. С. Петров и Петров А. С.", "Мэр А.·С.·Петров и·Петров·А.·С."),
    ("Письмо подписал Петров А. С. вчера", "Письмо подписал Петров·А.·С. вчера"),
    ("Парки, музеи и т. д.", "Парки, музеи и·т.·д."),
    ("Офис в г. Майами, ул. Коллинз", "Офис в·г.·Майами, ул.·Коллинз"),
    # тире не начинает строку
    ("Майами — самый дорогой город", "Майами·— самый дорогой город"),
    ("Цены 5 – 10 долларов", "Цены 5·– 10·долларов"),
])
def test_russian_rules(source, expected):
    assert typograf_text(source, "ru") == nb(expected)


@pytest.mark.parametrize("source, expected", [
    ("Вода пришла", "Вода пришла"),                 # «в» — начало слова, а не предлог
    ("Наука и техника", "Наука и·техника"),         # «на» внутри слова не трогаем
    ("Кто-то пришёл", "Кто-то пришёл"),             # «то» после дефиса — часть слова
    ("Слово в конце в", "Слово в·конце в"),         # в самом конце строки заменять нечего
])
def test_words_containing_short_words_are_not_touched(source, expected):
    assert typograf_text(source, "ru") == nb(expected)


def test_only_plain_spaces_change():
    """Меняются только пробелы U+0020 — ни одной буквы, ни одного знака сверх этого."""
    text = "Пишите на info@tutflorida.com или на https://tutflorida.com/v-na-i/?a=1&b=2 — ответим в течение 2 дней."
    out = typograf_text(text, "ru")
    assert out.replace(NBSP, " ") == text
    assert "info@tutflorida.com" in out and "https://tutflorida.com/v-na-i/?a=1&b=2" in out
    assert nb("на·info@") in out and nb("на·https://") in out


def test_text_without_spaces_is_returned_as_is():
    assert typograf_text("Майами", "ru") == "Майами"
    assert typograf_html("", "ru") == ""


# --- украинский текст --------------------------------------------------------------------------------

@pytest.mark.parametrize("source, expected", [
    ("У Маямі та в Тампі закрили школи", "У·Маямі та·в·Тампі закрили школи"),
    ("Ціни з 1 січня зростуть на 5 %", "Ціни з·1·січня зростуть на·5·%"),
    ("Школи і садки, й лікарні", "Школи і·садки, й·лікарні"),
    ("Що робити, як подати заяву через сайт", "Що·робити, як·подати заяву через·сайт"),
    ("Від Маямі до Орландо по шосе під дощем", "Від·Маямі до·Орландо по·шосе під·дощем"),
    ("Він же сказав, що не всі", "Він·же сказав, що·не·всі"),
    ("Мер м. Маямі — А. С. Петров", "Мер м.·Маямі·— А.·С.·Петров"),
])
def test_ukrainian_rules(source, expected):
    assert typograf_text(source, "uk") == nb(expected)


def test_each_language_has_its_own_list():
    # «з», «та», «від» — украинские слова: в русских правилах их нет, «и», «с», «к» — наоборот
    assert typograf_text("та з від", "ru") == "та з від"
    assert typograf_text("Кот и с к нам", "uk") == "Кот и с к нам"
    assert typograf_text("Кот и с к нам", "ru") == nb("Кот и·с·к·нам")


def test_language_follows_the_page():
    with translation.override("uk"):
        assert typograf_text("Школи і садки") == nb("Школи і·садки")
        # на /uk/ без перевода показан русский текст — для него русские правила
        assert typograf_text("Школы и сады, съезд") == nb("Школы и·сады, съезд")
    with translation.override("ru"):
        assert typograf_text("Школы и сады") == nb("Школы и·сады")


# --- HTML: разметка, экранирование, XSS --------------------------------------------------------------

def render(template: str, **context) -> str:
    return Template("{% load news_extras %}" + template).render(Context(context))


def test_filter_escapes_plain_text_and_adds_no_markup():
    evil = '<script>alert("в дом")</script> <img src=x onerror=alert(1)> и "кавычки" & амперсанд'
    out = render("{{ text|nbsp_ru }}", text=evil)
    assert "<script" not in out and "<img" not in out
    assert "&lt;script&gt;" in out and "&amp; амперсанд" in out and "&quot;кавычки&quot;" in out
    assert out.replace(NBSP, " ") == escape(evil)  # ровно экранированный текст, только пробелы другие
    assert nb("и·&quot;кавычки&quot;") in out


def test_filter_respects_autoescape_off():
    out = render("{% autoescape off %}{{ text|nbsp_ru }}{% endautoescape %}", text="<b>в доме</b>")
    assert out == nb("<b>в·доме</b>")


def test_filter_keeps_empty_values():
    assert render("[{{ text|nbsp_ru }}]", text="") == "[]"


def test_html_tags_attributes_and_code_untouched():
    html = mark_safe(
        'Читайте на <a href="https://example.com/v na" title="в доме и в саду">сайте в Майами</a> '
        'и <code>x = в + и</code> в <strong>доме</strong><pre>а в б</pre> и в конце'
    )
    out = render("{{ html|nbsp_ru }}", html=html)
    assert out.replace(NBSP, " ") == str(html)
    assert '<a href="https://example.com/v na" title="в доме и в саду">' in out  # атрибуты как были
    assert "<code>x = в + и</code>" in out and "<pre>а в б</pre>" in out       # код не трогаем
    assert nb("сайте в·Майами") in out
    assert nb("Читайте на·<a ") in out and nb("в·<strong>доме") in out         # предлог перед ссылкой
    assert nb("и·в·конце") in out


def test_script_and_comments_untouched():
    html = '<script type="application/ld+json">{"name": "В Майами и в Тампе"}</script><!-- в доме --> в доме'
    out = typograf_html(html, "ru")
    assert out == html.replace("--> в доме", nb("--> в·доме"))


def test_guide_markup_links_survive():
    from guides.markup import parse

    block = parse("Подробнее на [сайте штата](https://www.flhsmv.gov/a-i-v/) и в **офисе** до 5 км.")[0]
    out = render("{{ text|nbsp_ru }}", text=block.text)
    assert out.replace(NBSP, " ") == str(block.text)  # тег и ссылка как были
    assert '<a href="https://www.flhsmv.gov/a-i-v/" target="_blank" rel="noopener nofollow">' in out
    assert nb("на·<a ") in out and nb("и·в·<strong>офисе</strong>") in out and nb("до·5·км") in out


# --- страницы: видимый текст с nbsp, head и JSON-LD — с обычными пробелами ---------------------------

HEAD_PARTS = (
    re.compile(r"<title>(.*?)</title>", re.S),
    re.compile(r'<meta[^>]+content="([^"]*)"'),
    re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S),
    re.compile(r'\salt="([^"]*)"'),
    re.compile(r'\stitle="([^"]*)"'),
)


def assert_machine_text_plain(html: str):
    for pattern in HEAD_PARTS:
        for value in pattern.findall(html):
            assert NBSP not in value and "&nbsp;" not in value, (pattern.pattern, value[:200])


def jsonld(html: str, kind: str) -> dict:
    for raw in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S):
        data = json.loads(raw)
        if data.get("@type") == kind:
            return data
    raise AssertionError(f"нет JSON-LD {kind}")


@pytest.fixture
def article(db):
    a = Article.objects.create(
        title="Из Майами в Орландо и в Тампу: что изменится с 1 января",
        teaser="Налог с продаж и штраф $ 100 — что это значит для семей",
        body=("В Майами и в Тампе из-за урагана закрыли школы.\n\n## Что это значит для вас\n\n"
              "Если вы живёте в зоне эвакуации, проверьте сайт округа до 5 км от берега."),
        for_you="- Проверьте зону эвакуации на сайте округа\n- Запаситесь водой на 3 дня",
        title_uk="З Маямі до Орландо і в Тампу: що зміниться з 1 січня",
        teaser_uk="Податок з продажу та штраф $ 100 — що це означає для сімей",
        body_uk=("У Маямі та в Тампі через ураган закрили школи.\n\n## Що це означає для вас\n\n"
                 "Якщо ви живете в зоні евакуації, перевірте сайт округу до 5 км від берега."),
        region=Region.objects.get(slug="miami"), topic=Topic.objects.get(slug="money"),
        status=Article.Status.PUBLISHED, published_at=timezone.now(), keep_indexed=True,
    )
    ArticleSource.objects.create(article=a, name="Miami Herald", url="https://www.miamiherald.com/x")
    return a


def test_article_page_visible_text_gets_nbsp(client, article):
    html = client.get(article.get_absolute_url()).content.decode()
    h1 = re.search(r'<h1 class="story__title">(.*?)</h1>', html, re.S)[1]
    assert h1 == nb("Из·Майами в·Орландо и·в·Тампу: что·изменится с·1·января")
    assert nb('<p class="story__lede">Налог с·продаж и·штраф $·100·— что·это значит для·семей</p>') in html
    assert nb("<p>В·Майами и·в·Тампе из-за·урагана закрыли школы.</p>") in html
    assert nb("<h2>Что·это значит для·вас</h2>") in html
    assert nb("до·5·км от·берега") in html
    assert nb("<li>Запаситесь водой на·3·дня</li>") in html  # «Коротко о главном»


def test_article_head_meta_and_jsonld_keep_plain_spaces(client, article):
    html = client.get(article.get_absolute_url()).content.decode()
    assert_machine_text_plain(html)
    assert "<title>Из Майами в Орландо и в Тампу" in html
    assert f'<meta property="og:title" content="{escape(article.title)}">' in html
    data = jsonld(html, "NewsArticle")
    assert data["headline"] == article.title and data["description"] == article.teaser
    # в базе текст не изменился
    article.refresh_from_db()
    assert NBSP not in article.title + article.teaser + article.body + article.for_you


def test_ukrainian_article_uses_ukrainian_list(client, article):
    html = client.get(f"/uk{article.get_absolute_url()}").content.decode()
    h1 = re.search(r'<h1 class="story__title">(.*?)</h1>', html, re.S)[1]
    assert h1 == nb("З·Маямі до·Орландо і·в·Тампу: що·зміниться з·1·січня")
    assert nb("<p>У·Маямі та·в·Тампі через·ураган закрили школи.</p>") in html
    assert nb("<h2>Що·це означає для·вас</h2>") in html
    assert_machine_text_plain(html)
    assert jsonld(html, "NewsArticle")["headline"] == article.title_uk


def test_feed_cards_get_nbsp_but_alt_and_meta_do_not(client, article):
    html = client.get("/").content.decode()
    assert nb("Из·Майами в·Орландо и·в·Тампу") in html
    assert_machine_text_plain(html)


def test_guide_page(client, db):
    from guides.models import Guide

    guide = Guide.objects.create(
        slug="typograf-guide", title="Как получить права во Флориде", teaser="Что нужно и как записаться",
        body=("## Что это значит для вас\n\nЗапишитесь на [сайте штата](https://www.flhsmv.gov/) и в **офисе** "
              "за 2 недели.\n\n- Паспорт и грин-карта\n- Справка с адресом\n\n> **Важно.** Без записи не примут."),
        status=Guide.Status.PUBLISHED, published_at=timezone.now(), human_reviewed=True,
    )
    html = client.get(guide.get_absolute_url()).content.decode()
    assert nb('<h1 class="story__title">Как·получить права во·Флориде</h1>') in html
    assert nb("Запишитесь на·<a href=\"https://www.flhsmv.gov/\"") in html
    assert nb("и·в·<strong>офисе</strong> за·2·недели.") in html
    assert nb("<li>Паспорт и·грин-карта</li>") in html
    assert nb("Без·записи не·примут.") in html
    assert_machine_text_plain(html)


def test_event_page(client, db):
    from events.models import Event

    event = Event.objects.create(
        title="Концерт в парке и на пляже", slug="typograf-event",
        description="Вход с 18 часов.\nДети до 5 лет — бесплатно. " + "Играет оркестр. " * 40,
        starts_on=timezone.localdate() + timedelta(days=5), venue="Bayfront Park", city="Майами",
        region=Region.objects.get(slug="miami"), organizer="Город", contact_name="x",
        contact_email="x@example.com", status=Event.Status.APPROVED, moderated_at=timezone.now(),
    )
    html = client.get(event.get_absolute_url()).content.decode()
    assert nb('<h1 class="story__title">Концерт в·парке и·на·пляже</h1>') in html
    assert nb("Вход с·18·часов.<br>Дети до·5·лет·— бесплатно.") in html
    assert_machine_text_plain(html)
    assert jsonld(html, "Event")["name"] == event.title
