"""Блок «Куда сходить» и фестивали в афише: главная, рубрика «Афиша и события», /afisha/."""

import json
import re
from datetime import date
from unittest import mock

import pytest

from events.models import Event
from news import featured

pytestmark = pytest.mark.django_db

SLAVIC = "/afisha/festival-slavyanskoy-edy-2027-02-27/"
GEORGIAN = "/afisha/festival-gruzinskoy-kultury-2027-05-08/"
TODAY = date(2026, 10, 18)


def get(client, url):
    with mock.patch("news.featured.timezone.localdate", return_value=TODAY), \
         mock.patch("events.models.timezone.localdate", return_value=TODAY):
        return client.get(url).content.decode()


def test_festivals_on_home_and_events_topic(client):
    assert client.get("/topic/events/")["Location"] == "/afisha/"  # тема «Афиша» влита в раздел афиши
    home, topic = get(client, "/"), get(client, "/afisha/")
    for html in (home, topic):
        assert "Фестиваль славянской еды" in html and "Фестиваль грузинской культуры" in html
        assert f'href="{SLAVIC}"' in html and f'href="{GEORGIAN}"' in html  # карточки ведут в афишу
        assert 'href="https://slavicfoodfestival.com/ru/"' in html and "events/slavic-food-fest-480.webp" in html
        assert "slavicfoodfestival.com/ru/tickets/" not in html  # вход бесплатный: билетов нет, кнопка ведёт на программу
    assert topic.count('<section class="fests') == 1 and "fests--wide" in topic  # в афише — крупно, без дубля


def test_festivals_in_afisha_with_event_markup(client):
    assert Event.objects.published().filter(slug__in=featured.slugs()).count() == 3  # 2 фестиваля + ёлка-пикник (0011)
    listing = get(client, "/afisha/")
    assert "fests--wide" in listing and 'content="noindex' not in listing
    assert listing.count(f'href="{SLAVIC}"') == 2  # крупная карточка (фото и заголовок), в сетке «Все события» — нет
    page = get(client, SLAVIC)
    ld = [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)]
    event = next(d for d in ld if d.get("@type") == "Event")
    assert event["startDate"] == "2027-02-27T10:00" and event["location"]["address"]["addressLocality"] == "Лонгвуд"
    assert event["image"][0].endswith("/static/events/slavic-food-fest.jpg")
    assert "Миссия Святой Нины" in page and "https://slavicfoodfestival.com/ru/" in page
    assert "Reiter Park" in page and "Вход бесплатный" in page and "German American Society" not in page


def test_past_festival_hidden():
    assert [e.key for e in featured.upcoming(date(2027, 3, 1))] == ["georgian-festival-2027"]
    assert featured.upcoming(date(2027, 5, 9)) == []


def test_festivals_stay_on_top_of_imported_events(client):
    listing = get(client, "/afisha/")
    with mock.patch("events.models.timezone.localdate", return_value=TODAY):
        assert Event.objects.upcoming().count() == 33  # 2 фестиваля + 20 из таблицы + «Ёлка» (0006) + 9 из календаря (0007) + ёлка-пикник (0011)
    top, grid = listing.split("Все события", 1)
    assert "Фестиваль славянской еды" in top and "Фестиваль грузинской культуры" in top
    assert "Мумий Тролль" not in top and "Мумий Тролль" in grid and "Валерий Меладзе" in grid
    assert SLAVIC not in grid  # фестивали в общей сетке не дублируются
    page = get(client, "/afisha/the-hardkiss-tampa-2027-02-19/")
    assert "площадка уточняется" in page and "maps/search" not in page.split("<dt>Где</dt>", 1)[1][:300]


def test_play_featured_right_after_festivals():
    keys = [e.key for e in featured.upcoming(TODAY)]
    assert keys == ["elka-piknik-2026", "slavic-food-fest-2027", "georgian-festival-2027", "po-shchuchemu-veleniyu-2026"]
    play = featured.upcoming(TODAY)[3]
    assert play.starts is None and play.page_url.endswith("-2026-12-19/")


def test_folk_dance_calendar_events(client):
    """Фестивали из календаря floridafolkdancer.org: многодневные — с датой окончания, регион по городу."""
    folk = Event.objects.published().filter(reason__contains="floridafolkdancer.org")
    assert folk.count() == 9
    spiffs = folk.get(title__startswith="SPIFFS")
    assert spiffs.starts_on == date(2027, 3, 6) and spiffs.region.slug == "tampa"  # открытый день, не школьные
    assert folk.get(city="Форт-Майерс").region is None and folk.get(city="Форт-Майерс").price == ""
    jax = folk.get(city="Джексонвилл")
    assert (jax.starts_on, jax.ends_on, jax.region.slug) == (date(2026, 11, 13), date(2026, 11, 15), "jacksonville")
    assert not folk.filter(title__icontains="Machol").exists()
    with mock.patch("events.models.timezone.localdate", return_value=date(2026, 11, 14)):
        assert jax in Event.objects.upcoming()  # идёт прямо сейчас — ещё в афише
    assert "Super Greek Fest" in get(client, "/afisha/")
    page = get(client, jax.get_absolute_url())
    assert "добавила редакция" in page and "добавил организатор" not in page


def test_recommended_event_first_with_badge(client):
    """Рекомендуемое событие стоит первым и на всю ширину, с плашкой «Рекомендуем»; прошло — скрылось само."""
    listing = get(client, "/afisha/")
    top = listing.split("Все события", 1)[0]
    first = top.split('<article class="fest', 2)[1]
    assert first.startswith(" fest--recommended") and "Новогодняя ёлка-пикник" in first
    assert '<span class="fest__badge">Рекомендуем</span>' in first
    assert "events/novogodniy-ekspress-chudes-480.webp" in first and "Регистрация на подарки" in first
    assert top.count("fest__badge") == 1  # плашка только у рекомендуемого
    assert "Рекомендуем" in get(client, "/")  # и в блоке «Куда сходить» на главной
    assert "elka-piknik-2026" not in [e.key for e in featured.upcoming(date(2026, 12, 27))]
