"""Сбор ресторанов (food_collect): публикуются только подтверждённые на сайте самого ресторана; постраничный вывод.

Поиск, сайты и ИИ подменены: тесты не ходят в сеть и ничего не тратят.
"""

from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command

from food import collector, models
from food.collector import SiteFacts
from food.models import Restaurant
from livemusic.collector import BotError
from livemusic.models import City
from pipeline.models import AICall

pytestmark = pytest.mark.django_db
TODAY = date(2026, 12, 4)

SEARCH = {
    "Miami": [
        {"name": "Casa Test", "city": "Miami, FL", "website": "https://casatest.example.com/", "address": "1 Test St"},
        {"name": "Only OpenTable", "city": "Miami", "website": "https://www.opentable.com/r/x"},
        {"name": "No Site", "city": "Miami"},
        {"name": "Far Away", "city": "Atlanta", "website": "https://far.example.com/"},
        {"name": "Closed Place", "city": "Miami", "website": "https://closed.example.com/"},
        {"name": "Wrong Name", "city": "Miami", "website": "https://wrong.example.com/"},
        {"name": "Blocked Site", "city": "Miami", "website": "https://blocked.example.com/"},
    ],
}
PAGES = {
    "https://casatest.example.com/": "Casa Test — Cuban kitchen. Brunch Sat–Sun 10–3. Kids menu. Ropa vieja $22.",
    "https://closed.example.com/": "Closed Place has permanently closed. Thank you for 20 years.",
    "https://wrong.example.com/": "Totally Different Bistro — welcome!",
}
FACTS = {
    "Casa Test": SiteFacts(is_restaurant=True, name_on_page="Casa Test", cuisine="latinskaya", price="2",
                           hours="сб–вс 10:00–15:00", occasions=["zavtrak", "s-detmi"],
                           description="Кубинская кухня: ропа вьеха и другие классические блюда. По выходным — бранч, "
                                       "есть детское меню, так что удобно прийти семьёй."),
    "Closed Place": SiteFacts(is_restaurant=True, still_open=False, name_on_page="Closed Place",
                              description="x" * 80),
    "Wrong Name": SiteFacts(is_restaurant=True, name_on_page="Totally Different Bistro", description="x" * 80),
}


@pytest.fixture(autouse=True)
def fakes(monkeypatch, settings):
    monkeypatch.setattr(models, "today", lambda: TODAY)
    queries = []

    def fake_search(query):
        queries.append(query)
        AICall.objects.create(purpose=AICall.Purpose.FOOD, model="deepseek-flash", cost_usd=Decimal("0.006"))
        return [dict(v) for city, venues in SEARCH.items() if city in query for v in venues]

    def fake_fetch(url, session, robots):
        if "blocked" in url:
            raise BotError("robots.txt сайта запрещает чтение этой страницы")
        return PAGES[url]

    def fake_ask(candidate, text):
        AICall.objects.create(purpose=AICall.Purpose.FOOD, model="deepseek-flash", cost_usd=Decimal("0.003"))
        return FACTS[candidate.name]

    monkeypatch.setattr(collector, "search", fake_search)
    monkeypatch.setattr(collector, "fetch_page", fake_fetch)
    monkeypatch.setattr(collector, "ask_site", fake_ask)
    return queries


def run(**kw):
    kw.setdefault("cities", ["miami"])
    kw.setdefault("workers", 1)  # без потоков: тестовая SQLite в памяти не видна из других потоков
    return collector.run(say=lambda *_: None, **kw)


def test_publishes_only_site_confirmed(fakes):
    report = run()
    assert [r.name for r in report.published] == ["Casa Test"]
    item = Restaurant.objects.get()
    assert item.status == "published" and item.origin == "bot" and item.verified_by == "bot"
    assert item.last_verified_at == TODAY and item.source_url == "https://casatest.example.com/"
    assert item.cuisine == "latinskaya" and item.price == "2" and item.hours_text == "сб–вс 10:00–15:00"
    assert item.city.slug == "miami" and item.address == "1 Test St" and item.is_visible
    # повод из запроса («romantic…» → свидание) + поводы с сайта
    assert set(item.occasion_codes) >= {"zavtrak", "s-detmi", "svidanie"}
    reasons = dict(report.rejected)
    assert "похоже, закрылся" == reasons["Closed Place"] and "на сайте другое название" in reasons["Wrong Name"]
    assert "robots.txt" in reasons["Blocked Site"]
    assert len(fakes) == 6 + len(collector.SLAVIC_QUERIES)  # крупный город — все шесть поводов


def test_city_from_site_address_and_dedupe(fakes, monkeypatch):
    SEARCH["Miami"].append({"name": "Coastal Test", "city": "Miami", "website": "https://coastal.example.com/"})
    SEARCH["Miami"].append({"name": "Casa Test", "city": "Miami", "website": "https://casatest.example.com/menu"})
    SEARCH["Miami"].append({"name": "Weak Test", "city": "Miami", "website": "https://weak.example.com/"})
    PAGES["https://coastal.example.com/"] = "Coastal Test — seafood on the water."
    PAGES["https://weak.example.com/"] = "Weak Test"
    FACTS["Coastal Test"] = SiteFacts(is_restaurant=True, name_on_page="Coastal Test", address="1 Bay Rd, Doral, FL 33178",
                                      description="Ресторан морепродуктов у воды: устрицы, рыба на гриле и вид на залив.")
    FACTS["Weak Test"] = SiteFacts(is_restaurant=True, name_on_page="Weak Test",
                                   description="Ресторан в Майами. Подробностей о меню и кухне на странице нет совсем.")
    try:
        report = run()
    finally:
        del SEARCH["Miami"][-3:]
    names = [r.name for r in report.published]
    assert names.count("Casa Test") == 1 and "Coastal Test" in names and "Weak Test" not in names
    assert Restaurant.objects.get(name="Coastal Test").city.slug == "miami"  # Doral → Майами
    assert dict(report.rejected)["Weak Test"] == "не хватило фактов для описания"


def test_address_city_outside_directory_rejected(fakes):
    FACTS["Casa Test"] = FACTS["Casa Test"].model_copy(update={"address": "5 Main St, Key Largo, FL 33037"})
    try:
        report = run()
    finally:
        FACTS["Casa Test"] = FACTS["Casa Test"].model_copy(update={"address": ""})
    assert not report.published and "не из справочника" in dict(report.rejected)["Casa Test"]


def test_second_run_skips_known(fakes):
    run()
    again = run()
    assert not again.published and Restaurant.objects.count() == 1


def test_card_says_checked_against_restaurant_site(client):
    run()
    html = client.get("/gde-poest/").content.decode()
    assert "Сверено с сайтом ресторана 4 декабря" in html and "Casa Test" in html


def test_budget_cap_stops(fakes):
    report = run(budget=Decimal("0.001"))
    assert any("остановлен" in note for note in report.notes) and not report.published


def test_small_city_gets_three_occasions(fakes):
    run(cities=["ocoee"])
    assert sum("Ocoee" in q for q in fakes) == 3


def test_command_output(fakes):
    out = StringIO()
    call_command("food_collect", "--cities", "miami", "--workers", "1", stdout=out)
    text = out.getvalue()
    assert "+ Casa Test" in text and "опубликовано: 1" in text and "отклонено по причинам" in text


def test_pagination(client):
    city = City.objects.get(slug="orlando")
    Restaurant.objects.bulk_create([
        Restaurant(name=f"Place {n:03d}", slug=f"place-{n:03d}", city=city, description="Описание места для теста.",
                   status="published", last_verified_at=TODAY - timedelta(days=1)) for n in range(65)])
    first = client.get("/gde-poest/").content.decode()
    assert first.count('class="dir__card lm-card fd-card"') == 60 and "Страница 1 из 2" in first and "65 мест" in first
    assert '"numberOfItems": 60' in first
    second = client.get("/gde-poest/?page=2").content.decode()
    assert second.count('class="dir__card lm-card fd-card"') == 5 and 'content="noindex, follow"' in second
    assert '"@type": "ItemList"' not in second
