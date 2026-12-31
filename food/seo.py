"""Индексация «Где поесть» — как у «Живой музыки» (docs/SEO_RULES.md): страница открыта для поиска и в sitemap,
только когда на сайте не меньше MIN_INDEXABLE ресторанов; варианты с фильтрами, форма и «спасибо» — noindex;
украинская версия открыта, когда переведены все рестораны на странице."""

from __future__ import annotations

import json

from django.conf import settings
from django.urls import reverse
from django.utils.translation import gettext as _

from .models import Cuisine, Restaurant

MIN_INDEXABLE = 5

SCHEMA_TYPES = {Cuisine.CAFE: "CafeOrCoffeeShop"}
PRICE_RANGE = {"1": "$", "2": "$$", "3": "$$$", "4": "$$$$"}


def page_state(on=None) -> dict:
    items = list(Restaurant.objects.visible(on))
    enough = len(items) >= MIN_INDEXABLE
    return {"ru": enough, "uk": enough and all(r.uk_ready for r in items)}


def is_indexable(state: dict, language: str, params) -> bool:
    return bool(state.get(language)) and not params


def absolute(path: str) -> str:
    return path if path.startswith("http") else f"{settings.SITE_URL}{path}"


def restaurant_schema(r: Restaurant) -> dict:
    """Без оценок и отзывов: только то, что есть в карточке.

    Restaurant и другие подтипы LocalBusiness Google принимает только с адресом (улица и дом). Ресторан, у
    которого известен один город, размечается как Organization — без свойств, которых у Organization нет
    (кухня, уровень цен, координаты)."""
    located = bool(r.address)
    data = {"@type": SCHEMA_TYPES.get(r.cuisine, "Restaurant") if located else "Organization", "name": r.name,
            "url": absolute(r.get_absolute_url())}
    if text := r.loc("description"):
        data["description"] = text
    if located and r.cuisine_label and r.cuisine not in ("drugaya", "kofe"):
        data["servesCuisine"] = str(r.cuisine_label)
    if located and r.price in PRICE_RANGE:
        data["priceRange"] = PRICE_RANGE[r.price]
    if r.phone:
        data["telephone"] = r.phone
    if r.city_id:
        address = {"@type": "PostalAddress", "addressLocality": r.city.name_en, "addressRegion": "FL",
                   "addressCountry": "US"}
        if r.address:
            address["streetAddress"] = r.address
        data["address"] = address
    if located and r.point_is_exact:
        data["geo"] = {"@type": "GeoCoordinates", "latitude": r.lat, "longitude": r.lng}
    if same_as := [url for url in (r.website, r.instagram, r.facebook) if url]:
        data["sameAs"] = same_as
    return data


def itemlist_jsonld(name: str, items) -> dict:
    return {"@context": "https://schema.org", "@type": "ItemList", "name": name, "numberOfItems": len(items),
            "itemListElement": [{"@type": "ListItem", "position": n, "item": restaurant_schema(r)}
                                for n, r in enumerate(items, start=1)]}


def breadcrumbs() -> list[tuple[str, str]]:
    return [(_("Главная"), reverse("news:home")), (_("Где поесть"), reverse("food:list"))]


def breadcrumbs_jsonld(crumbs) -> dict:
    return {"@context": "https://schema.org", "@type": "BreadcrumbList",
            "itemListElement": [{"@type": "ListItem", "position": n, "name": str(name), "item": absolute(url)}
                                for n, (name, url) in enumerate(crumbs, start=1)]}


def dumps(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
