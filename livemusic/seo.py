"""Индексация и разметка раздела «Живая музыка» (правила — docs/SEO_RULES.md).

- Страница раздела открыта для поиска и попадает в sitemap, только когда на ней не меньше
  MIN_INDEXABLE_VENUES заведений, видимых на сайте (опубликованы и проверены не больше HIDE_DAYS дней назад).
- Варианты с фильтрами (любой параметр в адресе), форма, «спасибо» и «сообщить об ошибке» — всегда noindex.
- Украинская версия (/uk/zhivaya-muzyka/) открыта, только когда переведены все заведения на странице.
"""

from __future__ import annotations

import json

from django.conf import settings
from django.urls import reverse
from django.utils.translation import gettext as _

from .models import Kind, Venue

# Сайт открывает списки для поиска от 3 материалов (SEO_RULES, раздел 1). Здесь карточки короткие и своих
# страниц у заведений нет, поэтому порог выше: страница должна реально помогать, а не быть заготовкой.
MIN_INDEXABLE_VENUES = 5

SCHEMA_TYPES = {
    Kind.RESTAURANT: "Restaurant",
    Kind.BAR: "BarOrPub",
    Kind.CAFE: "CafeOrCoffeeShop",
    Kind.BREWERY: "Brewery",
    Kind.LOUNGE: "BarOrPub",
}


def page_state(on=None) -> dict:
    """Открыта ли страница раздела для поиска: {"ru": bool, "uk": bool}. Общая для вью и sitemap."""
    venues = list(Venue.objects.visible(on))
    enough = len(venues) >= MIN_INDEXABLE_VENUES
    return {"ru": enough, "uk": enough and all(v.uk_ready for v in venues)}


def is_indexable(state: dict, language: str, params) -> bool:
    return bool(state.get(language)) and not params


def absolute(path: str) -> str:
    return path if path.startswith("http") else f"{settings.SITE_URL}{path}"


def venue_schema(venue: Venue) -> dict:
    """Без оценок, отзывов и цен: только то, что есть в карточке.

    LocalBusiness и его подтипы Google принимает только с адресом (улица и дом): заведение, у которого известен
    один город, размечается как Organization и без координат."""
    located = bool(venue.address)
    data = {"@type": SCHEMA_TYPES.get(venue.kind, "LocalBusiness") if located else "Organization",
            "name": venue.name, "url": absolute(venue.get_absolute_url())}
    if text := venue.loc("description"):
        data["description"] = text
    if venue.phone:
        data["telephone"] = venue.phone
    if venue.city_id:
        address = {"@type": "PostalAddress", "addressLocality": venue.city.name_en, "addressRegion": "FL",
                   "addressCountry": "US"}
        if venue.address:
            address["streetAddress"] = venue.address
        data["address"] = address
    if located and venue.point_is_exact:
        data["geo"] = {"@type": "GeoCoordinates", "latitude": venue.lat, "longitude": venue.lng}
    if same_as := [url for url in (venue.website, venue.instagram, venue.facebook) if url]:
        data["sameAs"] = same_as
    return data


def itemlist_jsonld(name: str, venues) -> dict:
    return {
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": name,
        "numberOfItems": len(venues),
        "itemListElement": [{"@type": "ListItem", "position": n, "item": venue_schema(v)}
                            for n, v in enumerate(venues, start=1)],
    }


def breadcrumbs() -> list[tuple[str, str]]:
    return [(_("Главная"), reverse("news:home")), (_("Живая музыка"), reverse("livemusic:list"))]


def breadcrumbs_jsonld(crumbs) -> dict:
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [{"@type": "ListItem", "position": n, "name": str(name), "item": absolute(url)}
                            for n, (name, url) in enumerate(crumbs, start=1)],
    }


def dumps(data: dict) -> str:
    """JSON для <script type="application/ld+json">: «</» экранируем, чтобы текст не закрыл тег."""
    return json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
