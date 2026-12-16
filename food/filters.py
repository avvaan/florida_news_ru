"""Фильтры «Где поесть» — ссылки с параметрами (?occasion=svidanie&cuisine=italyanskaya&price=2&region=yug&city=miami&ru=1).

Без JavaScript; неверные значения молча отбрасываются; любой фильтр делает страницу вариантом с noindex.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from django.db.models import QuerySet

from livemusic.models import City, Region

from .models import OCCASION_CODES, Cuisine, Price, Restaurant


@dataclass
class Filters:
    occasion: str = ""
    region: str = ""
    city: City | None = None
    cuisine: str = ""
    price: str = ""
    ru: bool = False

    @property
    def params(self) -> dict:
        out = {}
        for name in ("occasion", "region"):
            if value := getattr(self, name):
                out[name] = value
        if self.city:
            out["city"] = self.city.slug
        for name in ("cuisine", "price"):
            if value := getattr(self, name):
                out[name] = value
        if self.ru:
            out["ru"] = "1"
        return out

    @property
    def is_empty(self) -> bool:
        return not self.params


def parse(params) -> Filters:
    f = Filters()
    if (occasion := params.get("occasion") or "") in OCCASION_CODES:
        f.occasion = occasion
    if (region := params.get("region") or "") in Region.values:
        f.region = region
    if slug := params.get("city"):
        f.city = City.objects.filter(is_active=True, slug=slug).first()
        if f.city and f.region and f.city.region != f.region:
            f.region = f.city.region
    if (cuisine := params.get("cuisine") or "") in Cuisine.values:
        f.cuisine = cuisine
    if (price := params.get("price") or "") in Price.values:
        f.price = price
    f.ru = params.get("ru") == "1"
    return f


def apply(queryset: QuerySet, f: Filters) -> QuerySet:
    qs = queryset
    if f.occasion:
        qs = qs.for_occasion(f.occasion)
    if f.region:
        qs = qs.filter(city__region=f.region)
    if f.city:
        qs = qs.filter(city=f.city)
    if f.cuisine:
        qs = qs.filter(cuisine=f.cuisine)
    if f.price:
        qs = qs.filter(price=f.price)
    if f.ru:
        qs = qs.filter(speaks_ru_uk=True)
    return qs


def find(f: Filters, on: date | None = None) -> QuerySet:
    return apply(Restaurant.objects.visible(on).select_related("city"), f).ordered()
