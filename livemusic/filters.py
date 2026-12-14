"""Фильтры списка: город, день недели, жанр и «песни на русском и украинском» — в строке запроса.

Фильтры — обычные ссылки (?region=yug&city=miami&day=fri&genre=dzhaz&ru=1), без JavaScript. Неверные значения
молча отбрасываются. Любой фильтр делает страницу вариантом с noindex (см. seo.is_indexable).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, time

from django.db.models import QuerySet

from .models import DAY_CODES, STALE_DAYS, City, Genre, Region, Venue, day_code


@dataclass
class Filters:
    region: str = ""
    city: City | None = None
    day: str = ""
    genre: str = ""
    ru: bool = False

    @property
    def params(self) -> dict:
        out = {}
        if self.region:
            out["region"] = self.region
        if self.city:
            out["city"] = self.city.slug
        if self.day:
            out["day"] = self.day
        if self.genre:
            out["genre"] = self.genre
        if self.ru:
            out["ru"] = "1"
        return out

    @property
    def is_empty(self) -> bool:
        return not self.params


def parse(params) -> Filters:
    f = Filters()
    if (region := params.get("region") or "") in Region.values:
        f.region = region
    if slug := params.get("city"):
        f.city = City.objects.filter(is_active=True, slug=slug).first()
        if f.city and f.region and f.city.region != f.region:  # город из другой части штата — регион по городу
            f.region = f.city.region
    if (day := params.get("day") or "") in DAY_CODES:
        f.day = day
    if (genre := params.get("genre") or "") in Genre.values:
        f.genre = genre
    f.ru = params.get("ru") == "1"
    return f


def apply(queryset: QuerySet, f: Filters) -> QuerySet:
    qs = queryset
    if f.region:
        qs = qs.filter(city__region=f.region)
    if f.city:
        qs = qs.filter(city=f.city)
    if f.day:
        qs = qs.plays_on(f.day)
    if f.genre:
        qs = qs.filter(genre=f.genre)
    if f.ru:
        qs = qs.filter(ru_uk_music=True)
    return qs


def find(f: Filters, on: date | None = None) -> QuerySet:
    """Полный список: опубликованные и проверенные не больше HIDE_DAYS дней назад."""
    return apply(Venue.objects.visible(on).select_related("city"), f).ordered()


def tonight(f: Filters, on: date) -> list[Venue]:
    """«Сегодня вечером»: по расписанию играют в этот день недели, проверка свежая (≤ STALE_DAYS).

    Фильтры части штата, города, жанра и языка действуют и здесь; день — всегда сегодняшний. Сначала — с известным
    временем начала сегодня (из текста расписания, schedule.start_on), по времени.
    """
    from .schedule import start_on

    code = day_code(on)
    venues = list(apply(Venue.objects.visible(on).verified_since(STALE_DAYS, on).plays_on(code).select_related("city"), f))
    for venue in venues:  # время начала именно сегодня: из текста расписания, иначе «обычно начинается»
        venue.time_today = start_on(venue.schedule_text, code) or venue.starts_at
    return sorted(venues, key=lambda v: (v.time_today is None, v.time_today or time.min, v.name.lower()))
