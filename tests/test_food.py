"""«Где поесть»: фильтры по поводу и др., свежесть, форма, жалобы, импорт CSV, API, noindex, sitemap, меню, карта."""

import json
import re
from datetime import date, timedelta
from io import StringIO

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.management import call_command
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from food import filters, models, seo
from food.importer import import_csv
from food.models import HIDE_DAYS, STALE_DAYS, Cuisine, Restaurant, RestaurantReport
from livemusic.models import City

from .helpers import FIXTURES

pytestmark = pytest.mark.django_db

TODAY = date(2026, 12, 4)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(models, "today", lambda: TODAY)
    cache.clear()


def city(slug="orlando"):
    return City.objects.get(slug=slug)


def make(name, city_slug="orlando", status=Restaurant.Status.PUBLISHED, verified_days_ago=0, occasions=(), **kw):
    kw.setdefault("description", f"{name}: тестовое описание места.")
    for code in occasions:
        kw[models.OCCASION_FIELDS[code]] = True
    verified = None if verified_days_ago is None else TODAY - timedelta(days=verified_days_ago)
    return Restaurant.objects.create(name=name, status=status, city=city(city_slug) if city_slug else None,
                                     last_verified_at=verified, **kw)


def page(client, url="/gde-poest/") -> str:
    resp = client.get(url)
    assert resp.status_code == 200
    return resp.content.decode()


def robots(html):
    return re.search(r'<meta name="robots" content="([^"]*)"', html).group(1)


def cards(html):
    return re.findall(r'<h3 class="dir__card-h lm-card__h">([^<]+)</h3>', html)


@pytest.fixture
def catalog():
    return {
        "borsch": make("Borsch Cafe", cuisine=Cuisine.EAST_EUROPE, price="1", speaks_ru_uk=True,
                       occasions=("perekusit", "s-detmi"), lat=28.54, lng=-81.38),
        "steak": make("Steak Miami", city_slug="miami", cuisine=Cuisine.STEAK, price="4",
                      occasions=("delovaya-vstrecha", "svidanie")),
        "pizza": make("Pizza Tampa", city_slug="tampa", cuisine=Cuisine.ITALIAN, price="2",
                      occasions=("s-detmi", "kompaniya", "prazdnik")),
        "draft": make("Draft Diner", status=Restaurant.Status.DRAFT, occasions=("perekusit",)),
    }


def test_filters_each_and_combined(catalog):
    F = filters.Filters
    names = lambda f: {r.name for r in filters.find(f)}  # noqa: E731
    assert names(F()) == {"Borsch Cafe", "Steak Miami", "Pizza Tampa"}
    assert names(F(occasion="svidanie")) == {"Steak Miami"}
    assert names(F(occasion="s-detmi")) == {"Borsch Cafe", "Pizza Tampa"}
    assert names(F(occasion="s-detmi", region="zapad")) == {"Pizza Tampa"}
    assert names(F(cuisine=Cuisine.STEAK)) == {"Steak Miami"} and names(F(price="1")) == {"Borsch Cafe"}
    assert names(F(ru=True)) == {"Borsch Cafe"} and names(F(city=city("miami"), occasion="perekusit")) == set()
    f = filters.parse({"occasion": "svidanie", "price": "9", "cuisine": "x", "ru": "yes"})
    assert f.params == {"occasion": "svidanie"}


def test_page_occasion_chips_and_cards(client, catalog):
    html = page(client)
    assert set(cards(html)) == {"Borsch Cafe", "Steak Miami", "Pizza Tampa"} and "Draft Diner" not in html
    assert ">Свидание</a>" in html and ">Деловая встреча</a>" in html and ">Завтрак и бранч</a>" not in html
    html = page(client, "/gde-poest/?occasion=svidanie")
    assert cards(html) == ["Steak Miami"] and robots(html) == "noindex, follow"
    card = re.search(r'id="r-borsch-cafe-orlando".*?</li>', page(client), re.S).group(0)
    assert "Borsch Cafe: тестовое описание места." in card and "Просто перекусить" in card and "С детьми" in card
    assert "Говорят по-русски или по-украински" in card and "Часы</dt><dd>не указано" in card
    assert "Восточноевропейская" in card and ">$<" in card


def test_freshness_thresholds(client):
    assert (STALE_DAYS, HIDE_DAYS) == (180, 365)
    make("Fresh", verified_days_ago=STALE_DAYS)
    make("Stale", verified_days_ago=STALE_DAYS + 20)
    make("Hidden", verified_days_ago=HIDE_DAYS + 1)
    make("Never", verified_days_ago=None)
    html = page(client)
    assert set(cards(html)) == {"Fresh", "Stale"} and "Информация могла устареть: проверяли 200 дней назад" in html
    assert {r.name for r in Restaurant.objects.due()} == {"Hidden", "Never"}


def test_publish_needs_city_description_and_check(client):
    with pytest.raises(ValidationError):
        Restaurant(name="X", status=Restaurant.Status.PUBLISHED, description="").clean()
    ok = make("Ready", status=Restaurant.Status.DRAFT)
    no_text = make("No Text", status=Restaurant.Status.DRAFT, description="")
    unchecked = make("Unchecked", status=Restaurant.Status.DRAFT, verified_days_ago=None)
    client.force_login(User.objects.create_superuser("ed", "ed@example.com", "x"))
    client.post("/admin/food/restaurant/", {"action": "set_published",
                                            "_selected_action": [ok.pk, no_text.pk, unchecked.pk]})
    assert dict(Restaurant.objects.values_list("name", "status")) == {
        "Ready": "published", "No Text": "draft", "Unchecked": "draft"}


FORM = {"submitter_role": "guest", "name": "Тестовое бистро", "cuisine": "italyanskaya", "city_choice": "miami",
        "description": "Уютное бистро с пастой и домашними десертами, тихо — можно поговорить.",
        "occasions": ["svidanie", "delovaya-vstrecha"], "price": "2", "website": "https://bistro.example.com/",
        "submitter_name": "Анна", "submitter_email": "anna@example.com", "agree": "on"}


def test_submit_form_creates_draft_and_guards(client):
    assert robots(page(client, "/gde-poest/dobavit/")) == "noindex, follow"
    resp = client.post("/gde-poest/dobavit/", FORM)
    assert resp.status_code == 302 and resp["Location"] == "/gde-poest/dobavit/spasibo/"
    item = Restaurant.objects.get()
    assert item.status == "draft" and item.origin == "form" and item.city == city("miami") and item.price == "2"
    assert item.occasion_codes == ["delovaya-vstrecha", "svidanie"] and item.ip_hash
    html = client.post("/gde-poest/dobavit/", {**FORM, "website": "", "description": "коротко"}).content.decode()
    assert "Укажите хотя бы одну ссылку или телефон" in html and "чуть подробнее" in html
    client.post("/gde-poest/dobavit/", {**FORM, "leave_blank": "spam"})
    assert Restaurant.objects.count() == 1


def test_report(client, catalog):
    item = catalog["borsch"]
    resp = client.post(item.get_report_url(), {"reason": "closed", "comment": "Закрылись"})
    assert resp.status_code == 302 and RestaurantReport.objects.get().restaurant == item
    assert "Спасибо! Редакция проверит карточку." in page(client, resp["Location"])
    assert client.get(catalog["draft"].get_report_url()).status_code == 404


def test_import_csv_idempotent_and_aliases():
    report = import_csv(FIXTURES / "food_sample.csv")
    assert len(report.created) == 3 and not report.errors, report.errors
    assert set(Restaurant.objects.values_list("status", flat=True)) == {"draft"}
    borsch = Restaurant.objects.get(website="https://borsch.example.com/")
    assert borsch.cuisine == Cuisine.EAST_EUROPE and borsch.price == "2" and borsch.speaks_ru_uk
    assert borsch.occasion_codes == ["perekusit", "s-detmi"] and borsch.last_verified_at == date(2026, 11, 20)
    steak = Restaurant.objects.get(slug="test-steak")
    assert steak.cuisine == Cuisine.STEAK and steak.price == "4" and steak.occasion_codes == ["delovaya-vstrecha", "svidanie"]
    pizza = Restaurant.objects.get(website="https://pizza.example.com/")
    assert pizza.price == "1" and pizza.occasion_codes == ["s-detmi", "kompaniya", "prazdnik"]
    again = import_csv(FIXTURES / "food_sample.csv")
    assert not again.created and len(again.unchanged) == 3
    bad = import_csv(StringIO("name,occasions,price\nX,на луне,$\nY,свидание,дёшево\n"))
    assert len(bad.errors) == 2
    out = StringIO()
    call_command("import_restaurants", str(FIXTURES / "food_sample.csv"), "--dry-run", stdout=out)
    assert "без изменений: 3" in out.getvalue()


@pytest.fixture
def api():
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=User.objects.create_user('e', is_staff=True)).key}")
    return client


def test_api_permissions_and_flow(api, client):
    anon = APIClient()
    assert anon.get("/api/v1/food/restaurants/").status_code == 401
    reader = APIClient()
    reader.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=User.objects.create_user('r')).key}")
    assert reader.get("/api/v1/food/restaurants/").status_code == 403
    body = {"name": "API Cafe", "city": "orlando", "occasions": ["perekusit", "zavtrak"], "cuisine": "kofe",
            "description": "Кофейня с выпечкой и завтраками до полудня.", "status": "published"}
    data = api.post("/api/v1/food/restaurants/", body, format="json").data
    assert data["status"] == "draft" and data["occasions"] == ["perekusit", "zavtrak"] and data["origin"] == "api"
    pk = data["id"]
    assert api.post(f"/api/v1/food/restaurants/{pk}/publish/").status_code == 400  # не проверено
    api.post(f"/api/v1/food/restaurants/{pk}/verify/", {}, format="json")
    assert api.post(f"/api/v1/food/restaurants/{pk}/publish/").data["status"] == "published"
    assert "API Cafe" in page(client)


def test_index_only_with_enough_and_uk_after_translation(client):
    items = [make(f"Place {n}") for n in range(seo.MIN_INDEXABLE - 1)]
    assert robots(page(client)) == "noindex, follow"
    items.append(make("Place last"))
    html = page(client)
    assert robots(html).startswith("index") and '<link rel="alternate" hreflang="uk"' not in html
    xml = client.get("/sitemap.xml").content.decode()
    assert "/gde-poest/</loc>" in xml and "/uk/gde-poest/</loc>" not in xml
    assert robots(page(client, "/uk/gde-poest/")) == "noindex, follow"
    for item in items:
        item.description_uk = "Опис закладу українською."
        item.save()
    cache.clear()
    assert robots(page(client, "/uk/gde-poest/")).startswith("index") and "Опис закладу українською." in page(client, "/uk/gde-poest/")
    assert "/uk/gde-poest/</loc>" in client.get("/sitemap.xml").content.decode()
    data = [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)]
    assert next(d for d in data if d["@type"] == "ItemList")["numberOfItems"] == seo.MIN_INDEXABLE


def test_map_points_and_menu(client, catalog):
    html = page(client)
    points = json.loads(re.search(r'<script id="lm-points" type="application/json">(.*?)</script>', html, re.S).group(1))
    assert {p["name"] for p in points} == {"Borsch Cafe", "Steak Miami", "Pizza Tampa"}
    borsch = next(p for p in points if p["name"] == "Borsch Cafe")
    assert borsch["exact"] and borsch["url"] == "#r-borsch-cafe-orlando" and borsch["when"] == "Восточноевропейская · $"
    assert "js/livemusic-map.js" in html and "js/livemusic-near.js" in html
    nav = re.search(r'<nav class="topics".*?</nav>', html, re.S).group(0)
    assert 'href="/gde-poest/" aria-current="page"><span class="topics__item-h">Где поесть</span>' in nav
    assert 'href="/gde-poest/"' in page(client, "/")


def test_russian_plural_forms(client):
    """Русский — исходный язык, но для трёх форм множественного числа нужен свой каталог: «3 места», «22 дня»."""
    for n in range(3):
        make(f"Place {n}", verified_days_ago=STALE_DAYS + 22 if n == 0 else 0)
    html = page(client)
    assert "3 места" in html and "проверяли 202 дня назад" in html
    make("Place 4")
    make("Place 5")
    assert "5 мест" in page(client)


def test_translation_target():
    from core.translation import _targets

    assert "food.Restaurant" in {t.model._meta.label for t in _targets()}
