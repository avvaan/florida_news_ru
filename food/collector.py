"""Сбор ресторанов для «Где поесть» (команда food_collect): поиск по городам Флориды и сверка с сайтом ресторана.

1. Поиск: для каждого города — запросы под разные поводы (свидание, с детьми, бранч, деловой обед, перекусить,
   большой компанией) через веб-поиск DeepSeek Flash (запасные — Claude, Perplexity; social.collectors.search_web),
   плюс отдельные запросы о ресторанах восточноевропейской и грузинской кухни.
2. Сверка: каждое найденное место бот открывает на ЕГО СОБСТВЕННОМ сайте (не путеводитель, не OpenTable, не соцсеть),
   с честным User-Agent и robots.txt. ИИ читает только текст этой страницы и возвращает кухню, часы, уровень цен
   (если на странице видны цены меню), подходящие поводы и короткое описание по-русски своими словами.
   Название ресторана, которое ИИ нашёл на странице, должно действительно быть в её тексте — иначе отказ.
3. Подтверждённые на своём сайте — публикуются сразу (решение владельца), с пометкой «Сверено с сайтом ресторана»
   (verified_by=bot) и ссылкой на сайт как источник. Неподтверждённые (сайт не открылся, нет своего сайта, похоже
   на закрытие) не сохраняются: проверить их нечем.

Расходы — в «Расходах на ИИ» (задача «где поесть: сбор ресторанов»),
с потолком на запуск (--budget) и с запасом общего дневного бюджета сайта для новостей.
"""

from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal

from django.conf import settings
from django.db import close_old_connections
from pydantic import BaseModel, Field

from livemusic.collector import BotError, fetch_page, focus, is_own_site, normalize, parse_venues  # noqa: F401
from livemusic.importer import normalize_url
from livemusic.models import City
from pipeline.models import AICall

from . import models
from .models import OCCASION_CODES, OCCASIONS, Cuisine, Price, Restaurant

log = logging.getLogger(__name__)

PURPOSE = AICall.Purpose.FOOD
# Крупные города — все шесть поводов, остальные — три.
BIG_CITIES = {"miami", "miami-beach", "orlando", "tampa", "jacksonville", "fort-lauderdale", "st-petersburg", "sarasota",
              "naples", "fort-myers", "tallahassee", "gainesville", "west-palm-beach", "boca-raton", "sunny-isles-beach",
              "aventura", "kissimmee", "winter-park", "key-west", "st-augustine", "clearwater", "hollywood",
              "delray-beach", "daytona-beach", "destin", "pensacola"}
QUERIES = {
    "svidanie": "romantic restaurants for a date night in {city}, Florida",
    "s-detmi": "family-friendly restaurants with a kids menu in {city}, Florida",
    "zavtrak": "best breakfast and brunch restaurants in {city}, Florida",
    "delovaya-vstrecha": "upscale restaurants good for a business lunch or dinner in {city}, Florida",
    "perekusit": "best casual quick bites and cheap eats in {city}, Florida",
    "kompaniya": "restaurants with private dining rooms for large groups and celebrations in {city}, Florida",
}
SMALL_CITY_OCCASIONS = ("svidanie", "s-detmi", "perekusit")
SLAVIC_QUERIES = [
    ("Ukrainian, Russian and Eastern European restaurants in Miami, Sunny Isles Beach, Aventura and Hallandale Beach, "
     "Florida", ""),
    ("Ukrainian, Russian and Eastern European restaurants and cafes in Orlando and Kissimmee, Florida", ""),
    ("Ukrainian, Russian and Eastern European restaurants in Tampa, St. Petersburg, Clearwater and Sarasota, Florida", ""),
    ("Eastern European, Ukrainian or Russian restaurants and delis in Jacksonville and Fort Lauderdale, Florida", ""),
    ("Georgian restaurants with khachapuri and khinkali in Florida", ""),
]

DISCOVER_INSTRUCTIONS = """Ты помогаешь редакции русскоязычного сайта о Флориде составить список ресторанов и кафе.
Найди по запросу реально работающие рестораны и кафе. Включай только места со своим официальным сайтом
(не OpenTable, Yelp, TripAdvisor, путеводитель, сеть доставки или соцсеть). Не выдумывай: адрес или кухню не знаешь —
оставь пустым. Не больше 10 мест.
Верни только JSON без пояснений и без markdown:
{"venues": [{"name": "...", "city": "Miami", "address": "...", "website": "https://...", "cuisine": "..."}]}"""

EXTRACT_SYSTEM = f"""Ты — редактор раздела «Где поесть» русскоязычного сайта о Флориде. Тебе дают текст официального
сайта ресторана или кафе. Опиши место ТОЛЬКО по этому тексту — ничего не додумывай.

Верни:
- is_restaurant: это сайт именно этого ресторана или кафе, и там подают еду (не отель целиком, не сеть доставки,
  не агрегатор, не сайт-визитка без информации о еде);
- still_open: нет признаков, что заведение закрылось навсегда;
- name_on_page: название ресторана ДОСЛОВНО, как оно написано в тексте страницы;
- cuisine: один код: {", ".join(Cuisine.values)} или пусто, если не ясно
  (vostochnaya-evropa — украинская, русская, польская и т. п.; kavkazskaya — грузинская, армянская; latinskaya —
  кубинская, мексиканская, перуанская и т. п.; aziatskaya — японская, китайская, тайская, вьетнамская, индийская;
  kofe — кофейни, пекарни, кондитерские);
- price: уровень цен ТОЛЬКО если на странице видны цены основных блюд: "1" — в среднем до $15, "2" — $15–30,
  "3" — $30–50, "4" — дороже $50; цен нет — пусто;
- hours: часы работы по-русски, как на странице («пн–пт 11:00–22:00, сб–вс 10:00–23:00»); нет — пусто;
- address: адрес, как на странице; нет — пусто;
- occasions: коды поводов, которые прямо следуют из текста: {", ".join(OCCASION_CODES)}
  (perekusit — фастфуд, кафе, быстро и недорого; zavtrak — есть завтраки или бранч; delovaya-vstrecha — тихий зал,
  ланч-меню для бизнеса, приватные комнаты, высокий уровень; svidanie — романтическая атмосфера, вид, винная карта,
  ужин при свечах; s-detmi — детское меню, детские стулья, семейное место; kompaniya — большие столы, групповые
  заказы, частные залы; prazdnik — банкеты, мероприятия, кейтеринг праздников);
- speaks_ru_uk: true только если на странице прямо сказано, что говорят по-русски или по-украински;
- description: 2–3 предложения по-русски СВОИМИ СЛОВАМИ (не перевод и не цитата): что за место, чем известно, что
  попробовать, для какого повода. Без рекламных превосходных степеней («лучший», «легендарный») и без того,
  чего нет в тексте. Не пиши о том, чего на странице нет («меню не указано» и т. п.): если о еде на странице
  почти ничего нет — верни пустое описание."""


class SiteFacts(BaseModel):
    is_restaurant: bool = False
    still_open: bool = True
    name_on_page: str = ""
    cuisine: str = ""
    price: str = ""
    hours: str = ""
    address: str = ""
    occasions: list[str] = Field(default_factory=list)
    speaks_ru_uk: bool = False
    description: str = ""


@dataclass
class Candidate:
    name: str
    city: City
    website: str
    address: str = ""
    occasions: set = field(default_factory=set)
    queries: list = field(default_factory=list)


@dataclass
class Report:
    searched: int = 0
    candidates: int = 0
    published: list = field(default_factory=list)
    rejected: list = field(default_factory=list)   # (название, причина)
    notes: list = field(default_factory=list)

    def summary(self) -> str:
        return (f"запросов: {self.searched}, кандидатов: {self.candidates}, опубликовано: {len(self.published)}, "
                f"отклонено: {len(self.rejected)}")


def spent_by(purpose=PURPOSE, since=None):
    qs = AICall.objects.today().filter(purpose=purpose) if since is None else \
        AICall.objects.filter(purpose=purpose, created_at__gte=since)
    return qs.total_cost()


def money_left(started_at, budget: Decimal) -> bool:
    """Потолок запуска и запас общего дневного бюджета для новостей (не меньше $2)."""
    from pipeline.budget import current_budget

    if spent_by(since=started_at) >= budget:
        return False
    state = current_budget()
    return state.spent_today < state.budget - Decimal("2")


def _map(fn, items, workers: int) -> list:
    """Параллельно в потоках (на проде — Postgres), а при workers=1 — по очереди (тесты на SQLite в памяти)."""
    if workers <= 1:
        return [fn(item) for item in items]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(fn, items))


def queries_for(cities) -> list[tuple[str, str, City | None]]:
    """(запрос, повод, город) — по городам и поводам, плюс восточноевропейская и грузинская кухня."""
    out = []
    for city in cities:
        occasions = QUERIES if city.slug in BIG_CITIES else {k: QUERIES[k] for k in SMALL_CITY_OCCASIONS}
        out += [(template.format(city=city.name_en), occasion, city) for occasion, template in occasions.items()]
    out += [(query, occasion, None) for query, occasion in SLAVIC_QUERIES]
    return out


def _city(value, fallback: City | None, by_name: dict) -> City | None:
    key = re.sub(r",?\s*(fl|florida)$", "", (value or "").strip().lower()).strip() if isinstance(value, str) else ""
    return by_name.get(key.replace(".", "")) or (fallback if not key else None)


def site_key(url: str) -> str:
    return normalize_url(url)


def address_key(address: str) -> str:
    """Улица с номером дома без города и индекса: «14200 Bonnet Creek Resort Lane, Orlando» → «14200 bonnet creek
    resort lane». Одно место находится под двумя сайтами (свой и отеля) или под двумя городами (Лейк-Нона и
    Орландо) — по адресу это один ресторан. Пусто, если адрес не начинается с номера дома (тогда не сравниваем)."""
    street = re.sub(r"[^\w\s]", " ", (address or "").split(",")[0].lower())
    street = re.sub(r"\b(suite|ste|unit|#)\s*\w+$", "", " ".join(street.split())).strip()
    return street if re.match(r"\d+\s+\w", street) else ""


def host_key(url: str) -> str:
    """Сайт без страницы: у сети и у ресторана с несколькими страницами — один ключ (в пределах города)."""
    return normalize_url(url).split("/", 1)[0]


# Пригороды и районы → ближайший город справочника (адрес на сайте ресторана часто называет именно пригород).
SUBURBS = {
    "lake buena vista": "orlando", "dr phillips": "orlando", "doctor phillips": "orlando", "college park": "orlando",
    "doral": "miami", "coral gables": "miami", "north miami": "miami", "north miami beach": "miami",
    "miami gardens": "miami", "hialeah": "miami", "kendall": "miami", "key biscayne": "miami",
    "bal harbour": "miami-beach", "surfside": "miami-beach", "bay harbor islands": "miami-beach",
    "dania beach": "hollywood", "pembroke pines": "hollywood", "miramar": "hollywood",
    "wilton manors": "fort-lauderdale", "pompano beach": "fort-lauderdale", "lauderdale-by-the-sea": "fort-lauderdale",
    "deerfield beach": "boca-raton", "boynton beach": "delray-beach", "jupiter": "west-palm-beach",
    "palm beach": "west-palm-beach", "palm beach gardens": "west-palm-beach", "lake worth": "west-palm-beach",
    "lake worth beach": "west-palm-beach", "st pete beach": "st-petersburg", "treasure island": "st-petersburg",
    "dunedin": "clearwater", "largo": "clearwater", "clearwater beach": "clearwater", "brandon": "tampa",
    "temple terrace": "tampa", "ponte vedra beach": "jacksonville-beach", "ponte vedra": "jacksonville-beach",
    "atlantic beach": "jacksonville-beach", "neptune beach": "jacksonville-beach", "fernandina beach": "jacksonville",
    "bonita springs": "naples", "cape coral": "fort-myers", "estero": "fort-myers", "fort myers beach": "fort-myers",
    "siesta key": "sarasota", "lakewood ranch": "sarasota", "bradenton": "sarasota", "longboat key": "sarasota",
    "miramar beach": "destin", "santa rosa beach": "destin", "fort walton beach": "destin", "gulf breeze": "pensacola",
    "pensacola beach": "pensacola", "ormond beach": "daytona-beach", "new smyrna beach": "daytona-beach",
    "cocoa": "cocoa-beach", "satellite beach": "melbourne", "palm bay": "melbourne", "st augustine beach": "st-augustine",
    "heathrow": "lake-mary", "casselberry": "casselberry", "baldwin park": "orlando", "thornton park": "orlando",
}


def city_lookup(cities) -> dict:
    """Ключи для поиска города: slug, русское и английское название (и без точек: St. Petersburg), пригороды."""
    by_slug = {c.slug: c for c in cities}
    out = {}
    for c in cities:
        for key in (c.slug, c.name.lower(), c.name_en.lower()):
            out[key] = out[key.replace(".", "")] = c
    for suburb, slug in SUBURBS.items():
        if slug in by_slug:
            out.setdefault(suburb, by_slug[slug])
    return out


ADDRESS_CITY = re.compile(r",\s*([A-Za-z][A-Za-z .'-]+?),?\s+(?:FL|Florida)\b", re.I)
WEAK_DESCRIPTION = re.compile(r"нет на странице|на странице нет|не указан|не указыва|информации .{0,20}нет", re.I)


def address_city(address: str, by_name: dict) -> City | None | bool:
    """Город из адреса на сайте: City, None — адреса с городом нет, False — город Флориды не из справочника."""
    match = ADDRESS_CITY.search(address or "")
    if not match:
        return None
    return by_name.get(match.group(1).strip().lower().replace(".", ""), False)


def search(query: str) -> list[dict]:
    from social.collectors import CollectorError, response_text, search_web

    try:
        data = search_web(instructions=DISCOVER_INSTRUCTIONS, query=query, purpose=PURPOSE,
                          first=settings.LIVEMUSIC_SEARCH_PROVIDER)
    except CollectorError as exc:
        raise BotError(str(exc)) from exc
    return parse_venues(response_text(data))


def ask_site(candidate: Candidate, text: str) -> SiteFacts:
    from pipeline.ai import ask

    user = (f"Ресторан: {candidate.name} ({candidate.city.name_en}, Florida)\nСайт: {candidate.website}\n\n{text}")
    return ask(purpose=PURPOSE, model=settings.AI_CLASSIFIER_MODEL, system=EXTRACT_SYSTEM, user=user,
               output=SiteFacts, max_tokens=2500)


def tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-zа-яё0-9]+", (text or "").lower()) if len(t) > 2} - {
        "the", "and", "restaurant", "cafe", "grill", "bar", "kitchen", "eatery", "bistro"}


_local = threading.local()


def _http():
    """Своя сессия и кэш robots.txt у каждого потока сверки."""
    if not hasattr(_local, "session"):
        from sources.fetch import RobotsCache, make_session

        _local.session = make_session()
        _local.robots = RobotsCache(_local.session)
    return _local.session, _local.robots


def verify(candidate: Candidate) -> tuple[SiteFacts | None, str]:
    """Сверка с сайтом ресторана: (факты, "") или (None, причина отказа)."""
    close_old_connections()
    session, robots = _http()
    try:
        text = focus(fetch_page(candidate.website, session, robots), limit=10_000)
    except BotError as exc:
        return None, f"сайт: {exc}"
    try:
        facts = ask_site(candidate, text)
    except Exception as exc:  # noqa: BLE001 — ошибка ИИ на одном ресторане не роняет сбор
        return None, f"ИИ: {exc}"
    finally:
        close_old_connections()
    if not facts.is_restaurant:
        return None, "не похоже на сайт этого ресторана"
    if not facts.still_open:
        return None, "похоже, закрылся"
    name = facts.name_on_page.strip()
    if not name or normalize(name) not in normalize(text):
        return None, "названия нет в тексте страницы"
    if not (tokens(name) & tokens(candidate.name)) and normalize(name) != normalize(candidate.name):
        return None, f"на сайте другое название: {name}"
    if len(facts.description.strip()) < 60 or WEAK_DESCRIPTION.search(facts.description):
        return None, "не хватило фактов для описания"
    return facts, ""


def save(candidate: Candidate, facts: SiteFacts, on) -> Restaurant:
    occasions = {code for code in facts.occasions if code in OCCASION_CODES} | candidate.occasions
    item = Restaurant(
        name=candidate.name[:160], city=candidate.city, website=candidate.website, source_url=candidate.website,
        cuisine=facts.cuisine if facts.cuisine in Cuisine.values else "",
        price=facts.price if facts.price in Price.values else "",
        hours_text=facts.hours.strip()[:300], address=(facts.address or candidate.address).strip()[:200],
        speaks_ru_uk=facts.speaks_ru_uk, description=facts.description.strip()[:1000],
        status=Restaurant.Status.PUBLISHED, origin=Restaurant.Origin.BOT, last_verified_at=on,
        verified_by=Restaurant.VerifiedBy.BOT,
        editor_note=(f"Найдено поиском {on:%d.%m.%Y} ({'; '.join(candidate.queries[:3])}); описание, кухня, цены и часы — "
                     f"по сайту ресторана {candidate.website}, сверено ботом. Опубликовано сразу по решению владельца."),
    )
    for code, field_name, _label in OCCASIONS:
        setattr(item, field_name, code in occasions)
    item.save()
    return item


def run(*, cities=None, budget: Decimal = Decimal("6"), workers: int = 6, limit: int | None = None,
        say=print) -> Report:
    from django.utils import timezone

    started = timezone.now()
    on = models.today()
    report = Report()
    all_cities = list(City.objects.filter(is_active=True))
    by_name = city_lookup(all_cities)
    targets = [c for c in all_cities if not cities or c.slug in cities]
    known = {(host_key(url), city_id): pk for pk, url, city_id in
             Restaurant.objects.exclude(website="").values_list("pk", "website", "city_id")}
    known_names = {(n.lower(), c) for n, c in Restaurant.objects.values_list("name", "city_id")}
    known_addresses = {key for key in map(address_key, Restaurant.objects.values_list("address", flat=True)) if key}

    # 1. Поиск — параллельно, но в пределах бюджета.
    found: dict[tuple[str, int], Candidate] = {}  # сайт + город: одно место — одна карточка
    plan = queries_for(targets)
    for i in range(0, len(plan), 8):
        if not money_left(started, budget):
            report.notes.append("поиск остановлен: потолок бюджета запуска или запас для новостей")
            break
        batch = plan[i:i + 8]
        results = _map(lambda q: _safe_search(q[0], report), batch, min(workers, 4))
        report.searched += len(batch)
        for (query, occasion, city), venues in zip(batch, results):
            for raw in venues[:12]:
                website = raw.get("website") if isinstance(raw.get("website"), str) else ""
                name = (raw.get("name") or "").strip() if isinstance(raw.get("name"), str) else ""
                place = _city(raw.get("city"), city, by_name)
                if not name or place is None or not website.startswith("http") or not is_own_site(website):
                    continue
                key = (host_key(website), place.pk)
                if key in known or (name.lower(), place.pk) in known_names:
                    continue
                cand = found.setdefault(key, Candidate(name=name, city=place, website=website[:500],
                                                       address=(raw.get("address") or "")[:200]
                                                       if isinstance(raw.get("address"), str) else ""))
                if occasion:
                    cand.occasions.add(occasion)
                cand.queries.append(query)
        say(f"поиск: {report.searched}/{len(plan)}, кандидатов {len(found)}")
    candidates = list(found.values())[:limit] if limit else list(found.values())
    report.candidates = len(candidates)

    # 2. Сверка с сайтом — параллельно; запись в базу — по одному в основном потоке.
    for i in range(0, len(candidates), max(workers, 1) * 2):
        if not money_left(started, budget):
            report.notes.append("сверка остановлена: потолок бюджета запуска или запас для новостей")
            break
        batch = candidates[i:i + max(workers, 1) * 2]
        for cand, (facts, reason) in zip(batch, _map(verify, batch, workers)):
            if facts is None:
                report.rejected.append((cand.name, reason))
                continue
            place = address_city(facts.address, by_name)
            if place is False:
                report.rejected.append((cand.name, "город по адресу на сайте — не из справочника"))
                continue
            if place is not None:
                cand.city = place  # поиск мог ошибиться с городом — верим адресу на сайте ресторана
            if (host_key(cand.website), cand.city.pk) in known:
                continue
            street = address_key(facts.address or cand.address)
            if street and street in known_addresses:
                report.rejected.append((cand.name, "уже есть ресторан по этому адресу"))
                continue
            item = save(cand, facts, on)
            known[(host_key(cand.website), cand.city.pk)] = item.pk
            if street:
                known_addresses.add(street)
            report.published.append(item)
        say(f"сверка: {min(i + len(batch), len(candidates))}/{len(candidates)}, опубликовано {len(report.published)}, "
            f"потрачено ${spent_by(since=started):.2f}")
    return report


def _safe_search(query: str, report: Report) -> list[dict]:
    close_old_connections()
    try:
        return search(query)
    except BotError as exc:
        report.notes.append(f"поиск «{query}»: {exc}"[:300])
        return []
    except Exception as exc:  # noqa: BLE001
        log.warning("food search %s: %s", query, exc)
        return []
    finally:
        close_old_connections()
