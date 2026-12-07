"""Бот «Живой музыки»: раз в день утром сверяет расписания и ищет новые места (команда livemusic_collect).

1. Сверка известных заведений (не в архиве). Бот читает страницу с расписанием на сайте заведения
   (source_url, иначе website) с честным User-Agent и с уважением к robots.txt. ИИ вынимает из текста
   страницы дни и время музыки и обязан привести дословную цитату; бот проверяет, что цитата
   действительно есть на странице, иначе ответ не принимается (защита от выдумок).
   - Совпало с карточкой — у опубликованного заведения обновляется дата проверки с пометкой
     «сверено с сайтом заведения» (verified_by=bot).
   - Не совпало или музыки на странице не нашли — запись «ждёт редакцию» в админке; карточка на сайте
     не меняется, а со временем получает честную пометку «расписание могло измениться».
   - Текст страницы не изменился с прошлой совпавшей проверки — подтверждаем без ИИ.
   Instagram и Facebook бот не читает (их правила запрещают сбор данных, страницы закрыты от ботов):
   такие заведения он только перечисляет в отчёте — их сверяет редакция.
2. Поиск новых мест: каждый день несколько поисковых запросов (города по очереди и отдельно — места
   с песнями на русском и украинском) через веб-поиск Claude, запасной — Perplexity (LIVEMUSIC_SEARCH_PROVIDER). Найденное — черновики (origin=bot) с источником;
   публикует только редактор после проверки.

Расходы: строка в «Расходах на ИИ» (задача «живая музыка: сбор расписаний»), не больше
LIVEMUSIC_BUDGET_PER_DAY долларов в день и никогда сверх общего дневного бюджета сайта.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, time
from decimal import Decimal
from html.parser import HTMLParser

import requests
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db.models import F
from django.utils import timezone
from pydantic import BaseModel, Field

from pipeline.models import AICall

from . import models
from .importer import find_existing
from .models import DAY_CODES, DAYS, City, Genre, Kind, ScheduleCheck, Venue

log = logging.getLogger(__name__)

MAX_CHECKS_PER_RUN = 60          # заведений за один утренний проход
SEARCH_QUERIES_PER_RUN = 2       # поисковых запросов на новые места за проход
MAX_NEW_PER_QUERY = 8            # черновиков из одного поискового запроса
PAGE_CHARS = 12_000              # столько текста страницы получает ИИ (вокруг слов про музыку)
SOCIAL_HOSTS = ("instagram.com", "facebook.com", "fb.com", "fb.me", "tiktok.com", "x.com", "twitter.com")
MUSIC_WORDS = re.compile(
    r"live|music|band|jazz|blues|acoustic|guitar|piano|singer|dj\b|karaoke|trio|duo|entertain|"
    r"музык|живой|живая|группа|концерт|гитар|джаз|пианист|певиц|співа|гурт",
    re.I,
)


class BotError(RuntimeError):
    pass


# --- Бюджет ------------------------------------------------------------------

def spent_today() -> Decimal:
    return AICall.objects.today().filter(purpose=AICall.Purpose.LIVEMUSIC).total_cost()


def budget_left() -> bool:
    from pipeline.budget import current_budget

    if spent_today() >= Decimal(settings.LIVEMUSIC_BUDGET_PER_DAY):
        return False
    return not current_budget().money_exceeded


# --- Текст страницы ----------------------------------------------------------

class _VisibleText(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "iframe"}
    BLOCK = {"p", "li", "tr", "br", "div", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th",
             "dt", "dd", "header", "footer", "table"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def page_text(html: str) -> str:
    """Видимый текст страницы строками: расписания часто короткими строками и в таблицах."""
    parser = _VisibleText()
    parser.feed(html)
    parser.close()
    lines = [re.sub(r"\s+", " ", line).strip() for line in "".join(parser.parts).split("\n")]
    out: list[str] = []
    for line in lines:
        if line and (not out or out[-1] != line):
            out.append(line)
    return "\n".join(out)


def focus(text: str, limit: int = PAGE_CHARS) -> str:
    """Длинная страница → строки рядом со словами про музыку (по 3 строки до и после)."""
    if len(text) <= limit:
        return text
    lines = text.split("\n")
    keep = set()
    for n, line in enumerate(lines):
        if MUSIC_WORDS.search(line):
            keep.update(range(max(0, n - 3), min(len(lines), n + 4)))
    picked = "\n".join(lines[n] for n in sorted(keep)) or text
    return picked[:limit]


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def is_social(url: str) -> bool:
    host = url.split("://", 1)[-1].split("/", 1)[0].lower().removeprefix("www.").removeprefix("m.")
    return any(host == h or host.endswith("." + h) for h in SOCIAL_HOSTS)


def host(url: str) -> str:
    return url.split("://", 1)[-1].split("/", 1)[0].lower().removeprefix("www.")


def read_url(venue: Venue) -> str:
    """Страница, которую бот читает: источник расписания на сайте заведения, иначе сам сайт заведения.

    Источник на чужом сайте (путеводитель, афиша, найденные поиском) читаем, только если у заведения
    нет своего сайта: расписание сверяем с первоисточником. Соцсети не читаем.
    """
    source, website = venue.source_url, venue.website
    candidates = [source, website] if not website or (source and host(source) == host(website)) else [website, source]
    return next((url for url in candidates if url and not is_social(url)), "")


def fetch_page(url: str, session: requests.Session, robots) -> str:
    if not robots.allowed(url):
        raise BotError("robots.txt сайта запрещает чтение этой страницы")
    try:
        resp = session.get(url, headers={"Accept": "text/html,application/xhtml+xml"}, timeout=settings.FETCH_TIMEOUT)
        resp.raise_for_status()
    except requests.RequestException as exc:
        raise BotError(f"страница не открылась: {exc}") from exc
    if "html" not in resp.headers.get("Content-Type", "text/html").lower():
        raise BotError("по ссылке не HTML-страница")
    text = page_text(resp.text)
    if len(text) < 40:
        raise BotError("на странице почти нет текста (возможно, расписание подгружается скриптом или картинкой)")
    return text


# --- ИИ: расписание со страницы ----------------------------------------------

class FoundSchedule(BaseModel):
    has_live_music: bool = Field(description="На странице есть регулярное расписание живой музыки")
    days: list[str] = Field(default_factory=list, description="Дни музыки: mon, tue, wed, thu, fri, sat, sun")
    starts_at: str = Field(default="", description="Обычное время начала ЧЧ:ММ (24 ч), пусто — если разное или нет")
    schedule_text: str = Field(default="", description="Расписание по-русски, коротко, только факты со страницы")
    genre: str = Field(default="", description="Код жанра из списка или пусто")
    cover_text: str = Field(default="", description="Плата за вход по-русски, только если указана на странице")
    evidence: str = Field(default="", description="Дословная цитата со страницы (до 300 знаков), где сказано о музыке")


EXTRACT_SYSTEM = """Ты помогаешь редакции сайта TutFlorida сверять расписание живой музыки в ресторанах и барах.
Тебе дают текст страницы сайта заведения. Найди на ней регулярное расписание живой музыки: по каким дням недели
и во сколько играют. Разовые концерты с датой — не регулярное расписание.

Правила:
- Только то, что написано на странице. Ничего не додумывай: нет дня или времени — оставь поле пустым.
- days — коды дней: mon, tue, wed, thu, fri, sat, sun. «Weekends» — sat и sun. «Every night» — все семь.
- starts_at — обычное время начала в формате ЧЧ:ММ (24 часа), если оно одно для всех дней; иначе пусто.
- schedule_text — по-русски, одна-две строки: «Пт и сб с 19:00 — джазовое трио».
- genre — один код: dzhaz, blyuz, rok, kavery, latino, akustika, kantri, fortepiano, raznoe, drugoe; не ясно — пусто.
- evidence — ДОСЛОВНАЯ цитата со страницы на языке страницы (до 300 знаков), из которой видно расписание.
  Без цитаты ответ не принимается.
- Если регулярного расписания живой музыки нет — has_live_music=false и пустые поля."""


def ask_schedule(venue: Venue, url: str, text: str) -> FoundSchedule:
    from pipeline.ai import ask

    user = f"Заведение: {venue.name} ({venue.city.name_en if venue.city_id else 'Florida'}).\nСтраница: {url}\n\n{text}"
    return ask(purpose=AICall.Purpose.LIVEMUSIC, model=settings.AI_CLASSIFIER_MODEL, system=EXTRACT_SYSTEM, user=user,
               output=FoundSchedule, max_tokens=2500)


def parse_time(value: str) -> time | None:
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", value or "")
    if not match or int(match.group(1)) > 23 or int(match.group(2)) > 59:
        return None
    return time(int(match.group(1)), int(match.group(2)))


def clean_found(found: FoundSchedule) -> dict:
    starts = parse_time(found.starts_at)
    return {
        "days": [code for code in DAY_CODES if code in set(found.days)],
        "starts_at": starts.strftime("%H:%M") if starts else "",
        "schedule_text": found.schedule_text.strip()[:600],
        "genre": found.genre if found.genre in Genre.values else "",
        "cover_text": found.cover_text.strip()[:200],
    }


def matches(venue: Venue, data: dict) -> bool:
    """Совпадает с карточкой: те же дни, а время — то же или неизвестно с одной из сторон."""
    if not data["days"] or set(data["days"]) != set(venue.day_codes):
        return False
    if data["starts_at"] and venue.starts_at:
        return data["starts_at"] == venue.starts_at.strftime("%H:%M")
    return True


@dataclass
class Report:
    confirmed: list = field(default_factory=list)
    changed: list = field(default_factory=list)
    no_info: list = field(default_factory=list)
    failed: list = field(default_factory=list)
    manual: list = field(default_factory=list)    # только соцсети — сверяет редакция
    created: list = field(default_factory=list)   # новые черновики из поиска
    notes: list = field(default_factory=list)

    def summary(self) -> str:
        return (f"сверено и совпало: {len(self.confirmed)}, расписание изменилось: {len(self.changed)}, "
                f"музыки не нашли: {len(self.no_info)}, не прочитали: {len(self.failed)}, "
                f"только соцсети (вручную): {len(self.manual)}, новых черновиков: {len(self.created)}")


def check_venue(venue: Venue, session, robots, report: Report, on: date) -> ScheduleCheck | None:
    url = read_url(venue)
    if not url:
        report.manual.append(venue)
        return None
    check = ScheduleCheck(venue=venue, method=ScheduleCheck.Method.SITE, url=url)
    try:
        text = focus(fetch_page(url, session, robots))
    except BotError as exc:
        check.result, check.note, check.status = ScheduleCheck.Result.FAILED, str(exc), ScheduleCheck.Status.INFO
        check.save()
        report.failed.append(venue)
        return check
    check.page_hash = hashlib.sha1(text.encode()).hexdigest()
    last = venue.checks.filter(method=ScheduleCheck.Method.SITE).exclude(result=ScheduleCheck.Result.FAILED).first()
    if last and last.page_hash == check.page_hash and last.result == ScheduleCheck.Result.SAME:
        check.found, check.evidence = last.found, last.evidence
        check.note = "Текст страницы не изменился с прошлой сверки — подтверждено без ИИ"
        return _confirm(venue, check, report, on)
    found = ask_schedule(venue, url, text)
    data = clean_found(found)
    check.found, check.evidence = data, found.evidence.strip()[:500]
    if found.has_live_music and data["days"] and not (check.evidence and normalize(check.evidence) in normalize(text)):
        check.result, check.status = ScheduleCheck.Result.NO_INFO, ScheduleCheck.Status.NEW
        check.note = "ИИ не привёл цитату, которая есть на странице, — ответ не принят. Проверьте страницу вручную."
        check.save()
        report.no_info.append(venue)
        return check
    if not found.has_live_music or not data["days"]:
        check.result, check.status = ScheduleCheck.Result.NO_INFO, ScheduleCheck.Status.NEW
        check.note = ("На странице не нашли регулярного расписания живой музыки: возможно, оно в соцсетях или на "
                      "картинке, или музыки больше нет.")
        check.save()
        report.no_info.append(venue)
        return check
    if matches(venue, data):
        return _confirm(venue, check, report, on)
    check.result, check.status = ScheduleCheck.Result.CHANGED, ScheduleCheck.Status.NEW
    check.note = "На сайте заведения расписание отличается от карточки. Карточка не изменена — решает редакция."
    check.save()
    report.changed.append(venue)
    return check


def _confirm(venue: Venue, check: ScheduleCheck, report: Report, on: date) -> ScheduleCheck:
    check.result, check.status = ScheduleCheck.Result.SAME, ScheduleCheck.Status.INFO
    check.save()
    if venue.status == Venue.Status.PUBLISHED:
        venue.last_verified_at, venue.verified_by = on, Venue.VerifiedBy.BOT
        venue.save(update_fields=["last_verified_at", "verified_by", "updated_at"])
    report.confirmed.append(venue)
    return check


def apply_check(check: ScheduleCheck, on: date | None = None) -> Venue:
    """Редактор принял находку бота: заполняем известные поля и отмечаем «проверено сегодня» от редакции."""
    venue, data = check.venue, check.found or {}
    if data.get("days"):
        for code, field_name, _short, _label in DAYS:
            setattr(venue, field_name, code in data["days"])
    if starts := parse_time(data.get("starts_at", "")):
        venue.starts_at = starts
    for name in ("schedule_text", "cover_text"):
        if data.get(name):
            setattr(venue, name, data[name])
    if data.get("genre") in Genre.values:
        venue.genre = data["genre"]
    if check.url and not venue.source_url:
        venue.source_url = check.url
    venue.last_verified_at, venue.verified_by = on or models.today(), Venue.VerifiedBy.EDITOR
    venue.save()
    check.status = ScheduleCheck.Status.APPLIED
    check.save(update_fields=["status"])
    return venue


def check_known(report: Report, on: date, limit: int = MAX_CHECKS_PER_RUN, say=print) -> None:
    from sources.fetch import RobotsCache, make_session

    session = make_session()
    robots = RobotsCache(session)
    day_start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    already = ScheduleCheck.objects.filter(created_at__gte=day_start, method=ScheduleCheck.Method.SITE).values("venue")
    venues = (Venue.objects.exclude(status=Venue.Status.ARCHIVED).exclude(pk__in=already).select_related("city")
              .order_by(F("last_verified_at").asc(nulls_first=True), "pk"))  # сначала давно не проверенные
    done = 0
    for venue in venues:
        if done >= limit:
            report.notes.append(f"сверка остановлена на лимите {limit} заведений за проход")
            break
        if read_url(venue) and not budget_left():
            report.notes.append("сверка остановлена: исчерпан дневной бюджет бота")
            break
        try:
            if check_venue(venue, session, robots, report, on) is not None:
                done += 1
        except Exception as exc:  # noqa: BLE001 — ошибка ИИ на одном заведении не роняет проход
            log.warning("livemusic: проверка %s: %s", venue, exc)
            ScheduleCheck.objects.create(venue=venue, url=read_url(venue), result=ScheduleCheck.Result.FAILED,
                                         note=f"ошибка: {exc}"[:1000])
            report.failed.append(venue)
            say(f"! {venue.name}: {exc}")


# --- Поиск новых мест (веб-поиск Claude или Perplexity) ------------------------

DISCOVER_INSTRUCTIONS = """Ты помогаешь редакции русскоязычного сайта о Флориде собрать список ресторанов, баров, \
кафе и пивоварен, где живая музыка играет РЕГУЛЯРНО (каждую неделю), а не разовыми концертами. Ищи на сайтах \
заведений, в местных путеводителях и афишах. Для каждого места укажи ссылку на страницу, где опубликовано \
расписание. Не выдумывай: если не знаешь дни, время, жанр или адрес — оставь поле пустым.
Верни только JSON без пояснений и без markdown:
{"venues": [{"name": "...", "city": "Orlando", "address": "...", "kind": "restaurant|bar|cafe|brewery|lounge|other",
"genre": "jazz|blues|rock|covers|latin|acoustic|country|piano|mixed|other|", "days": ["fri", "sat"],
"starts_at": "19:00", "schedule": "...", "russian_or_ukrainian_songs": false, "website": "https://...",
"instagram": "https://...", "facebook": "https://...", "source_url": "https://..."}]}"""

KIND_ALIASES = {"restaurant": Kind.RESTAURANT, "bar": Kind.BAR, "pub": Kind.BAR, "cafe": Kind.CAFE,
                "coffee": Kind.CAFE, "brewery": Kind.BREWERY, "taproom": Kind.BREWERY, "lounge": Kind.LOUNGE}
GENRE_ALIASES = {"jazz": Genre.JAZZ, "blues": Genre.BLUES, "rock": Genre.ROCK, "covers": Genre.COVERS,
                 "pop": Genre.COVERS, "latin": Genre.LATIN, "acoustic": Genre.ACOUSTIC, "country": Genre.COUNTRY,
                 "piano": Genre.PIANO, "mixed": Genre.MIXED, "other": Genre.OTHER}


def search_queries(on: date) -> list[str]:
    """Запросы по очереди: каждый город и отдельно — песни на русском и украинском. Каждый день — следующие."""
    cities = list(City.objects.filter(is_active=True).values_list("name_en", flat=True))
    queries = [f"bars and restaurants with regular weekly live music in {city}, Florida" for city in cities]
    queries += ["рестораны с живой музыкой и песнями на русском языке в Орландо, Киссимми и Центральной Флориде",
                "ресторани з живою музикою та українськими піснями в Орландо і Центральній Флориді"]
    if not queries:
        return []
    start = (on.toordinal() * SEARCH_QUERIES_PER_RUN) % len(queries)
    return [queries[(start + n) % len(queries)] for n in range(min(SEARCH_QUERIES_PER_RUN, len(queries)))]


def parse_venues(text: str) -> list[dict]:
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        return []
    try:
        venues = json.loads(match.group(0)).get("venues") or []
    except (ValueError, AttributeError):
        return []
    return [v for v in venues if isinstance(v, dict)]


def search_perplexity(query: str) -> list[dict]:
    from social.collectors import CollectorError, response_text, search_raw

    try:
        data = search_raw(api_url=settings.PERPLEXITY_API_URL, api_key=settings.PERPLEXITY_API_KEY,
                          model=settings.PERPLEXITY_MODEL, instructions=DISCOVER_INSTRUCTIONS, query=query,
                          tool={"type": "web_search"}, key_name="PERPLEXITY_API_KEY",
                          purpose=AICall.Purpose.LIVEMUSIC)
    except CollectorError as exc:
        raise BotError(f"Perplexity: {exc}") from exc
    return parse_venues(response_text(data))


WEB_SEARCH_USD = Decimal("0.01")  # веб-поиск Claude: $10 за 1000 поисков сверх токенов (сверьте с тарифами)
CLAUDE_SEARCH_TOOL = {
    "type": "web_search_20250305", "name": "web_search", "max_uses": 5,
    "user_location": {"type": "approximate", "city": "Orlando", "region": "Florida", "country": "US",
                      "timezone": "America/New_York"},
}


def search_claude(query: str) -> list[dict]:
    """Поиск через встроенный веб-поиск Claude (ключ Anthropic). Стоимость — токены плюс поиски."""
    import anthropic

    from pipeline.ai import AIError, estimate_cost, get_client

    model = settings.LIVEMUSIC_SEARCH_MODEL
    call = AICall(purpose=AICall.Purpose.LIVEMUSIC, model=model)
    try:
        response = get_client("anthropic").messages.create(
            model=model, max_tokens=8000, system=DISCOVER_INSTRUCTIONS, tools=[CLAUDE_SEARCH_TOOL],
            messages=[{"role": "user", "content": query}],
        )
    except (anthropic.APIError, AIError) as exc:
        call.success, call.error = False, f"{type(exc).__name__}: {exc}"[:2000]
        call.save()
        raise BotError(f"Claude: {exc}") from exc
    usage = response.usage
    searches = getattr(getattr(usage, "server_tool_use", None), "web_search_requests", 0) or 0
    call.input_tokens = usage.input_tokens or 0
    call.output_tokens = usage.output_tokens or 0
    call.cache_read_tokens = getattr(usage, "cache_read_input_tokens", 0) or 0
    call.cache_write_tokens = getattr(usage, "cache_creation_input_tokens", 0) or 0
    call.cost_usd = estimate_cost(model, call.input_tokens, call.output_tokens, call.cache_read_tokens,
                                  call.cache_write_tokens) + WEB_SEARCH_USD * searches
    call.request_id = getattr(response, "id", "") or ""
    if response.stop_reason == "refusal":
        call.success, call.error = False, "refusal"
    call.save()
    return parse_venues("\n".join(block.text for block in response.content if block.type == "text"))


def search_providers() -> list[tuple[str, object]]:
    """Порядок поисковиков: заданный в LIVEMUSIC_SEARCH_PROVIDER первым, второй — запасной (если есть ключ)."""
    available = {"anthropic": (bool(settings.ANTHROPIC_API_KEY), search_claude),
                 "perplexity": (bool(settings.PERPLEXITY_API_KEY), search_perplexity)}
    first = settings.LIVEMUSIC_SEARCH_PROVIDER if settings.LIVEMUSIC_SEARCH_PROVIDER in available else "anthropic"
    order = [first, *(name for name in available if name != first)]
    return [(name, available[name][1]) for name in order if available[name][0]]


def search_venues(query: str) -> list[dict]:
    errors = []
    for name, searcher in search_providers():
        try:
            return searcher(query)
        except BotError as exc:
            errors.append(str(exc)[:200])
    raise BotError("; ".join(errors) or "нет ключа ни Anthropic, ни Perplexity")


def _url(value) -> str:
    value = (value or "").strip() if isinstance(value, str) else ""
    try:
        URLValidator()(value)
    except ValidationError:
        return ""
    return value[:500]


def _city(value) -> City | None:
    key = (value or "").strip().lower() if isinstance(value, str) else ""
    key = re.sub(r",?\s*(fl|florida)$", "", key).strip()
    return next((c for c in City.objects.filter(is_active=True) if key in (c.name_en.lower(), c.name.lower(), c.slug)),
                None)


def venue_from_search(raw: dict, query: str, on: date) -> Venue | None:
    """Черновик из результата поиска; None — неполные данные, дубль или город вне справочника."""
    name = (raw.get("name") or "").strip()[:160] if isinstance(raw.get("name"), str) else ""
    city = _city(raw.get("city"))
    source = _url(raw.get("source_url"))
    if not name or city is None or not source:
        return None
    values = {"name": name, "city": city, "website": _url(raw.get("website")),
              "instagram": _url(raw.get("instagram")), "facebook": _url(raw.get("facebook"))}
    if values["instagram"] and "instagram.com" not in values["instagram"]:
        values["instagram"] = ""
    if values["facebook"] and "facebook.com" not in values["facebook"]:
        values["facebook"] = ""
    lookup = {k: v for k, v in values.items() if v and k in ("name", "city", "website", "instagram")}
    if find_existing(lookup) or (Venue.objects.filter(name__iexact=name, city=city).exists()):
        return None
    days = [code for code in DAY_CODES if code in set(raw.get("days") or [])]
    starts = parse_time(raw.get("starts_at") or "")
    schedule = (raw.get("schedule") or "").strip()[:600] if isinstance(raw.get("schedule"), str) else ""
    venue = Venue(
        **values, status=Venue.Status.DRAFT, origin=Venue.Origin.BOT, source_url=source,
        kind=KIND_ALIASES.get(str(raw.get("kind") or "").lower(), Kind.OTHER),
        genre=GENRE_ALIASES.get(str(raw.get("genre") or "").lower(), ""),
        address=(raw.get("address") or "")[:200] if isinstance(raw.get("address"), str) else "",
        starts_at=starts, schedule_text=schedule, ru_uk_music=raw.get("russian_or_ukrainian_songs") is True,
        editor_note=(f"Найдено ботом через поиск {on:%d.%m.%Y} (запрос: «{query}»). Источник: {source}\n"
                     "Всё проверить перед публикацией: адрес, дни, время, жанр — данные из поиска, не со слов заведения."),
    )
    for code, field_name, _short, _label in DAYS:
        setattr(venue, field_name, code in days)
    venue.save()
    ScheduleCheck.objects.create(venue=venue, method=ScheduleCheck.Method.SEARCH, url=source,
                                 result=ScheduleCheck.Result.NEW, status=ScheduleCheck.Status.NEW,
                                 found={"days": days, "starts_at": starts.strftime("%H:%M") if starts else "",
                                        "schedule_text": schedule, "genre": venue.genre, "cover_text": ""},
                                 note=f"Запрос: {query}")
    return venue


def discover(report: Report, on: date, say=print) -> None:
    if not search_providers():
        report.notes.append("поиск новых мест пропущен: не задан ни ANTHROPIC_API_KEY, ни PERPLEXITY_API_KEY")
        return
    for query in search_queries(on):
        if not budget_left():
            report.notes.append("поиск остановлен: исчерпан дневной бюджет бота")
            break
        try:
            found = search_venues(query)
        except BotError as exc:
            report.notes.append(f"поиск «{query}»: {exc}"[:300])
            continue
        for raw in found[:MAX_NEW_PER_QUERY]:
            if venue := venue_from_search(raw, query, on):
                report.created.append(venue)


def run(*, check: bool = True, search: bool = True, limit: int = MAX_CHECKS_PER_RUN, say=print) -> Report:
    on = models.today()
    report = Report()
    if check:
        check_known(report, on, limit, say)
    if search:
        discover(report, on, say)
    return report
