"""Бот «Что посмотреть» (команда cinema_collect, утром; репертуар кинотеатра — раз в CHECK_EVERY_DAYS дня).

1. Репертуар. Для каждого кинотеатра (кроме архива; сначала давно не сверенные) бот читает страницу сеансов на
   сайте кинотеатра (showtimes_url, иначе website) — с честным User-Agent и с уважением к robots.txt. ИИ вынимает
   из текста фильмы, сеансы и форматы. Название каждого фильма ДОСЛОВНО должно быть в тексте страницы — иначе
   фильм отбрасывается (защита от выдумок). Найденное обновляет репертуар (Showing.last_seen = сегодня).
   Сайт не открылся или фильмов на нём не видно (у сетей AMC, Regal, Cinemark сеансы обычно подгружаются скриптом) —
   бот ищет репертуар этого кинотеатра поиском; такие показы помечены «по данным поиска», с источником.
2. Фильмы. Новый фильм бот заводит по оригинальному названию и сам собирает о нём описание по-русски и интересные
   факты через веб-поиск. У каждого факта — ссылка на источник; факты без источника отбрасываются. Есть описание и
   не меньше MIN_FACTS фактов — фильм публикуется сразу (CINEMA_AUTOPUBLISH_FILMS, как «Где поесть»), с пометкой
   «не проверено редакцией» в админке; иначе остаётся черновиком.
3. Новые кинотеатры: несколько поисковых запросов по городам по очереди. Найденное — черновики (origin=bot):
   публикует редактор.

Поиск — social.collectors.search_web: DeepSeek Flash со встроенным веб-поиском, запасные — Claude и Perplexity.
Расходы — строка «что посмотреть: кино» в «Расходах на ИИ», не больше CINEMA_BUDGET_PER_DAY долларов в день
и никогда сверх общего дневного бюджета сайта.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from urllib.parse import urlparse
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.utils import timezone
from pydantic import BaseModel, Field

from livemusic.collector import BotError, fetch_page, normalize
from livemusic.collector import is_own_site as _is_own_site
from livemusic.importer import normalize_url
from livemusic.models import City
from pipeline.models import AICall

from . import models
from .models import MIN_FACTS, Cinema, Film, Genre, Origin, Rating, RepertoireCheck, Showing, Status, title_key

log = logging.getLogger(__name__)

PURPOSE = AICall.Purpose.CINEMA
MAX_CINEMAS_PER_RUN = 40         # кинотеатров за утренний проход
CHECK_EVERY_DAYS = 3             # репертуар кинотеатра сверяем раз в столько дней (считая и неудачные попытки)
MAX_ENRICH_PER_RUN = 15          # фильмов, о которых бот соберёт описание и факты за проход
MAX_ENRICH_ATTEMPTS = 3          # после стольких неудач фильм ждёт редакцию
DISCOVER_QUERIES_PER_RUN = 2     # поисковых запросов на новые кинотеатры за проход
MAX_FILMS_PER_CINEMA = 40
PAGE_CHARS = 14_000
# Чужие сайты о кино: продажа билетов, базы фильмов. Это не сайт кинотеатра — как «свой сайт» не принимаем.
TICKET_HOSTS = ("fandango.", "atomtickets.", "moviefone.", "imdb.", "rottentomatoes.", "showtimes.com",
                "boxofficemojo.", "themoviedb.", "letterboxd.", "metacritic.", "movietickets.")
FILM_WORDS = re.compile(r"showtime|now playing|now showing|movie|film|tickets|rated|pg-13|\bpg\b|\br\b|imax|3d|"
                        r"\b\d{1,2}:\d{2}\s*(am|pm)?|сеанс|фильм|кино", re.I)


# --- Бюджет ------------------------------------------------------------------

def spent_today() -> Decimal:
    return AICall.objects.today().filter(purpose=PURPOSE).total_cost()


def budget_left() -> bool:
    from pipeline.budget import current_budget

    if spent_today() >= Decimal(settings.CINEMA_BUDGET_PER_DAY):
        return False
    return not current_budget().money_exceeded


# --- Ссылки ------------------------------------------------------------------

def host(url: str) -> str:
    return url.split("://", 1)[-1].split("/", 1)[0].lower().removeprefix("www.")


def is_ticket_site(url: str) -> bool:
    h = host(url)
    return any(h.startswith(t) or f".{t}" in f".{h}" for t in TICKET_HOSTS)


def is_own_site(url: str) -> bool:
    return _is_own_site(url) and not is_ticket_site(url)


def clean_url(value) -> str:
    value = value.strip() if isinstance(value, str) else ""
    if not value.startswith(("http://", "https://")):
        return ""
    try:
        URLValidator()(value)
    except ValidationError:
        return ""
    return value[:500]


def read_url(cinema: Cinema) -> str:
    """Страница, которую читает бот: страница сеансов на сайте кинотеатра, иначе сам сайт."""
    return next((url for url in (cinema.showtimes_url, cinema.website) if url and is_own_site(url)), "")


def focus(text: str, limit: int = PAGE_CHARS) -> str:
    """Длинная страница → строки рядом со словами про кино и временем сеансов."""
    if len(text) <= limit:
        return text
    lines = text.split("\n")
    keep = set()
    for n, line in enumerate(lines):
        if FILM_WORDS.search(line):
            keep.update(range(max(0, n - 2), min(len(lines), n + 3)))
    return ("\n".join(lines[n] for n in sorted(keep)) or text)[:limit]


def parse_json(text: str) -> dict:
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        return {}
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _str(value, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


# --- 1. Репертуар со страницы кинотеатра ------------------------------------

class PageFilm(BaseModel):
    title_on_page: str = Field(default="", description="Название фильма ДОСЛОВНО, как на странице")
    original_title: str = Field(default="", description="Название фильма в американском прокате (английское)")
    times_text: str = Field(default="", description="Сеансы коротко: «пт–вс 12:40, 16:10, 19:30»")
    formats: str = Field(default="", description="IMAX, 3D, Dolby — только если указаны")
    language_note: str = Field(default="", description="Язык показа, только если указан: «на русском», «с субтитрами»")


class PageRepertoire(BaseModel):
    is_showtimes_page: bool = Field(default=False, description="На странице репертуар или сеансы этого кинотеатра")
    films: list[PageFilm] = Field(default_factory=list)


EXTRACT_SYSTEM = """Ты помогаешь редакции русскоязычного сайта о Флориде собирать репертуар кинотеатров.
Тебе дают текст страницы с сайта кинотеатра. Перечисли фильмы, которые в нём сейчас идут или на которые продают
билеты на ближайшие дни.

Правила:
- Только то, что написано на странице. Ничего не додумывай.
- title_on_page — название ДОСЛОВНО, как на странице (без изменений). Без него фильм не принимается.
- original_title — то же название без пометок формата (без «IMAX», «3D», «(2026)»).
- times_text — сеансы по-русски коротко: дни и время в 24-часовом формате, как на странице; нет — пусто.
- formats — IMAX, 3D, Dolby Cinema, 4DX и т. п., если указаны; иначе пусто.
- language_note — язык показа по-русски, ТОЛЬКО если он указан («на русском», «на испанском с субтитрами»).
- Не включай рекламу, концерты-трансляции без названия, «скоро» (coming soon) без сеансов.
- Если это не страница репертуара — is_showtimes_page=false и пустой список."""


def ask_repertoire(cinema: Cinema, url: str, text: str) -> PageRepertoire:
    from pipeline.ai import ask

    city = cinema.city.name_en if cinema.city_id else "Florida"
    user = f"Кинотеатр: {cinema.name} ({city}).\nСтраница: {url}\n\n{text}"
    return ask(purpose=PURPOSE, model=settings.AI_CLASSIFIER_MODEL, system=EXTRACT_SYSTEM, user=user,
               output=PageRepertoire, max_tokens=4000)


SEARCH_REPERTOIRE = """Ты помогаешь редакции русскоязычного сайта о Флориде собрать репертуар кинотеатра.
Найди, какие фильмы СЕЙЧАС идут в указанном кинотеатре (на этой неделе). Ищи на сайте кинотеатра и на сайтах
продажи билетов. Не выдумывай: если не нашёл — верни пустой список. Название — как в американском прокате.
Верни только JSON без пояснений и без markdown:
{"films": [{"title": "...", "year": 2026}], "source_url": "https://страница, где ты это нашёл"}"""


def search_repertoire(cinema: Cinema) -> tuple[list[dict], str]:
    from social.collectors import CollectorError, response_text, search_web

    city = cinema.city.name_en if cinema.city_id else ""
    query = f"movies now playing and showtimes this week at {cinema.name}, {city}, Florida"
    try:
        data = search_web(instructions=SEARCH_REPERTOIRE, query=query, purpose=PURPOSE,
                          first=settings.CINEMA_SEARCH_PROVIDER)
    except CollectorError as exc:
        raise BotError(str(exc)) from exc
    parsed = parse_json(response_text(data))
    films = [f for f in parsed.get("films") or [] if isinstance(f, dict)]
    return films, clean_url(parsed.get("source_url"))


@dataclass
class Report:
    from_site: list = field(default_factory=list)
    from_search: list = field(default_factory=list)
    failed: list = field(default_factory=list)
    new_films: list = field(default_factory=list)
    enriched: list = field(default_factory=list)
    published: list = field(default_factory=list)
    new_cinemas: list = field(default_factory=list)
    posters: list = field(default_factory=list)
    trailers_dropped: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def summary(self) -> str:
        return (f"репертуар с сайта: {len(self.from_site)}, по поиску: {len(self.from_search)}, "
                f"не прочитали: {len(self.failed)}, новых фильмов: {len(self.new_films)}, "
                f"описаний собрано: {len(self.enriched)} (опубликовано: {len(self.published)}), "
                f"новых кинотеатров: {len(self.new_cinemas)}, постеров: {len(self.posters)}, "
                f"неверных трейлеров убрано: {len(self.trailers_dropped)}")


def film_for(original_title: str, year=None, report: Report | None = None) -> Film | None:
    """Фильм по оригинальному названию: найденный или новый черновик (описание соберёт enrich)."""
    title = _str(original_title, 200)
    key = title_key(title)
    if not key:
        return None
    film = Film.objects.filter(match_key=key).order_by("-year", "pk").first()
    if film:
        return film
    film = Film(title=title, original_title=title, origin=Origin.BOT, status=Status.DRAFT,
                year=year if isinstance(year, int) and 1900 < year < 2100 else None)
    film.save()
    if report is not None:
        report.new_films.append(film)
    return film


def record_showing(cinema: Cinema, film: Film, on: date, method: str, source: str, *, times: str = "",
                   formats: str = "", language: str = "") -> Showing:
    showing, created = Showing.objects.get_or_create(cinema=cinema, film=film,
                                                     defaults={"first_seen": on, "last_seen": on})
    if not created and showing.last_seen < on - timedelta(days=models.SHOWING_DAYS):
        showing.first_seen = on  # фильм вернулся в прокат после перерыва
    # Данные с сайта кинотеатра не затираем находкой поиска: поиск только продлевает показ.
    if method == Showing.Method.SEARCH and not created and showing.method == Showing.Method.SITE:
        showing.last_seen = on
        showing.save(update_fields=["last_seen", "first_seen"])
        return showing
    showing.last_seen, showing.method, showing.source_url = on, method, source[:500]
    showing.times_text, showing.formats, showing.language_note = times[:300], formats[:100], language[:100]
    showing.save()
    return showing


def check_cinema(cinema: Cinema, session, robots, report: Report, on: date) -> RepertoireCheck:
    """Репертуар одного кинотеатра: сначала сайт, не вышло — поиск."""
    url = read_url(cinema)
    site_note = "нет своего сайта со страницей сеансов"
    if url:
        check = RepertoireCheck(cinema=cinema, method=RepertoireCheck.Method.SITE, url=url)
        try:
            text = focus(fetch_page(url, session, robots))
        except BotError as exc:
            site_note = str(exc)
        else:
            check.page_hash = hashlib.sha1(text.encode()).hexdigest()
            found = ask_repertoire(cinema, url, text)
            page = normalize(text)
            accepted = []
            for item in found.films[:MAX_FILMS_PER_CINEMA] if found.is_showtimes_page else []:
                on_page = _str(item.title_on_page, 200)
                if not on_page or normalize(on_page) not in page:
                    continue  # названия нет на странице — ИИ мог его выдумать
                if film := film_for(item.original_title or on_page, report=report):
                    record_showing(cinema, film, on, Showing.Method.SITE, url, times=_str(item.times_text, 300),
                                   formats=_str(item.formats, 100), language=_str(item.language_note, 100))
                    accepted.append({"title": on_page, "film": film.pk, "times": _str(item.times_text, 300)})
            if accepted:
                check.result, check.found = RepertoireCheck.Result.OK, accepted
                check.save()
                cinema.last_checked_at, cinema.checked_on_site = on, True
                cinema.save(update_fields=["last_checked_at", "checked_on_site", "updated_at"])
                report.from_site.append(cinema)
                return check
            site_note = "на странице не нашли фильмов (возможно, сеансы подгружаются скриптом)"
            check.result, check.note = RepertoireCheck.Result.NO_INFO, site_note
            check.save()
        if not check.pk:
            check.result, check.note = RepertoireCheck.Result.FAILED, site_note
            check.save()
    # Запасной путь — поиск.
    check = RepertoireCheck(cinema=cinema, method=RepertoireCheck.Method.SEARCH)
    if not budget_left():
        check.result, check.note = RepertoireCheck.Result.FAILED, "поиск пропущен: исчерпан дневной бюджет бота"
        check.save()
        report.failed.append(cinema)
        return check
    try:
        films, source = search_repertoire(cinema)
    except BotError as exc:
        check.result, check.note = RepertoireCheck.Result.FAILED, f"поиск: {exc}"[:1000]
        check.save()
        report.failed.append(cinema)
        return check
    check.url = source
    accepted = []
    if source:  # без источника находку поиска не принимаем: нечем перепроверить
        for item in films[:MAX_FILMS_PER_CINEMA]:
            if film := film_for(item.get("title"), item.get("year"), report=report):
                record_showing(cinema, film, on, Showing.Method.SEARCH, source)
                accepted.append({"title": _str(item.get("title"), 200), "film": film.pk})
    if accepted:
        check.result, check.found = RepertoireCheck.Result.OK, accepted
        check.note = f"С сайта не прочитали ({site_note}) — репертуар по данным поиска"
        check.save()
        cinema.last_checked_at, cinema.checked_on_site = on, False
        cinema.save(update_fields=["last_checked_at", "checked_on_site", "updated_at"])
        report.from_search.append(cinema)
    else:
        check.result = RepertoireCheck.Result.NO_INFO
        check.note = "поиск не нашёл репертуар с источником" + (f"; сайт: {site_note}" if url else "")
        check.save()
        report.failed.append(cinema)
    return check


def check_cinemas(report: Report, on: date, limit: int = MAX_CINEMAS_PER_RUN, say=print,
                  only: list[int] | None = None) -> None:
    """Сверка репертуара. only — id кинотеатров для ручной проверки: сверяются и сегодня уже сверенные."""
    from django.db.models import F

    from sources.fetch import RobotsCache, make_session

    session = make_session()
    robots = RobotsCache(session)
    cinemas = Cinema.objects.exclude(status=Status.ARCHIVED).select_related("city")
    if only:
        cinemas = cinemas.filter(pk__in=only)
    else:  # утренний проход: только те, кого не сверяли (и не пытались) CHECK_EVERY_DAYS дней
        # запас в полдня — чтобы проверка, сделанная чуть позже утреннего запуска, не сдвигала цикл на день
        tried = timezone.now() - timedelta(days=CHECK_EVERY_DAYS) + timedelta(hours=12)
        cinemas = (cinemas.exclude(last_checked_at__gt=on - timedelta(days=CHECK_EVERY_DAYS))
                   .exclude(checks__created_at__gte=tried))
    cinemas = cinemas.order_by(F("last_checked_at").asc(nulls_first=True), "pk")
    for n, cinema in enumerate(cinemas):
        if n >= limit:
            report.notes.append(f"сверка остановлена на лимите {limit} кинотеатров за проход")
            break
        if not budget_left():
            report.notes.append("сверка остановлена: исчерпан дневной бюджет бота")
            break
        try:
            check_cinema(cinema, session, robots, report, on)
        except Exception as exc:  # noqa: BLE001 — ошибка на одном кинотеатре не роняет проход
            log.warning("cinema: %s: %s", cinema, exc)
            RepertoireCheck.objects.create(cinema=cinema, url=read_url(cinema), result=RepertoireCheck.Result.FAILED,
                                           note=f"ошибка: {exc}"[:1000])
            report.failed.append(cinema)
            say(f"! {cinema.name}: {exc}")


# --- 2. Описание и интересные факты о фильме ----------------------------------

ENRICH_INSTRUCTIONS = f"""Ты — редактор раздела «Что посмотреть» русскоязычного сайта о Флориде. Найди в сети
сведения о фильме, который сейчас идёт в кинотеатрах США, и подготовь карточку для зрителей.

Правила:
- Только проверяемые сведения из надёжных источников (сайт прокатчика, Википедия, IMDb, крупные киноиздания).
  Не знаешь — оставь поле пустым. Ничего не выдумывай.
- title_ru — название в русском прокате; если фильм в России не выходил — короткий понятный перевод.
- description — 3–4 предложения по-русски СВОИМИ СЛОВАМИ: о чём фильм (завязка, без спойлеров), кто снял и кто
  играет, чем он примечателен. Без рекламных превосходных степеней («лучший», «шедевр»).
- facts — от 3 до 5 интересных фактов по-русски: съёмки, история создания, рекорды, награды, отсылки, кастинг.
  Каждый факт — одно-два предложения и ОБЯЗАТЕЛЬНО ссылка на страницу-источник (source), где он написан.
  Факт без источника не нужен. Не повторяй описание.
- genres — коды: {", ".join(Genre.values)}; первым — основной.
- rating — рейтинг MPA: {", ".join(Rating.values)}; не знаешь — пусто.
- language — код языка оригинала (en, ru, uk, es, fr, ja, ko…).
- trailer_url — официальный трейлер на YouTube, только если нашёл точную ссылку.
Верни только JSON без пояснений и без markdown:
{{"title_ru": "...", "original_title": "...", "year": 2026, "runtime_min": 120, "rating": "PG-13",
"genres": ["fantastika"], "director": "...", "cast": "Актёр 1, Актёр 2, Актёр 3", "countries": "США",
"language": "en", "description": "...", "facts": [{{"text": "...", "source": "https://..."}}],
"trailer_url": "https://www.youtube.com/watch?v=..."}}"""


def search_film(film: Film) -> dict:
    from social.collectors import CollectorError, response_text, search_web

    year = f" ({film.year})" if film.year else ""
    query = f"movie «{film.original_title}»{year} now in theaters: plot, director, cast, trivia, behind the scenes"
    try:
        data = search_web(instructions=ENRICH_INSTRUCTIONS, query=query, purpose=PURPOSE,
                          first=settings.CINEMA_SEARCH_PROVIDER)
    except CollectorError as exc:
        raise BotError(str(exc)) from exc
    return parse_json(response_text(data))


def _int(value, low: int, high: int) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if low <= number <= high else None


def clean_film_data(data: dict) -> dict:
    """Ответ поиска → поля фильма. Факты без источника-ссылки отбрасываются."""
    facts, seen = [], set()
    for item in data.get("facts") or []:
        if not isinstance(item, dict):
            continue
        text, source = _str(item.get("text"), 500), clean_url(item.get("source"))
        if len(text) >= 25 and source and text.lower() not in seen:
            seen.add(text.lower())
            facts.append({"text": text, "source": source})
    trailer = clean_url(data.get("trailer_url"))
    if trailer and host(trailer) not in ("youtube.com", "youtu.be", "m.youtube.com"):
        trailer = ""
    rating = _str(data.get("rating"), 6).upper()
    language = _str(data.get("language"), 8).lower()
    return {
        "title": _str(data.get("title_ru"), 200),
        "year": _int(data.get("year"), 1900, 2100),
        "runtime_min": _int(data.get("runtime_min"), 20, 400),
        "rating": rating if rating in Rating.values else "",
        "genres": [g for g in dict.fromkeys(data.get("genres") or []) if g in Genre.values][:4],
        "director": _str(data.get("director"), 200),
        "cast": _str(data.get("cast"), 300),
        "countries": _str(data.get("countries"), 120),
        "language": language if re.fullmatch(r"[a-z]{2,3}", language) else "",
        "description": (data.get("description") or "").strip()[:1500] if isinstance(data.get("description"), str)
        else "",
        "facts": facts[:6],
        "trailer_url": trailer,
    }


def apply_film_data(film: Film, data: dict, now=None) -> bool:
    """Заполняет карточку фильма найденным (проверенную редакцией не трогаем). True — фильм готов к публикации."""
    if not film.reviewed:  # пока редактор не проверил — бот может переписать своё
        if data.get("trailer_url") and data["trailer_url"] != film.trailer_url:
            film.media_checked_at = None  # новую ссылку на трейлер проверит update_media
        for name in ("title", "description", "director", "cast", "countries", "language", "rating", "trailer_url"):
            if data.get(name):
                setattr(film, name, data[name])
        for name in ("year", "runtime_min"):
            if data.get(name):
                setattr(film, name, data[name])
        if data.get("genres"):
            film.genres = data["genres"]
        if data.get("facts"):
            film.facts = data["facts"]
    ready = bool(film.description and len(film.description) >= 100 and len(film.facts or []) >= MIN_FACTS)
    # Не хватило описания или фактов — бот попробует ещё (до MAX_ENRICH_ATTEMPTS раз), потом решает редакция.
    film.enriched_at = (now or timezone.now()) if ready or film.enrich_attempts >= MAX_ENRICH_ATTEMPTS else None
    if ready and film.status == Status.DRAFT and film.origin == Origin.BOT and settings.CINEMA_AUTOPUBLISH_FILMS:
        film.status = Status.PUBLISHED
    film.save()
    return ready


def enrich_films(report: Report, on: date, limit: int = MAX_ENRICH_PER_RUN) -> None:
    """Описание и факты — для фильмов, которые сейчас в репертуаре, а описания ещё нет."""
    border = on - timedelta(days=models.SHOWING_DAYS)
    films = (Film.objects.filter(enriched_at__isnull=True, enrich_attempts__lt=MAX_ENRICH_ATTEMPTS,
                                 showings__last_seen__gte=border).exclude(status=Status.ARCHIVED)
             .distinct().order_by("created_at"))
    for film in films[:limit]:
        if not budget_left():
            report.notes.append("описания фильмов: исчерпан дневной бюджет бота")
            break
        film.enrich_attempts += 1
        try:
            data = clean_film_data(search_film(film))
        except BotError as exc:
            film.save(update_fields=["enrich_attempts"])
            report.notes.append(f"«{film.original_title}»: {exc}"[:300])
            continue
        if not data["description"]:
            film.save(update_fields=["enrich_attempts"])
            report.notes.append(f"«{film.original_title}»: поиск не дал описания")
            continue
        was = film.status
        apply_film_data(film, data)
        report.enriched.append(film)
        if was != Status.PUBLISHED and film.status == Status.PUBLISHED:
            report.published.append(film)


# --- 3. Новые кинотеатры ------------------------------------------------------

DISCOVER_INSTRUCTIONS = """Ты помогаешь редакции русскоязычного сайта о Флориде составить список кинотеатров.
Найди по запросу реально работающие кинотеатры (сетевые и независимые). Для каждого — официальный сайт
кинотеатра (для сетей — страница этого кинотеатра на сайте сети), не Fandango, не IMDb, не соцсеть и не
путеводитель. Не выдумывай: адрес не знаешь — оставь пустым. В "city" — город, где кинотеатр стоит
(по адресу). Не больше {limit} кинотеатров.
Верни только JSON без пояснений и без markdown:
{"cinemas": [{"name": "...", "chain": "AMC|Regal|Cinemark|...|", "city": "Orlando", "address": "...",
"website": "https://...", "showtimes_url": "https://..."}]}"""


# Ручной поиск по городам (POST /api/v1/cinema/collect/ {"discover": […]}): все кинотеатры или только крупные.
DISCOVER_ALL = ("all movie theaters and cinemas in and around {city}, Florida: every chain multiplex (AMC, Regal, "
                "Cinemark, Cinépolis, Studio Movie Grill, Touchstar, Epic, CMX, Marcus) and every independent, "
                "art-house and dine-in cinema")
DISCOVER_MAJOR = ("the largest movie theaters in {city}, Florida: big chain multiplexes (AMC, Regal, Cinemark, "
                  "Cinépolis, CMX, Epic) and IMAX or premium large-format screens")
DISCOVER_LIMIT = {"all": 20, "major": 6}


def city_queries(cities, mode: str = "all") -> list[tuple[str, "City"]]:
    template = DISCOVER_MAJOR if mode == "major" else DISCOVER_ALL
    return [(template.format(city=c.name_en), c) for c in cities]


def search_queries(on: date) -> list[str]:
    cities = list(City.objects.filter(is_active=True).values_list("name_en", flat=True))
    queries = [f"movie theaters and cinemas in {city}, Florida" for city in cities]
    queries.append("cinemas in Florida that screen Russian or Ukrainian language films")
    if not queries:
        return []
    start = (on.toordinal() * DISCOVER_QUERIES_PER_RUN) % len(queries)
    return [queries[(start + n) % len(queries)] for n in range(min(DISCOVER_QUERIES_PER_RUN, len(queries)))]


def _city(value) -> City | None:
    key = value.strip().lower() if isinstance(value, str) else ""
    key = re.sub(r",?\s*(fl|florida)$", "", key).strip()
    return next((c for c in City.objects.filter(is_active=True) if key in (c.name_en.lower(), c.name.lower(), c.slug)),
                None)


# Приписки, которыми поиск по-разному называет один кинотеатр: «… and XD», «… & IMAX», «… with Epic XL», «12».
NAME_NOISE = re.compile(r"\b(and|with|at|of|the|xd|imax|rpx|screenx|4dx|dbox|epic xl|xl|dine in|dine|"
                        r"luxury|cinemas?|theatres?|theaters?|movies?|grill|\d+)\b")


def cinema_key(name: str) -> str:
    value = re.sub(r"[^a-z0-9]+", " ", title_key(name.replace("&", " and ")))
    return " ".join(NAME_NOISE.sub(" ", value).split())


def find_existing(name: str, city: City, website: str) -> Cinema | None:
    """Тот же кинотеатр в любом городе: поиск по соседним городам возвращает один и тот же кинотеатр.

    Совпадение — та же страница кинотеатра (не главная сети) и общее слово в названии, или то же название без
    приписок.
    """
    key = cinema_key(name)
    if website and urlparse(website).path.strip("/"):
        target, words = normalize_url(website), set(key.split()[1:])  # первое слово — обычно сеть
        for cinema in Cinema.objects.exclude(website=""):
            # у сети бывает одна страница на все кинотеатры — нужно ещё общее слово в названии, кроме сети
            if normalize_url(cinema.website) == target and words & set(cinema_key(cinema.name).split()[1:]):
                return cinema
    if not key:
        return Cinema.objects.filter(name__iexact=name, city=city).first()
    return next((c for c in Cinema.objects.only("pk", "name") if cinema_key(c.name) == key), None)


def cinema_from_search(raw: dict, query: str, on: date, near: City | None = None) -> Cinema | None:
    """near — город запроса: кинотеатр в пригороде, которого нет в справочнике, относим к нему."""
    name, city = _str(raw.get("name"), 160), _city(raw.get("city")) or near
    website, showtimes = clean_url(raw.get("website")), clean_url(raw.get("showtimes_url"))
    if not name or city is None or not is_own_site(website):
        return None
    if showtimes and not is_own_site(showtimes):
        showtimes = ""
    if find_existing(name, city, website):
        return None
    cinema = Cinema(name=name, city=city, website=website, showtimes_url=showtimes, chain=_str(raw.get("chain"), 60),
                    address=_str(raw.get("address"), 200), status=Status.DRAFT, origin=Origin.BOT,
                    editor_note=f"Найдено ботом через поиск {on:%d.%m.%Y} (запрос: «{query}»). Проверьте адрес, "
                                "сайт и страницу сеансов перед публикацией.")
    cinema.save()
    return cinema


def discover(report: Report, on: date, cities=None, mode: str = "all", say=print) -> None:
    """Поиск новых кинотеатров. Утром — по 2 запроса по кругу городов; cities — ручной поиск по этим городам."""
    if cities:
        queries, limit = city_queries(cities, mode), DISCOVER_LIMIT.get(mode, 20)
    else:
        queries, limit = [(q, None) for q in search_queries(on)], 10
    instructions = DISCOVER_INSTRUCTIONS.replace("{limit}", str(limit))
    from social.collectors import CollectorError, response_text, search_web

    for query, near in queries:
        if not budget_left():
            report.notes.append("поиск кинотеатров: исчерпан дневной бюджет бота")
            break
        try:
            data = search_web(instructions=instructions, query=query, purpose=PURPOSE,
                              first=settings.CINEMA_SEARCH_PROVIDER)
        except CollectorError as exc:
            report.notes.append(f"поиск «{query}»: {exc}"[:300])
            continue
        found = 0
        for raw in (parse_json(response_text(data)).get("cinemas") or [])[:limit]:
            if isinstance(raw, dict) and (cinema := cinema_from_search(raw, query, on, near)):
                report.new_cinemas.append(cinema)
                found += 1
        if near is not None:
            say(f"  поиск: {near.name} — новых кинотеатров {found}")


def has_search_key() -> bool:
    return bool(settings.DEEPSEEK_API_KEY or settings.ANTHROPIC_API_KEY or settings.PERPLEXITY_API_KEY)


def run(*, check: bool = True, enrich: bool = True, search: bool = True, limit: int = MAX_CINEMAS_PER_RUN,
        say=print, only: list[int] | None = None, discover_cities=None, discover_mode: str = "all",
        recheck_media: bool = False) -> Report:
    on = models.today()
    report = Report()
    if not has_search_key():
        report.notes.append("нет ключа ни DeepSeek, ни Anthropic, ни Perplexity: поиск недоступен")
    if discover_cities and has_search_key():  # ручной поиск — сначала: найденное сразу и сверяется
        discover(report, on, cities=discover_cities, mode=discover_mode, say=say)
    if check:
        check_cinemas(report, on, limit, say, only=only)
    if enrich and has_search_key():
        enrich_films(report, on)
    if enrich or recheck_media:  # постеры и проверка трейлеров — без ИИ, бюджет не тратят
        from .media import update_media

        try:
            update_media(report, on, force=recheck_media)
        except Exception as exc:  # noqa: BLE001 — постеры не должны ронять проход
            log.warning("cinema: постеры: %s", exc)
            report.notes.append(f"постеры и трейлеры: {exc}"[:300])
    if search and not discover_cities and has_search_key():
        discover(report, on, say=say)
    return report


def resolve_cities(codes) -> list[City]:
    """slug городов и коды частей штата (yug, tsentr, zapad, sever) → города; неизвестное — ValueError."""
    from livemusic.models import Region

    cities, unknown = [], []
    for code in codes:
        found = list(City.objects.filter(is_active=True, region=code)) if code in Region.values else \
            list(City.objects.filter(is_active=True, slug=code))
        if not found:
            unknown.append(code)
        cities += [c for c in found if c not in cities]
    if unknown:
        raise ValueError("Нет таких городов или частей штата: " + ", ".join(unknown))
    return cities
