"""Фильтры «Что посмотреть»: часть штата, город, жанр, «для детей», «на русском и украинском» — в строке запроса.

Фильтры — обычные ссылки (?region=yug&city=miami&genre=komediya&kids=1&ru=1), без JavaScript. Неверные значения
молча отбрасываются. Любой фильтр делает страницу вариантом с noindex (см. seo.is_indexable).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from django.db.models import Prefetch

from livemusic.models import City, Region

from .models import NEW_DAYS, Cinema, Film, Genre, Showing, Status


@dataclass
class Filters:
    region: str = ""
    city: City | None = None
    genre: str = ""
    kids: bool = False
    ru: bool = False

    @property
    def params(self) -> dict:
        out = {}
        if self.region:
            out["region"] = self.region
        if self.city:
            out["city"] = self.city.slug
        if self.genre:
            out["genre"] = self.genre
        if self.kids:
            out["kids"] = "1"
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
        if f.city and f.region and f.city.region != f.region:
            f.region = f.city.region
    if (genre := params.get("genre") or "") in Genre.values:
        f.genre = genre
    f.kids = params.get("kids") == "1"
    f.ru = params.get("ru") == "1"
    return f


def cinemas(f: Filters):
    """Опубликованные кинотеатры в выбранной части штата и городе."""
    qs = Cinema.objects.published().select_related("city")
    if f.region:
        qs = qs.filter(city__region=f.region)
    if f.city:
        qs = qs.filter(city=f.city)
    return qs.ordered()


def now_showing(on: date) -> list[Film]:
    """Все фильмы на сайте с показами в опубликованных кинотеатрах (film.current — свежие показы)."""
    current = (Showing.objects.current(on).filter(cinema__status=Status.PUBLISHED)
               .select_related("cinema", "cinema__city").order_by("cinema__city__order", "cinema__name"))
    films = list(Film.objects.now_showing(on).prefetch_related(Prefetch("showings", queryset=current,
                                                                        to_attr="current")))
    for film in films:
        film.first_in_florida = min((s.first_seen for s in film.current), default=on)
        film.is_new = (on - film.first_in_florida).days <= NEW_DAYS
    return films


def find(f: Filters, films: list[Film]) -> list[Film]:
    """Фильмы по фильтрам. У каждого — film.here: показы в выбранных кинотеатрах. Порядок: где больше идёт,
    потом новее."""
    allowed = None if not (f.region or f.city) else set(cinemas(f).values_list("pk", flat=True))
    out = []
    for film in films:
        if f.genre and f.genre not in (film.genres or []):
            continue
        if f.kids and not film.is_for_kids:
            continue
        here = [s for s in film.current if allowed is None or s.cinema_id in allowed]
        if f.ru:
            here = [s for s in here if film.is_slavic or _slavic_note(s.language_note)]
        if not here:
            continue
        film.here = here
        out.append(film)
    return sorted(out, key=lambda x: (-len(x.here), -x.first_in_florida.toordinal(), x.title.lower()))


def _slavic_note(note: str) -> bool:
    note = (note or "").lower()
    return any(word in note for word in ("русск", "украин", "russian", "ukrainian"))
