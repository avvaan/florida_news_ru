"""Постеры и трейлеры фильмов «Что посмотреть» — без ИИ и без бюджета.

Постер — картинка статьи англоязычной Википедии о фильме (её миниатюра на upload.wikimedia.org): статью
ищем по оригинальному названию и году и берём, только если название статьи совпало с фильмом, а в её
описании есть «film». Трейлер — ссылка на YouTube; ИИ, бывает, придумывает идентификаторы, поэтому
ссылку проверяем через oEmbed YouTube: такого видео нет — ссылку убираем. Без проверенного трейлера
на карточке ссылка на поиск трейлера на YouTube (Film.trailer_search_url).
"""

import logging
import re
from datetime import date, timedelta
from urllib.parse import parse_qs, urlparse

import requests

from .models import SHOWING_DAYS, Film, Status, title_key

log = logging.getLogger(__name__)

WIKI_API = "https://en.wikipedia.org/w/api.php"
OEMBED = "https://www.youtube.com/oembed"
POSTER_WIDTH = 400
RECHECK_DAYS = 7          # фильм без постера ищем снова через неделю: статья в Википедии может появиться позже
MAX_PER_RUN = 60
YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def youtube_id(url: str) -> str:
    parts = urlparse(url or "")
    host = parts.netloc.lower().removeprefix("www.").removeprefix("m.")
    if host == "youtu.be":
        candidate = parts.path.strip("/").split("/")[0]
    elif host in ("youtube.com", "youtube-nocookie.com"):
        if parts.path == "/watch":
            candidate = (parse_qs(parts.query).get("v") or [""])[0]
        else:
            match = re.match(r"/(?:embed|shorts|v|live)/([^/?#]+)", parts.path)
            candidate = match.group(1) if match else ""
    else:
        return ""
    return candidate if YOUTUBE_ID.fullmatch(candidate) else ""


def verify_trailer(url: str, session: requests.Session) -> str | None:
    """Проверенная ссылка https://www.youtube.com/watch?v=…; "" — видео нет; None — YouTube не ответил."""
    video = youtube_id(url)
    if not video:
        return ""
    canonical = f"https://www.youtube.com/watch?v={video}"
    try:
        resp = session.get(OEMBED, params={"url": canonical, "format": "json"}, timeout=15)
    except requests.RequestException as exc:
        log.warning("cinema: oEmbed %s: %s", video, exc)
        return None
    if resp.status_code in (400, 401, 403, 404):  # 401/403 — встраивание запрещено или видео приватное
        return ""
    if resp.status_code != 200:
        return None
    return canonical


def _bare_title(page_title: str) -> str:
    return re.sub(r"\s*\([^)]*\)\s*$", "", page_title)  # «Supergirl (2026 film)» → «Supergirl»


def find_poster(film: Film, session: requests.Session) -> str:
    """Миниатюра постера из статьи Википедии о фильме или ""."""
    title = film.original_title or film.title
    key = title_key(title)
    if not key:
        return ""
    query = f'{title} {film.year or ""} film'.strip()
    try:
        resp = session.get(WIKI_API, timeout=15, params={
            "action": "query", "format": "json", "formatversion": "2", "generator": "search",
            "gsrsearch": query, "gsrlimit": "6", "gsrnamespace": "0", "prop": "pageimages|description",
            "piprop": "thumbnail", "pithumbsize": str(POSTER_WIDTH), "redirects": "1",
            "pilicense": "any",  # постеры в Википедии несвободные: по умолчанию pageimages отдаёт только свободные
        })
        resp.raise_for_status()
        pages = (resp.json().get("query") or {}).get("pages") or []
    except (requests.RequestException, ValueError) as exc:
        log.warning("cinema: Википедия «%s»: %s", title, exc)
        return ""
    year = str(film.year or "")
    candidates = []
    for page in sorted(pages, key=lambda p: p.get("index", 99)):
        description = (page.get("description") or "").lower()
        thumb = (page.get("thumbnail") or {}).get("source", "")
        if not thumb or "film" not in description or title_key(_bare_title(page.get("title", ""))) != key:
            continue
        same_year = bool(year) and (year in description or year in page.get("title", ""))
        candidates.append((not same_year, page.get("index", 99), thumb))
    if not candidates:
        return ""
    best = min(candidates)
    if best[0] and len(candidates) > 1:  # несколько одноимённых фильмов, и ни один не того года — не гадаем
        return ""
    return best[2]


def films_to_check(on: date, force: bool = False):
    border = on - timedelta(days=SHOWING_DAYS)
    films = Film.objects.exclude(status=Status.ARCHIVED).filter(showings__last_seen__gte=border)
    if force:  # ручная перепроверка: фильмы без постера — даже проверенные сегодня
        films = films.filter(poster_url="")
    else:
        films = films.exclude(media_checked_at__gt=on - timedelta(days=RECHECK_DAYS))
    return films.distinct().order_by("media_checked_at", "pk")


def update_media(report, on: date, session: requests.Session | None = None, limit: int = MAX_PER_RUN,
                 force: bool = False) -> None:
    """Постеры и проверка трейлеров для фильмов в прокате. Карточку, проверенную редакцией, не переписываем:
    ей только добавляем постер, если его нет. force — заново искать постеры всем фильмам без постера."""
    from sources.fetch import make_session

    session = session or make_session()
    for film in films_to_check(on, force)[: limit * 3 if force else limit]:
        fields = ["media_checked_at"]
        if film.trailer_url and not film.reviewed:
            checked = verify_trailer(film.trailer_url, session)
            if checked is None:  # YouTube не ответил — проверим в следующий раз
                continue
            if checked != film.trailer_url:
                if not checked:
                    report.trailers_dropped.append(film)
                film.trailer_url = checked
                fields.append("trailer_url")
        if not film.poster_url:
            if poster := find_poster(film, session):
                film.poster_url = poster
                fields.append("poster_url")
                report.posters.append(film)
        film.media_checked_at = on
        film.save(update_fields=fields)
