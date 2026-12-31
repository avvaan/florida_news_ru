"""«Живая музыка»: фильтры, «Сегодня вечером», пороги свежести, форма, жалобы, импорт CSV, API, noindex и sitemap."""

import json
import re
from datetime import date, time, timedelta
from io import StringIO

import pytest
from django.contrib.admin.sites import site as admin_site
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.management import call_command
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from livemusic import filters, models, seo
from livemusic.importer import import_csv, parse_days
from livemusic.models import HIDE_DAYS, STALE_DAYS, City, Genre, Kind, Venue, VenueReport

from .helpers import FIXTURES

pytestmark = pytest.mark.django_db

FRIDAY = date(2026, 12, 4)  # пятница


@pytest.fixture(autouse=True)
def on_friday(monkeypatch):
    """«Сегодня» во всех тестах — пятница 4 декабря 2026 (по времени Флориды)."""
    monkeypatch.setattr(models, "today", lambda: FRIDAY)
    cache.clear()  # sitemap.xml кэшируется на 10 минут (config/urls.py)


def city(slug="orlando"):
    return City.objects.get(slug=slug)


def make(name, city_slug="orlando", status=Venue.Status.PUBLISHED, verified_days_ago=0, days=("fri", "sat"),
         **kw):
    kw.setdefault("kind", Kind.BAR)
    kw.setdefault("schedule_text", "Пт и сб с 19:00")
    for code in days:
        kw[f"on_{code}"] = True
    verified = None if verified_days_ago is None else FRIDAY - timedelta(days=verified_days_ago)
    return Venue.objects.create(name=name, status=status, city=city(city_slug) if city_slug else None,
                                last_verified_at=verified, **kw)


def robots(html: str) -> str:
    return re.search(r'<meta name="robots" content="([^"]*)"', html).group(1)


def page(client, url="/zhivaya-muzyka/") -> str:
    resp = client.get(url)
    assert resp.status_code == 200
    return resp.content.decode()


def tonight_block(html: str) -> str:
    match = re.search(r'<section class="lm-tonight".*?</section>', html, re.S)
    return match.group(0) if match else ""


def cards(html: str) -> list[str]:
    return re.findall(r'<h3 class="dir__card-h lm-card__h">([^<]+)</h3>', html)


@pytest.fixture
def catalog():
    return {
        "jazz": make("Jazz Orlando", genre=Genre.JAZZ, starts_at=time(19, 0), lat=28.54, lng=-81.38),
        "romance": make("Romance Kissimmee", city_slug="kissimmee", genre=Genre.MIXED, ru_uk_music=True,
                        days=("thu", "fri", "sat"), starts_at=time(18, 30), schedule_text="чт–сб с 18:30 — романсы"),
        "rock": make("Rock Winter Park", city_slug="winter-park", genre=Genre.ROCK, days=("sun",)),
        "piano": make("Piano Orlando", genre=Genre.PIANO, days=("fri",), kind=Kind.LOUNGE,
                      schedule_text="по пятницам пианист за роялем"),
        "draft": make("Draft Bar", status=Venue.Status.DRAFT, genre=Genre.JAZZ),
    }


# --- модель ---

def test_seeded_cities_own_directory():
    assert City.objects.count() == 49  # вся Флорида: 22 в Центральной, 11 на юге, 7 на западе, 9 на севере
    miami = city("miami")
    assert miami.region == "yug" and miami.name_uk == "Маямі" and miami.name_locative == "в Майами"
    assert city("tampa").region == "zapad" and city("pensacola").region == "sever" and city("orlando").region == "tsentr"
    kissimmee = city("kissimmee")
    assert kissimmee.name_locative == "в Киссимми" and kissimmee.name_uk == "Кіссіммі" and not kissimmee.uk_outdated
    from kids.models import City as KidsCity

    City.objects.create(name="Тест-Бич", name_en="Test Beach", name_locative="в Тест-Бич", slug="test-beach")
    assert not KidsCity.objects.filter(slug="test-beach").exists()  # в «Детям» новый город не появился
    assert not KidsCity.objects.filter(slug="miami").exists()


def test_city_slug_cannot_take_service_address():
    for slug in ("dobavit", "mesto", "dzhaz", "yug"):
        with pytest.raises(ValidationError):
            City(name="X", name_en="X", name_locative="в X", slug=slug).full_clean()


def test_venue_defaults_and_helpers():
    venue = make("Бар «Ноты»", genre="", starts_at=None, address="1 Test St")
    assert venue.slug == "bar-noty-orlando" and make("Бар «Ноты»").slug == "bar-noty-orlando-2"
    assert venue.genre_label == "" and venue.days_text == "пт, сб" and venue.plays_on(FRIDAY)
    assert venue.point == (city().lat, city().lng) and not venue.point_is_exact  # центр города
    assert venue.route_url == "https://www.google.com/maps/dir/?api=1&destination=1%20Test%20St%2C%20Orlando%2C%20FL"
    every = make("Every Day", days=("mon", "tue", "wed", "thu", "fri", "sat", "sun"))
    assert every.days_text == "каждый день"
    assert make("Run", days=("mon", "tue", "thu", "fri", "sat", "sun")).days_text == "пн, вт, чт–вс"
    with pytest.raises(ValidationError):
        Venue(name="Без города", kind=Kind.BAR, status=Venue.Status.PUBLISHED).clean()


# --- пороги свежести ---

def test_freshness_thresholds_are_constants():
    assert (STALE_DAYS, HIDE_DAYS) == (30, 90)
    fresh = make("Fresh", verified_days_ago=STALE_DAYS)          # ровно 30 дней — ещё свежая
    stale = make("Stale", verified_days_ago=STALE_DAYS + 1)      # 31 день — «могло измениться»
    edge = make("Edge", verified_days_ago=HIDE_DAYS)             # ровно 90 — ещё на сайте
    hidden = make("Hidden", verified_days_ago=HIDE_DAYS + 1)     # 91 — уходит с сайта
    never = make("Never", verified_days_ago=None)
    assert fresh.is_fresh and not stale.is_fresh
    assert set(Venue.objects.visible()) == {fresh, stale, edge}
    assert set(Venue.objects.due()) == {hidden, never}


def test_stale_card_marked_and_out_of_tonight(client):
    make("Fresh Fri", verified_days_ago=3)
    make("Stale Fri", verified_days_ago=45)
    make("Hidden Fri", verified_days_ago=120)
    html = page(client)
    block = tonight_block(html)
    assert "Fresh Fri" in block and "Stale Fri" not in block
    assert set(cards(html)) == {"Fresh Fri", "Stale Fri"}  # скрытое — только в админке
    assert "Расписание могло измениться: проверяли 45 дней назад" in html
    assert html.count("Расписание могло измениться") == 1


def test_thresholds_follow_the_constants(client, monkeypatch):
    make("Week Old", verified_days_ago=8)
    monkeypatch.setattr(models, "STALE_DAYS", 7)
    monkeypatch.setattr(filters, "STALE_DAYS", 7)
    assert "Week Old" not in tonight_block(page(client))
    monkeypatch.setattr(models, "HIDE_DAYS", 7)
    assert "Week Old" not in page(client)


def test_admin_due_filter_and_mark_verified(client):
    due = make("Old Bar", verified_days_ago=HIDE_DAYS + 5)
    make("Fresh Bar")
    staff = User.objects.create_superuser("ed", "ed@example.com", "x")
    client.force_login(staff)
    html = client.get("/admin/livemusic/venue/?verified=due").content.decode()
    assert "Old Bar" in html and "Fresh Bar" not in html and "пора проверить" in html
    resp = client.post("/admin/livemusic/venue/", {"action": "mark_verified", "_selected_action": [due.pk]})
    assert resp.status_code == 302
    due.refresh_from_db()
    assert due.last_verified_at == FRIDAY and due in Venue.objects.visible()


def test_admin_publish_needs_city_and_fresh_check(client):
    ok = make("Ready", status=Venue.Status.DRAFT)
    unchecked = make("Unchecked", status=Venue.Status.DRAFT, verified_days_ago=None)
    no_city = make("Nowhere", city_slug=None, status=Venue.Status.DRAFT)
    client.force_login(User.objects.create_superuser("ed", "ed@example.com", "x"))
    client.post("/admin/livemusic/venue/", {"action": "set_published",
                                            "_selected_action": [ok.pk, unchecked.pk, no_city.pk]})
    statuses = dict(Venue.objects.values_list("name", "status"))
    assert statuses == {"Ready": "published", "Unchecked": "draft", "Nowhere": "draft"}


def test_admin_queues_for_submissions_and_reports(client, catalog):
    client.post("/zhivaya-muzyka/dobavit/", FORM)
    VenueReport.objects.create(venue=catalog["jazz"], reason="schedule", comment="Теперь по четвергам")
    client.force_login(User.objects.create_superuser("ed", "ed@example.com", "x"))
    queue = client.get("/admin/livemusic/submission/").content.decode()
    assert "Тестовый бар у озера" in queue and "Jazz Orlando" not in queue
    reports = client.get("/admin/livemusic/venuereport/").content.decode()
    assert "Теперь по четвергам" in reports
    assert admin_site.is_registered(City)


# --- фильтры ---

def names(f):
    return {v.name for v in filters.find(f)}


def test_filters_each_and_combined(catalog):
    F = filters.Filters
    assert names(F()) == {"Jazz Orlando", "Romance Kissimmee", "Rock Winter Park", "Piano Orlando"}
    assert names(F(city=city())) == {"Jazz Orlando", "Piano Orlando"}
    assert names(F(day="sun")) == {"Rock Winter Park"}
    assert names(F(day="thu")) == {"Romance Kissimmee"}
    assert names(F(genre=Genre.JAZZ)) == {"Jazz Orlando"}
    assert names(F(ru=True)) == {"Romance Kissimmee"}
    assert names(F(city=city(), day="sat")) == {"Jazz Orlando"}
    assert names(F(day="fri", ru=True)) == {"Romance Kissimmee"}
    assert names(F(city=city(), genre=Genre.ROCK)) == set()


def test_parse_drops_garbage():
    f = filters.parse({"city": "atlantis", "day": "friday", "genre": "polka", "ru": "yes", "page": "2"})
    assert f.is_empty
    f = filters.parse({"city": "orlando", "day": "fri", "genre": "dzhaz", "ru": "1"})
    assert f.params == {"city": "orlando", "day": "fri", "genre": "dzhaz", "ru": "1"}


def test_filter_links_on_page(client, catalog):
    html = page(client, "/zhivaya-muzyka/?city=orlando")
    assert set(cards(html)) == {"Jazz Orlando", "Piano Orlando"}
    # ссылки фильтров сохраняют остальные параметры; повторный клик по текущему — сбросить
    assert 'href="/zhivaya-muzyka/?city=orlando&amp;day=sun"' in html
    assert 'href="/zhivaya-muzyka/"' in html
    html = page(client, "/zhivaya-muzyka/?day=sun&genre=rok")
    assert cards(html) == ["Rock Winter Park"] and "lm-tonight" not in html  # выбран день — блок «сегодня» скрыт
    html = page(client, "/zhivaya-muzyka/?ru=1")
    assert cards(html) == ["Romance Kissimmee"]
    html = page(client, "/zhivaya-muzyka/?genre=kantri&city=orlando")
    assert "По этим условиям мест пока нет" in html and not cards(html)


def test_region_filter_and_city_chips(client, catalog):
    make("Miami Jazz", city_slug="miami", genre=Genre.JAZZ)
    make("Tampa Rock", city_slug="tampa", genre=Genre.ROCK)
    html = page(client)
    assert ">Южная Флорида</a>" in html and ">Тампа и западное побережье</a>" in html and ">вся Флорида</a>" in html
    html = page(client, "/zhivaya-muzyka/?region=yug")
    assert cards(html) == ["Miami Jazz"] and ">Майами</a>" in html and ">Киссимми</a>" not in html
    assert "Miami Jazz" in tonight_block(html) and "Jazz Orlando" not in tonight_block(html)
    # город из другой части штата побеждает регион
    assert cards(page(client, "/zhivaya-muzyka/?region=yug&city=tampa")) == ["Tampa Rock"]
    assert robots(html) == "noindex, follow"


def test_submit_form_groups_cities_by_region():
    from livemusic.forms import VenueSubmitForm

    groups = dict(choice for choice in VenueSubmitForm().fields["city_choice"].choices if isinstance(choice[1], list))
    assert {"Южная Флорида", "Центральная Флорида", "Тампа и западное побережье", "Северная Флорида"} <= set(map(str, groups))
    assert ("miami", "Майами") in groups[next(k for k in groups if str(k) == "Южная Флорида")]


def test_only_present_cities_and_genres_offered(client, catalog):
    html = page(client)
    assert ">Киссимми</a>" in html and ">Лонгвуд</a>" not in html
    assert ">Рок</a>" in html and ">Кантри</a>" not in html


# --- «Сегодня вечером» ---

def test_tonight_uses_florida_weekday(client, catalog):
    block = tonight_block(page(client))
    assert "пятница, 4 декабря" in block
    order = re.findall(r'<a href="#v-([a-z0-9-]+)">', block)
    # сначала с известным временем (18:30, 19:00), потом без времени
    assert order == ["romance-kissimmee-kissimmee", "jazz-orlando-orlando", "piano-orlando-orlando"]
    assert "Rock Winter Park" not in block and "Draft Bar" not in block


@pytest.mark.parametrize("text,day,want", [
    ("живая музыка по пятницам и субботам, 18:30–21:30", "fri", "18:30"),
    ("немецкая народная музыка: пт 18:00–21:00, сб 13:00–16:00 и 18:00–21:00, вс 13:00–16:00", "sun", "13:00"),
    ("ирландские группы каждый вечер: пн–пт примерно с 16:30 до 22:45, сб–вс с 12:00", "sun", "12:00"),
    ("ирландские группы каждый вечер: пн–пт примерно с 16:30 до 22:45, сб–вс с 12:00", "wed", "16:30"),
    ("ср с 18:30 открытый микрофон; пт и сб живая музыка с 19:00; вс Aloha Sunday с живой музыкой", "sun", None),
    ("живые группы по пятницам и субботам; открыто вт–сб с 18:00", "fri", None),  # часы работы — не музыка
    ("живое фортепиано с понедельника по субботу; в отдельные вечера гости", "wed", None),
    ("каждое воскресенье живая музыка на бранче, 11:00–14:00 (бранч с 10:00)", "sun", "11:00"),
    ("за ужином играет аккордеонист, 18:30–21:30", "tue", "18:30"),  # дни не названы — время на любой день
])
def test_start_time_from_schedule_text(text, day, want):
    from livemusic.schedule import start_on

    got = start_on(text, day)
    assert (got.strftime("%H:%M") if got else None) == want


def test_tonight_shows_time_from_text_or_the_text(client):
    make("Early Brunch", days=("fri",), schedule_text="по пятницам бранч с гитаристом, 11:00–14:00")
    make("Late Band", days=("fri",), schedule_text="пт 21:00–00:00 рок-группа")
    make("No Time", days=("fri",), schedule_text="по пятницам живые группы и диджеи")
    block = tonight_block(page(client))
    order = re.findall(r'<a href="#v-([a-z0-9-]+)">', block)
    assert order == ["early-brunch-orlando", "late-band-orlando", "no-time-orlando"]
    assert ">11:00<" in block and ">21:00<" in block and "время<br>уточнить" in block
    assert "по пятницам живые группы и диджеи" in block


def test_tonight_on_sunday_and_empty_day(client, catalog, monkeypatch):
    monkeypatch.setattr(models, "today", lambda: FRIDAY + timedelta(days=2))
    block = tonight_block(page(client))
    assert "воскресенье" in block and "Rock Winter Park" in block and "Jazz Orlando" not in block
    monkeypatch.setattr(models, "today", lambda: FRIDAY - timedelta(days=4))  # понедельник
    assert "Сегодня по расписанию музыки нет" in tonight_block(page(client))


def test_tonight_respects_city_filter(client, catalog):
    block = tonight_block(page(client, "/zhivaya-muzyka/?city=kissimmee"))
    assert "Romance Kissimmee" in block and "Jazz Orlando" not in block


def test_card_shows_facts_and_unknowns(client, catalog):
    catalog["jazz"].cover_text = "бесплатно"
    catalog["jazz"].source_url = "https://jazz.example.com/music"
    catalog["jazz"].website = "https://www.jazz.example.com/"
    catalog["jazz"].save()
    html = page(client)
    card = re.search(r'<li class="dir__card lm-card" id="v-jazz-orlando-orlando".*?</li>', html, re.S).group(0)
    assert 'data-lat="28.54000"' in card and "data-approx" not in card
    assert "Пт, сб, с 19:00" in card and "Джаз" in card and "бесплатно" in card
    assert "Проверено 4 декабря" in card and 'href="https://jazz.example.com/music"' in card
    assert "Сайт: jazz.example.com" in card and "maps/dir/?api=1&amp;destination=28.54%2C-81.38" in card
    assert 'href="/zhivaya-muzyka/mesto/jazz-orlando-orlando/oshibka/"' in card
    rock = re.search(r'id="v-rock-winter-park-winter-park".*?</li>', html, re.S).group(0)
    assert "Жанр</dt><dd>Рок" in rock and 'data-approx="1"' in rock  # без своих координат — центр города
    unknown = make("Unknown Genre", genre="", days=())
    card = re.search(r'id="v-unknown-genre-orlando".*?</li>', page(client), re.S).group(0)
    assert "Жанр</dt><dd>не указано" in card and "Вход" not in card


def map_points(html: str) -> list[dict]:
    match = re.search(r'<script id="lm-points" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(match.group(1)) if match else []


def test_map_points_follow_filters_and_mark_today(client, catalog):
    html = page(client)
    points = {p["name"]: p for p in map_points(html)}
    assert set(points) == {"Jazz Orlando", "Romance Kissimmee", "Rock Winter Park", "Piano Orlando"}
    jazz = points["Jazz Orlando"]
    assert jazz["exact"] and (jazz["lat"], jazz["lng"]) == (28.54, -81.38) and jazz["url"] == "#v-jazz-orlando-orlando"
    assert jazz["today"] and jazz["today_time"] == "19:00" and jazz["when"] == "Пт, сб, с 19:00"
    rock = points["Rock Winter Park"]
    assert not rock["exact"] and (rock["lat"], rock["lng"]) == (city("winter-park").lat, city("winter-park").lng)
    assert not rock["today"]  # по воскресеньям
    assert "Показать на карте (4)" in html and "js/livemusic-map.js" in html and "vendor/leaflet/leaflet.js" in html
    assert {p["name"] for p in map_points(page(client, "/zhivaya-muzyka/?city=kissimmee"))} == {"Romance Kissimmee"}
    assert "leaflet" not in page(client, "/zhivaya-muzyka/?genre=kantri")  # пустой список — без карты


def test_map_tiles_get_site_origin_as_referer():
    """Сайт отдаёт Referrer-Policy: same-origin, а OSM без Referer тайлы блокирует — обе карты сообщают адрес сайта."""
    from django.conf import settings

    for name in ("livemusic-map.js", "kids-map.js"):
        script = (settings.BASE_DIR / "static" / "js" / name).read_text(encoding="utf-8")
        assert 'referrerPolicy: "strict-origin-when-cross-origin"' in script, name


def test_near_me_script_only_with_venues(client, catalog):
    html = page(client)
    assert "js/livemusic-near.js" in html and "data-near hidden" in html and "data-near-list" in html
    Venue.objects.all().delete()
    html = page(client)
    assert "js/livemusic-near.js" not in html and "Раздел только начинает наполняться" in html


# --- форма «Добавить заведение» ---

FORM = {
    "submitter_role": "visitor", "name": "Тестовый бар у озера", "kind": "bar", "city_choice": "sanford",
    "days": ["fri", "sat"], "starts_at": "20:00", "schedule_text": "Пт и сб с 20:00 — кавер-группы",
    "genre": "kavery", "ru_uk_music": "on", "website": "https://lake-bar.example.com/",
    "submitter_name": "Анна", "submitter_email": "anna@example.com", "agree": "on",
}


def test_submit_form_creates_draft(client):
    form_page = page(client, "/zhivaya-muzyka/dobavit/")
    assert robots(form_page) == "noindex, follow" and 'name="city_choice"' in form_page
    resp = client.post("/zhivaya-muzyka/dobavit/", FORM)
    assert resp.status_code == 302 and resp["Location"] == "/zhivaya-muzyka/dobavit/spasibo/"
    venue = Venue.objects.get()
    assert venue.status == Venue.Status.DRAFT and venue.origin == Venue.Origin.FORM
    assert venue.city == city("sanford") and venue.day_codes == ["fri", "sat"] and venue.starts_at == time(20, 0)
    assert venue.ru_uk_music and venue.genre == "kavery" and venue.ip_hash and venue.last_verified_at is None
    assert "Тестовый бар у озера" not in page(client)  # до проверки редакцией не виден
    assert robots(page(client, "/zhivaya-muzyka/dobavit/spasibo/")) == "noindex, nofollow"


def test_submit_form_validation_other_city_bot_and_limit(client):
    html = client.post("/zhivaya-muzyka/dobavit/", {**FORM, "website": "", "schedule_text": "пт"}).content.decode()
    assert "Укажите хотя бы одну ссылку или телефон" in html and "хотя бы дни и время" in html
    assert not Venue.objects.exists()
    client.post("/zhivaya-muzyka/dobavit/", {**FORM, "city_choice": "other", "city_other": "Deltona"})
    assert Venue.objects.get().city is None and "Deltona" in Venue.objects.get().editor_note
    client.post("/zhivaya-muzyka/dobavit/", {**FORM, "leave_blank": "spam"})  # ловушка для ботов
    assert Venue.objects.count() == 1
    for n in range(5):
        client.post("/zhivaya-muzyka/dobavit/", {**FORM, "name": f"Бар {n}"})
    assert Venue.objects.count() == 5  # не больше 5 заявок с одного адреса за сутки
    assert "уже отправлено несколько заявок" in client.post("/zhivaya-muzyka/dobavit/", FORM).content.decode()


# --- сообщить об ошибке ---

def test_report_creates_record(client, catalog):
    venue = catalog["jazz"]
    form_page = page(client, venue.get_report_url())
    assert robots(form_page) == "noindex, nofollow" and "Jazz Orlando" in form_page
    resp = client.post(venue.get_report_url(), {"reason": "schedule", "comment": "Теперь по четвергам"})
    assert resp.status_code == 302 and resp["Location"].endswith("?sent=1")
    report = VenueReport.objects.get()
    assert report.venue == venue and report.reason == "schedule" and report.ip_hash
    assert "Спасибо! Редакция проверит карточку." in page(client, resp["Location"])
    client.post(venue.get_report_url(), {"reason": "error", "leave_blank": "bot"})
    assert VenueReport.objects.count() == 1
    assert client.get(catalog["draft"].get_report_url()).status_code == 404


# --- импорт CSV ---

def test_import_csv_creates_drafts_and_is_idempotent():
    report = import_csv(FIXTURES / "livemusic_sample.csv")
    assert len(report.created) == 5 and not report.errors, report.errors
    assert set(Venue.objects.values_list("status", flat=True)) == {Venue.Status.DRAFT}
    jazz = Venue.objects.get(website="https://jazz.example.com/")
    assert jazz.kind == Kind.BAR and jazz.genre == Genre.JAZZ and jazz.day_codes == ["fri", "sat"]
    assert jazz.starts_at == time(19, 0) and jazz.last_verified_at == date(2026, 11, 20) and jazz.point_is_exact
    assert jazz.origin == Venue.Origin.IMPORT
    romance = Venue.objects.get(slug="test-romance")
    assert romance.kind == Kind.RESTAURANT and romance.genre == Genre.MIXED and romance.city == city("kissimmee")
    assert romance.day_codes == ["thu", "fri", "sat"] and romance.starts_at == time(19, 30) and romance.ru_uk_music
    cafe = Venue.objects.get(website="https://cafe.example.com/")
    assert cafe.genre == "" and cafe.day_codes == [] and cafe.last_verified_at is None
    lounge = Venue.objects.get(facebook="https://facebook.com/test-lounge")
    assert len(lounge.day_codes) == 7 and lounge.cover_text == "минимальный заказ $25"

    again = import_csv(FIXTURES / "livemusic_sample.csv")
    assert not again.created and len(again.unchanged) == 5 and Venue.objects.count() == 5


def test_import_updates_match_by_website_and_instagram_keep_status():
    import_csv(FIXTURES / "livemusic_sample.csv")
    Venue.objects.filter(website="https://jazz.example.com/").update(status=Venue.Status.PUBLISHED)
    csv = ("name,website,instagram,schedule_text,description\n"
           "Тестовый джаз-бар,http://www.jazz.example.com,,Теперь и по четвергам,\n"
           "Романсы,,https://instagram.com/test_romance,Чт–вс,\n")
    report = import_csv(StringIO(csv))
    assert len(report.updated) == 2 and Venue.objects.count() == 5, report.errors
    jazz = Venue.objects.get(website="https://jazz.example.com/")
    assert jazz.schedule_text == "Теперь и по четвергам" and jazz.status == Venue.Status.PUBLISHED
    assert jazz.description == "Тестовая запись для проверки импорта."  # пустая ячейка не стирает
    assert Venue.objects.get(slug="test-romance").schedule_text == "Чт–вс"


def test_import_reports_bad_rows_and_dry_run():
    csv = ("name,kind,city,days,starts_at\n"
           "Без города,bar,Атлантида,пт,\n"
           "Без типа,,Orlando,пт,\n"
           "Плохой день,bar,Orlando,пятн,\n"
           "Плохое время,bar,Orlando,пт,поздно\n"
           "Хороший,bar,Orlando,пт-вс,21:00\n")
    report = import_csv(StringIO(csv))
    assert len(report.created) == 1 and len(report.errors) == 4
    assert report.errors[0][0] == 2 and "Атлантида" in report.errors[0][1]
    with pytest.raises(ValueError):
        import_csv(StringIO("name,status\nX,published\n"))  # статус из файла не принимаем
    dry = import_csv(StringIO("name;kind\nНовое;bar\n"), dry_run=True)
    assert len(dry.created) == 1 and not Venue.objects.filter(name="Новое").exists()
    out = StringIO()
    call_command("import_venues", str(FIXTURES / "livemusic_sample.csv"), "--dry-run", stdout=out)
    assert "создано: 5" in out.getvalue() and Venue.objects.count() == 1


def test_import_research_columns_genres_and_chain_branches():
    csv = ("name,venue_type,city,website,instagram,days,genres,music_ru_uk,cover_charge,note\n"
           "Test Yard (Sanford),restaurant,Sanford,https://yard.example.com/,,\"fri,sat\",acoustic,,,\n"
           "Test Yard (Mount Dora),restaurant,Mount Dora,https://yard.example.com/,,\"fri,sat\",\"rock,piano\",,,\n"
           "Test Irish Pub,wine bar,Miami,https://irish.example.com/,,sun,\"folk,world\",да,$10,СОМНИТЕЛЬНО: проверить\n"
           "Test Food Park,food park,Orlando,https://park.example.com/,,,,,,\n")
    report = import_csv(StringIO(csv))
    assert len(report.created) == 4 and not report.errors, report.errors
    sanford, dora = Venue.objects.get(city__slug="sanford"), Venue.objects.get(city__slug="mount-dora")
    assert sanford.genre == Genre.ACOUSTIC and dora.genre == Genre.MIXED  # филиал сети — отдельная запись
    pub = Venue.objects.get(name="Test Irish Pub")
    assert pub.kind == Kind.BAR and pub.genre == Genre.FOLK and pub.ru_uk_music and pub.cover_text == "$10"
    assert pub.editor_note == "СОМНИТЕЛЬНО: проверить" and pub.city.region == "yug"
    assert Venue.objects.get(name="Test Food Park").kind == Kind.OTHER
    assert not import_csv(StringIO(csv)).created  # повторный импорт — без дублей


def test_parse_days_ranges():
    assert parse_days("пт-пн") == {"fri", "sat", "sun", "mon"}
    assert parse_days("fri, sat") == {"fri", "sat"} and parse_days("ежедневно") == set(models.DAY_CODES)


# --- API ---

@pytest.fixture
def api():
    staff = User.objects.create_user("editor", password="x", is_staff=True)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=staff).key}")
    return client


VENUE = {"name": "API Jazz Bar", "kind": "bar", "genre": "dzhaz", "city": "orlando", "days": ["fri", "sat"],
         "starts_at": "19:00", "schedule_text": "Пт и сб с 19:00", "website": "https://api-jazz.example.com/"}


def test_api_requires_staff():
    anon = APIClient()
    assert anon.get("/api/v1/livemusic/venues/").status_code == 401
    assert anon.post("/api/v1/livemusic/venues/", VENUE, format="json").status_code == 401
    reader = User.objects.create_user("reader", password="x")
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=reader).key}")
    assert client.get("/api/v1/livemusic/venues/").status_code == 403
    assert client.post("/api/v1/livemusic/venues/", VENUE, format="json").status_code == 403
    assert not Venue.objects.exists()


def test_api_create_draft_verify_publish(api, client):
    resp = api.post("/api/v1/livemusic/venues/", {**VENUE, "status": "published",
                                                   "last_verified_at": "2026-12-01"}, format="json")
    assert resp.status_code == 201, resp.data
    data = resp.data
    assert data["status"] == "draft" and data["last_verified_at"] is None and data["days"] == ["fri", "sat"]
    assert data["origin"] == "api" and data["page_url"].endswith("/zhivaya-muzyka/#v-api-jazz-bar-orlando")
    pk = data["id"]
    resp = api.post(f"/api/v1/livemusic/venues/{pk}/publish/")
    assert resp.status_code == 400 and "verify" in resp.data["detail"]
    resp = api.post(f"/api/v1/livemusic/venues/{pk}/verify/", {"date": "2026-12-05"}, format="json")
    assert resp.status_code == 400  # дата из будущего
    resp = api.post(f"/api/v1/livemusic/venues/{pk}/verify/", {}, format="json")
    assert resp.data["last_verified_at"] == "2026-12-04" and resp.data["is_fresh"] and not resp.data["is_visible"]
    resp = api.post(f"/api/v1/livemusic/venues/{pk}/publish/")
    assert resp.status_code == 200 and resp.data["status"] == "published" and resp.data["is_visible"]
    assert "API Jazz Bar" in tonight_block(page(client))
    resp = api.patch(f"/api/v1/livemusic/venues/{pk}/", {"days": ["sun"], "genre": ""}, format="json")
    assert resp.data["days"] == ["sun"] and resp.data["genre"] == "" and resp.data["status"] == "published"
    assert api.post(f"/api/v1/livemusic/venues/{pk}/archive/").data["status"] == "archived"
    assert "API Jazz Bar" not in page(client)


def test_api_due_filter_and_validation(api):
    make("Old", verified_days_ago=40)
    make("New", verified_days_ago=2)
    make("Never", verified_days_ago=None)
    names_ = {v["name"] for v in api.get("/api/v1/livemusic/venues/?due=1").data["results"]}
    assert names_ == {"Old", "Never"}
    bad = api.post("/api/v1/livemusic/venues/", {**VENUE, "days": ["friday"], "kind": "disco"}, format="json")
    assert bad.status_code == 400 and "days" in bad.data and "kind" in bad.data
    no_city = api.post("/api/v1/livemusic/venues/", {**VENUE, "city": None}, format="json").data["id"]
    api.post(f"/api/v1/livemusic/venues/{no_city}/verify/", {}, format="json")
    assert api.post(f"/api/v1/livemusic/venues/{no_city}/publish/").status_code == 400


def test_api_sent_ukrainian_is_kept(api):
    pk = api.post("/api/v1/livemusic/venues/", {**VENUE, "schedule_text_uk": "Пт і сб з 19:00"}, format="json").data["id"]
    venue = Venue.objects.get(pk=pk)
    assert venue.schedule_text_uk == "Пт і сб з 19:00" and not venue.uk_outdated


# --- noindex, sitemap, украинская версия ---

def sitemap(client) -> str:
    cache.clear()
    return client.get("/sitemap.xml").content.decode()


def test_index_only_with_enough_venues_and_sitemap(client):
    assert seo.MIN_INDEXABLE_VENUES == 5
    for n in range(seo.MIN_INDEXABLE_VENUES - 1):
        make(f"Venue {n}")
    make("Hidden Old", verified_days_ago=HIDE_DAYS + 1)  # не на сайте — не считается
    assert robots(page(client)) == "noindex, follow"
    assert "/zhivaya-muzyka/</loc>" not in sitemap(client)
    make("Venue 5", address="5 Main St, Orlando, FL 32801")
    html = page(client)
    assert robots(html).startswith("index") and 'rel="canonical" href="http://localhost:8000/zhivaya-muzyka/"' in html
    xml = sitemap(client)
    assert "/zhivaya-muzyka/</loc>" in xml and "/uk/zhivaya-muzyka/</loc>" not in xml  # перевода ещё нет
    data = [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)]
    items = next(d for d in data if d["@type"] == "ItemList")
    assert items["numberOfItems"] == 5
    # подтип LocalBusiness — только у заведения с адресом; где известен один город — Organization
    types = {i["item"]["name"]: i["item"]["@type"] for i in items["itemListElement"]}
    assert types["Venue 5"] == "BarOrPub" and types["Venue 0"] == "Organization"
    assert all("aggregateRating" not in i["item"] for i in items["itemListElement"])


def test_filtered_variants_and_forms_are_noindex(client):
    for n in range(seo.MIN_INDEXABLE_VENUES):
        make(f"Venue {n}")
    for url in ("/zhivaya-muzyka/?city=orlando", "/zhivaya-muzyka/?day=fri", "/zhivaya-muzyka/?genre=dzhaz",
                "/zhivaya-muzyka/?ru=1", "/zhivaya-muzyka/?utm_source=x"):
        assert robots(page(client, url)) == "noindex, follow", url
    assert robots(page(client, "/zhivaya-muzyka/dobavit/")).startswith("noindex")
    assert robots(page(client, "/zhivaya-muzyka/dobavit/spasibo/")).startswith("noindex")


def test_ukrainian_version_closed_until_translated(client):
    venues = [make(f"Venue {n}", description="Тихий бар у озера.") for n in range(seo.MIN_INDEXABLE_VENUES)]
    html = page(client, "/uk/zhivaya-muzyka/")
    assert robots(html) == "noindex, follow" and "Жива музика" in html
    assert '<link rel="alternate" hreflang="uk"' not in page(client)
    for venue in venues:
        venue.schedule_text_uk, venue.description_uk = "Пт і сб з 19:00", "Тихий бар біля озера."
        venue.save()
    html = page(client, "/uk/zhivaya-muzyka/")
    assert robots(html).startswith("index") and "Тихий бар біля озера." in html
    assert '<link rel="alternate" hreflang="uk"' in page(client)
    assert "/uk/zhivaya-muzyka/</loc>" in sitemap(client)


def test_translation_targets_include_venues():
    from core.translation import _targets

    labels = {t.model._meta.label for t in _targets()}
    assert {"livemusic.Venue", "livemusic.City"} <= labels


# --- навигация ---

def test_menu_footer_and_afisha_links(client):
    html = page(client, "/")
    assert 'href="/zhivaya-muzyka/"' in html and ">Живая музыка<" in html
    assert "Живая музыка в ресторанах и барах" in html  # подвал
    afisha = page(client, "/afisha/")
    assert 'href="/zhivaya-muzyka/"' in afisha
    assert 'href="/afisha/"' in page(client, "/zhivaya-muzyka/")
    assert 'href="/uk/zhivaya-muzyka/"' in page(client, "/uk/")


def test_top_menu_groups_sections(client):
    html = page(client, "/")
    nav = re.search(r'<nav class="topics".*?</nav>', html, re.S).group(0)
    assert nav.count('class="topics__menu"') == 2 and ">Куда сходить<" in nav and ">Полезное<" in nav
    for url in ("/afisha/", "/zhivaya-muzyka/", "/chto-posetit/", "/guides/", "/links/", "/obyavleniya/", "/deti/"):
        assert f'href="{url}"' in nav, url
    nav = re.search(r'<nav class="topics".*?</nav>', page(client, "/zhivaya-muzyka/"), re.S).group(0)
    assert re.search(r'topics__link--section is-current">Куда сходить', nav)  # раздел внутри группы — группа подсвечена
    assert 'href="/zhivaya-muzyka/" aria-current="page"' in nav
    assert "js/nav.js" in html


def test_no_adblock_trigger_class_names():
    """Блокировщики рекламы прячут блоки с классами ad-/ads/banner: в разделе таких нет."""
    from django.conf import settings

    files = [*(settings.BASE_DIR / "templates" / "livemusic").glob("*.html"),
             settings.BASE_DIR / "static" / "js" / "livemusic-near.js"]
    for path in files:
        for classes in re.findall(r'class="([^"]*)"', path.read_text(encoding="utf-8")):
            for name in classes.split():
                assert not re.match(r"(ad|ads)([-_]|$)|.*banner", name), f"{path.name}: {name}"
