"""Индексация и разметка «Что посмотреть» (правила — docs/SEO_RULES.md).

- Страница раздела открыта для поиска и попадает в sitemap, только когда на ней не меньше MIN_INDEXABLE_FILMS
  фильмов. Варианты с фильмами (любой параметр в адресе), формы и «сообщить об ошибке» — noindex.
- Украинская версия открыта, только когда переведены все фильмы и кинотеатры на странице.
"""

from __future__ import annotations

from django.urls import reverse
from django.utils.translation import gettext as _

from livemusic.seo import absolute, breadcrumbs_jsonld, dumps  # noqa: F401 — общие помощники разметки

from .models import Cinema, Film

MIN_INDEXABLE_FILMS = 5


def page_state(on=None) -> dict:
    films = list(Film.objects.now_showing(on))
    enough = len(films) >= MIN_INDEXABLE_FILMS
    uk = enough and all(f.uk_ready for f in films) and all(c.uk_ready for c in Cinema.objects.published())
    return {"ru": enough, "uk": uk}


def is_indexable(state: dict, language: str, params) -> bool:
    return bool(state.get(language)) and not params


def movie_schema(film: Film) -> dict:
    data = {"@type": "Movie", "name": film.loc("title"), "url": absolute(film.get_absolute_url())}
    if film.original_title and film.original_title != film.title:
        data["alternateName"] = film.original_title
    if text := film.loc("description"):
        data["description"] = text
    if film.director:
        data["director"] = {"@type": "Person", "name": film.director}
    if film.year:
        data["dateCreated"] = str(film.year)
    if film.runtime_min:
        data["duration"] = f"PT{film.runtime_min // 60}H{film.runtime_min % 60}M"
    if film.rating:
        data["contentRating"] = f"MPA {film.rating}"
    if genres := film.genre_labels:
        data["genre"] = genres
    if film.poster_url:
        data["image"] = film.poster_url
    # Трейлер в разметку не кладём: VideoObject без thumbnailUrl и uploadDate Google считает ошибкой, а дату
    # загрузки трейлера мы не храним (есть только ссылка). На странице трейлер по-прежнему есть.
    return data


def itemlist_jsonld(name: str, films) -> dict:
    return {"@context": "https://schema.org", "@type": "ItemList", "name": name, "numberOfItems": len(films),
            "itemListElement": [{"@type": "ListItem", "position": n, "item": movie_schema(f)}
                                for n, f in enumerate(films, start=1)]}


def breadcrumbs() -> list[tuple[str, str]]:
    return [(_("Главная"), reverse("news:home")), (_("Что посмотреть"), reverse("cinema:list"))]
