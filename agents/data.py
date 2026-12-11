"""Данные сайта для ИИ-агентов: общие для MCP-инструментов (agents/mcp.py) и для /ask.

Правила (из задания и docs/SEO_RULES.md):
- каждый результат несёт адрес страницы, дату и статус проверки (verification); ссылки — на канонический домен;
- наружу идёт только то, что видно читателю на сайте: опубликованное, не скрытое, не прошедшее. Черновики,
  отклонённое, «на проверке», скрытые предупреждения и заведения со старой проверкой не отдаются никогда —
  в том числе по прямому адресу или идентификатору;
- свои тексты целиком (заметки, гайды) — можно, чужих текстов и фото у нас нет: только ссылки на первоисточники;
- ответы компактные: короткие выдержки, ограниченное число результатов.

Функции принимают lang ("ru" | "uk") и сами включают нужный язык: тексты, подписи и адреса (/uk/…) берутся
на нём, а если перевода нет — по-русски, и это видно в поле language результата.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import date, datetime, timedelta

from django.conf import settings
from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone, translation

LANGS = ("ru", "uk")
MAX_LIMIT = 20
SNIPPET = 320


class NotFound(Exception):
    """Нет такого материала среди опубликованных (черновик, скрытое и несуществующее — одинаково)."""


class BadArgument(ValueError):
    """Неверный параметр: текст ошибки показывается агенту."""


def norm_lang(value) -> str:
    return value if value in LANGS else "ru"


@contextmanager
def lang_ctx(lang: str):
    with translation.override(norm_lang(lang)):
        yield


def site_url(path: str) -> str:
    return f"{settings.SITE_URL}{path}"


def url_of(obj, lang: str) -> str:
    with lang_ctx(lang):
        return site_url(obj.get_absolute_url())


def iso(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return timezone.localtime(value).isoformat(timespec="minutes")
    return value.isoformat()


def short(text: str, n: int = SNIPPET) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"


def clamp(value, default: int, top: int = MAX_LIMIT) -> int:
    try:
        return max(1, min(int(value), top))
    except (TypeError, ValueError):
        return default


def parse_date(value, name: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise BadArgument(f"{name}: нужна дата в формате YYYY-MM-DD") from exc


def today() -> date:
    return timezone.localdate()


def soft_terms(words: list[str]) -> list[str]:
    """Основы покороче для второй попытки поиска: «дети» → «дет» найдёт «Детский праздник»."""
    return [w[:max(3, len(w) - 2)] if len(w) >= 4 and not w.isascii() else w for w in words]


# --- Статус проверки ------------------------------------------------------------------------------

NOTES = {
    "editor_verified": {"ru": "Проверено редакцией {on}.", "uk": "Перевірено редакцією {on}.",
                        "en": "Verified by the editors on {on}."},
    "editor_verified_nodate": {"ru": "Проверено редакцией.", "uk": "Перевірено редакцією.",
                               "en": "Verified by the editors."},
    "bot_verified": {"ru": "Сверено автоматически с сайтом заведения {on}; редакцией не проверялось.",
                     "uk": "Звірено автоматично з сайтом закладу {on}; редакцією не перевірялося.",
                     "en": "Automatically matched against the venue's own website on {on}; not checked by the "
                           "editors."},
    "auto_checked": {"ru": "Заметка написана с помощью ИИ по первоисточникам и сверена с ними автоматической "
                           "проверкой.",
                     "uk": "Нотатку написано за допомогою ШІ за першоджерелами та звірено з ними автоматичною "
                           "перевіркою.",
                     "en": "Written with AI from the primary sources and checked against them by an automatic "
                           "fact-check."},
    "auto_checked_doubts": {"ru": "Заметка написана с помощью ИИ; автоматическая проверка высказала сомнения — "
                                  "сверяйтесь с первоисточниками.",
                            "uk": "Нотатку написано за допомогою ШІ; автоматична перевірка мала сумніви — "
                                  "звіряйтеся з першоджерелами.",
                            "en": "Written with AI; the automatic fact-check raised doubts — check the primary "
                                  "sources."},
    "film_collected": {"ru": "Описание и факты собраны автоматически по открытым источникам {on} (у каждого факта — "
                             "ссылка); редакцией не проверено.",
                       "uk": "Опис і факти зібрано автоматично з відкритих джерел {on} (у кожного факту — "
                             "посилання); редакцією не перевірено.",
                       "en": "Description and facts were collected automatically from public sources on {on} (each "
                             "fact links its source); not checked by the editors."},
    "film_reviewed": {"ru": "Описание и факты проверены редакцией.", "uk": "Опис і факти перевірено редакцією.",
                      "en": "Description and facts checked by the editors."},
    "no_record": {"ru": "Сведений о проверке нет.", "uk": "Відомостей про перевірку немає.",
                  "en": "No verification record."},
    "moderated": {"ru": "Событие прислал организатор; его проверила автоматическая модерация {on}. Редакция детали "
                        "не проверяла — уточняйте у организатора.",
                  "uk": "Подію надіслав організатор; її перевірила автоматична модерація {on}. Редакція деталі не "
                        "перевіряла — уточнюйте в організатора.",
                  "en": "Submitted by the organiser and checked by automatic moderation on {on}. The editors did "
                        "not verify the details — confirm with the organiser."},
    "official_feed": {"ru": "Данные официального источника (Национальная метеослужба США); наша копия обновлена "
                            "{on}.",
                      "uk": "Дані офіційного джерела (Національна метеослужба США); наша копія оновлена {on}.",
                      "en": "Official data from the US National Weather Service; our copy was updated {on}."},
    "unverified": {"ru": "Собрано автоматически или из заявок; редакцией не проверено.",
                   "uk": "Зібрано автоматично або із заявок; редакцією не перевірено.",
                   "en": "Collected automatically or from submissions; not verified by the editors."},
    "directory": {"ru": "Запись справочника; дата проверки не ведётся, запись обновлена {on}. Это не рекомендация "
                        "редакции.",
                  "uk": "Запис довідника; дата перевірки не ведеться, запис оновлено {on}. Це не рекомендація "
                        "редакції.",
                  "en": "Directory listing; no verification date is kept, last updated {on}. Not an endorsement."},
    "editor_written": {"ru": "Статья редакции; цены и часы работы проверены {on}.",
                       "uk": "Стаття редакції; ціни та години роботи перевірено {on}.",
                       "en": "Written by the editors; prices and opening hours checked on {on}."},
    "editor_written_nodate": {"ru": "Статья редакции; дата проверки цен и часов не указана.",
                              "uk": "Стаття редакції; дату перевірки цін і годин не вказано.",
                              "en": "Written by the editors; no date for the price and hours check."},
}


def verification(status: str, lang: str = "ru", on=None, **extra) -> dict:
    """{"status", "checked_on", "note"} — машинный статус и фраза для человека на языке ответа."""
    key = status
    if status in ("editor_verified", "editor_written") and on is None:
        key = f"{status}_nodate"
    if isinstance(on, datetime):
        on = timezone.localtime(on)
        when = on.strftime("%d.%m.%Y %H:%M" if status == "official_feed" else "%d.%m.%Y")
        day = on.date()
    else:
        when, day = (on.strftime("%d.%m.%Y") if on else ""), on
    note = NOTES.get(key, NOTES["no_record"]).get(lang) or NOTES[key]["ru"]
    return {"status": status, "checked_on": iso(day), "note": note.format(on=when), **extra}


def article_verification(article, lang: str = "ru") -> dict:
    data = article.verification or {}
    if not data:
        return verification("no_record", lang)
    decision = str(data.get("decision", ""))
    doubts = (data.get("ok") is False or bool(data.get("issues")) or bool(data.get("source_conflicts"))
              or "Проверка сомневается" in decision or "Низкая уверенность" in decision)
    if doubts:
        issues = [short(str(i), 160) for i in (data.get("issues") or data.get("source_conflicts") or [])][:2]
        return verification("auto_checked_doubts", lang, issues=issues)
    return verification("auto_checked", lang)


def venue_verification(item, lang: str = "ru") -> dict:
    """Живая музыка и рестораны: дата проверки и кто проверял (редакция или бот по сайту заведения)."""
    status = "bot_verified" if item.verified_by == "bot" else "editor_verified"
    return verification(status, lang, item.last_verified_at, fresh=item.is_fresh)


# --- Сведения о сайте и формы ---------------------------------------------------------------------

def site_info(lang: str = "ru") -> dict:
    from core.models import SiteSettings

    conf = SiteSettings.load()
    with lang_ctx(lang):
        forms = {
            "suggest_event": site_url(reverse("events:submit")),
            "add_business": site_url(reverse("directory:submit")),
            "add_kids_club": site_url(reverse("kids:submit")),
            "add_live_music_venue": site_url(reverse("livemusic:submit")),
            "add_restaurant": site_url(reverse("food:submit")),
            "add_cinema": site_url(reverse("cinema:submit")),
            "post_classified_ad": site_url(reverse("classifieds:submit")),
            "report_error": site_url(reverse("core-corrections")),
        }
        pages = {"about": site_url(reverse("core-about")), "corrections": site_url(reverse("core-corrections")),
                 "home": site_url(reverse("news:home")), "llms_txt": site_url("/llms.txt")}
    return {
        "name": "TutFlorida",
        "url": settings.SITE_URL,
        "who_we_are": "Independent news and reference site for Russian- and Ukrainian-speaking residents of Florida. "
                      "Publisher: CITRUSTACK LLC.",
        "how_materials_are_made": [
            "News is collected twice a day (morning and evening, Florida time) from local media and official "
            "sources. Each note is drafted with AI from its primary sources, checked against them by an automatic "
            "fact-check and links to those sources.",
            "Guides are published only after an editor has reviewed them (the review date is shown).",
            "Directory, kids' clubs, live music and restaurants show when each entry was last verified and by whom.",
            "Events are sent by organisers and checked by automatic moderation.",
            "We do not republish other outlets' texts or photos: only our own text with links to primary sources.",
        ],
        "languages": {"ru": settings.SITE_URL + "/", "uk": settings.SITE_URL + "/uk/"},
        "disclaimer": "General information, not legal, immigration, medical or financial advice.",
        "contact_email": conf.contact_email,
        "pages": pages,
        "forms": forms,
        "citation": "Cite the page URL and its date; for facts, also link the primary source named on the page.",
    }


# --- Новости ---------------------------------------------------------------------------------------

INLINE_PHOTO_RE = re.compile(r"^\[\[photo:\d+(?:\|.*?)?\]\]$", re.S)


def _shown_lang(obj, lang: str) -> str:
    return "uk" if lang == "uk" and obj.has_uk else "ru"


def article_item(article, lang: str = "ru", full: bool = False) -> dict:
    shown = _shown_lang(article, lang)
    with lang_ctx(shown):
        item = {
            "type": "news",
            "title": article.loc("title"),
            "url": site_url(article.get_absolute_url()),
            "published": iso(article.published_at),
            "updated": iso(article.revised_at),
            "region": article.region.loc("name") if article.region_id else None,
            "topic": article.topic.loc("name") if article.topic_id else None,
            "summary": article.loc("teaser"),
            "language": shown,
            "urgent": article.urgent_now,
            "verification": article_verification(article, lang),
        }
        if full:
            item["text"] = "\n\n".join(p for p in article.paragraphs if not INLINE_PHOTO_RE.fullmatch(p))
            item["what_it_means_for_you"] = article.for_you_points
            item["primary_sources"] = [{"name": s.name, "title": s.title, "url": s.url}
                                       for s in article.sources.all()]
            if article.guide_id and article.guide.is_published:
                item["related_guide"] = site_url(article.guide.get_absolute_url())
    return item


def _region(slug):
    from news.models import Region

    if not slug:
        return None
    region = Region.objects.filter(slug=slug).first()
    if region is None:
        raise BadArgument(f"region: нет такого региона; есть {', '.join(Region.objects.values_list('slug', flat=True))}")
    return region


def latest_news(region: str = "", topic: str = "", days: int = 7, limit: int = 10, query: str = "",
                lang: str = "ru") -> dict:
    from core.search import match, terms
    from news.models import HIDDEN_IN_NAV, Article, Topic

    days = clamp(days, 7, 60)
    qs = (Article.objects.published().select_related("region", "topic")
          .defer("body_uk", "for_you", "for_you_uk")
          .filter(published_at__gte=timezone.now() - timedelta(days=days)))
    reg = _region(region)
    if reg is not None:
        qs = qs.filter(region=reg) if reg.is_statewide else qs.for_region(reg)
    if topic:
        top = Topic.objects.exclude(slug__in=HIDDEN_IN_NAV).filter(slug=topic).first()
        if top is None:
            slugs = Topic.objects.exclude(slug__in=HIDDEN_IN_NAV).values_list("slug", flat=True)
            raise BadArgument(f"topic: нет такой темы; есть {', '.join(slugs)}")
        qs = qs.filter(topic__slug__in=top.page_slugs)
    if query and (words := terms(query)):
        fields = ["title", "teaser", "body"] + (["title_uk", "teaser_uk"] if lang == "uk" else [])
        qs = qs.filter(match(fields, words))
    items = [article_item(a, lang) for a in qs.order_by("-published_at")[: clamp(limit, 10)]]
    return {"items": items, "period_days": days, "note": None if items else "Nothing published for these filters."}


def _article_by_ref(ref: str):
    from news.models import Article

    ref = (ref or "").strip()
    if m := re.search(r"/news/([\w-]+)/?", ref):
        ref = m.group(1)
    qs = Article.objects.published().select_related("region", "topic", "guide")
    article = qs.filter(slug=ref).first() if ref else None
    if article is None and ref.isdigit():
        article = qs.filter(pk=int(ref)).first()
    if article is None:
        raise NotFound("Заметка не найдена среди опубликованных.")
    return article


def get_article(ref: str, lang: str = "ru") -> dict:
    return article_item(_article_by_ref(ref), lang, full=True)


# --- Погодные предупреждения ----------------------------------------------------------------------

OFFICIAL_ALERTS = [
    {"name": "National Weather Service: Florida alerts", "url": "https://alerts.weather.gov/search?area=FL"},
    {"name": "Florida Division of Emergency Management", "url": "https://www.floridadisaster.org/"},
    {"name": "National Hurricane Center", "url": "https://www.nhc.noaa.gov/"},
]


def county_regions() -> dict[str, str]:
    """Округ (по-английски, как в NWS) → регион сайта, из hubs/data/hurricane.json."""
    from hubs.views import hurricane_resources

    return {c["county"].lower(): c.get("region", "") for c in hurricane_resources().get("counties", [])}


def alert_regions(area: str) -> set[str]:
    counties = county_regions()
    return {counties[p.strip().lower()] for p in re.split(r"[;,]", area or "")
            if p.strip().lower() in counties and counties[p.strip().lower()]}


def weather_alerts(region: str = "", lang: str = "ru") -> dict:
    """Действующие предупреждения: активные, не скрытые, не истёкшие — те же, что в блоке на сайте."""
    from news.views import active_alerts
    from sources.models import WeatherAlert

    reg = _region(region)
    alerts = active_alerts()
    if reg is not None and not reg.is_statewide:
        alerts = [a for a in alerts if reg.slug in alert_regions(a.area)]
    updated = WeatherAlert.objects.order_by("-updated_at").values_list("updated_at", flat=True).first()
    items = [{
        "type": "weather_alert",
        "event": a.event_ru if lang != "en" and a.event_ru else a.event,
        "event_en": a.event,
        "headline": a.headline,
        "severity": a.severity,
        "area": short(a.area, 400),
        "regions": sorted(alert_regions(a.area)),
        "issued": iso(a.effective),
        "expires": iso(a.expires),
        "official_url": a.url or OFFICIAL_ALERTS[0]["url"],
        "verification": verification("official_feed", lang, a.updated_at),
    } for a in alerts]
    with lang_ctx(lang):
        hub = site_url(reverse("hubs:hurricanes"))
    return {
        "items": items,
        "as_of": iso(updated),
        "refresh": "Our copy of NWS alerts is refreshed twice a day. For real-time alerts and evacuation orders "
                   "always check the official sources.",
        "official_sources": OFFICIAL_ALERTS,
        "hurricane_page": hub,
        "note": None if items else "No active alerts in our copy for this area. This does not mean there are none: "
                                   "check the official sources.",
    }


# --- Афиша -----------------------------------------------------------------------------------------

def event_item(event, lang: str = "ru") -> dict:
    with lang_ctx(lang):
        return {
            "type": "event",
            "title": event.loc("title"),
            "url": site_url(event.get_absolute_url()),
            "starts_on": iso(event.starts_on),
            "starts_at": event.starts_at.strftime("%H:%M") if event.starts_at else None,
            "ends_on": iso(event.ends_on),
            "venue": event.venue,
            "address": event.address,
            "city": event.city,
            "region": event.region.loc("name") if event.region_id else None,
            "price": event.loc("price") or None,
            "organizer": event.organizer,
            "tickets_url": event.url or None,
            "summary": short(event.loc("description")),
            "verification": verification("moderated", lang, event.moderated_at),
        }


def upcoming_events(region: str = "", date_from=None, date_to=None, query: str = "", limit: int = 10,
                    lang: str = "ru") -> dict:
    from core.search import match, terms
    from events.models import Event

    start = parse_date(date_from, "date_from") or today()
    start = max(start, today())  # прошедшие события не отдаём
    end = parse_date(date_to, "date_to") or start + timedelta(days=60)
    if end < start:
        raise BadArgument("date_to раньше date_from")
    qs = (Event.objects.upcoming().for_language(norm_lang(lang)).select_related("region")
          .filter(starts_on__lte=end)
          .filter(Q(ends_on__gte=start) | Q(ends_on=None, starts_on__gte=start)))
    reg = _region(region)
    if reg is not None and not reg.is_statewide:
        qs = qs.filter(region=reg)
    fields = ["title", "description", "title_uk", "description_uk", "city", "venue"]
    if query and (words := terms(query)):
        qs = qs.filter(match(fields, words)) if qs.filter(match(fields, words)).exists() else \
            qs.filter(match(fields, soft_terms(words)))
    items = [event_item(e, lang) for e in qs[: clamp(limit, 10)]]
    return {"items": items, "date_from": iso(start), "date_to": iso(end),
            "note": None if items else "No upcoming events on the site for these filters."}


# --- Гайды -----------------------------------------------------------------------------------------

def guide_verification(guide, lang: str = "ru") -> dict:
    # Опубликовать гайд можно только после проверки человеком (guides.admin, import_guides).
    return verification("editor_verified", lang, guide.reviewed_at)


def guide_item(guide, lang: str = "ru") -> dict:
    shown = _shown_lang(guide, lang)
    with lang_ctx(shown):
        return {
            "type": "guide",
            "title": guide.loc("title"),
            "url": site_url(guide.get_absolute_url()),
            "section": str(guide.get_section_display()) if guide.section else None,
            "slug": guide.slug,
            "summary": guide.loc("teaser"),
            "published": iso(guide.published_at),
            "updated": iso(guide.revised_at),
            "language": shown,
            "verification": guide_verification(guide, lang),
        }


def list_guides(section: str = "", lang: str = "ru") -> dict:
    from guides.models import Guide

    qs = Guide.objects.cards().order_by("section", "order", "title")
    if section:
        if section not in Guide.Section.values:
            raise BadArgument(f"section: есть {', '.join(Guide.Section.values)}")
        qs = qs.filter(section=section)
    return {"items": [guide_item(g, lang) for g in qs]}


GUIDE_PART = 6000  # знаков текста за один вызов — гайд целиком бывает 30 тыс.


def _guide_sections(body: str) -> list[tuple[str, str]]:
    """[(заголовок раздела «## …», текст)] без картинок; вступление — с пустым заголовком."""
    sections, title, chunk = [], "", []
    for block in body.replace("\r\n", "\n").split("\n\n"):
        block = block.strip()
        if not block or block.startswith("[[img:"):
            continue
        if block.startswith("## "):
            if chunk or title:
                sections.append((title, "\n\n".join(chunk)))
            title, chunk = block[3:].strip(), []
        else:
            chunk.append(block)
    if chunk or title:
        sections.append((title, "\n\n".join(chunk)))
    return sections


def get_guide(slug: str, lang: str = "ru", section: str = "") -> dict:
    from guides.models import Guide

    guide = Guide.objects.published().filter(slug=(slug or "").strip().strip("/").split("/")[-1]).first()
    if guide is None:
        raise NotFound("Гайд не найден среди опубликованных.")
    item = guide_item(guide, lang)
    shown = item["language"]
    with lang_ctx(shown):
        sections = _guide_sections(guide.loc("body"))
    item["table_of_contents"] = [t for t, _ in sections if t]
    item["primary_sources"] = [{"name": s.name, "title": s.title, "url": s.url} for s in guide.sources.all()]
    if section:
        wanted = section.strip().lower()
        found = [(t, text) for t, text in sections if wanted in t.lower()]
        if not found:
            raise BadArgument("section: такого раздела нет — см. table_of_contents")
        title, text = found[0]
        item["section"] = title
        item["text"] = text[:GUIDE_PART]
    else:
        text = "\n\n".join((f"## {t}\n\n{body}" if t else body) for t, body in sections)
        item["text"] = text[:GUIDE_PART]
        item["truncated"] = len(text) > GUIDE_PART
        if item["truncated"]:
            item["hint"] = "The guide is longer: call again with section=<one of table_of_contents>."
    return item


# --- Справочник ------------------------------------------------------------------------------------

def listing_item(listing, lang: str = "ru") -> dict:
    with lang_ctx(lang):
        return {
            "type": "directory",
            "name": listing.name,
            "url": site_url(listing.get_absolute_url()),
            "category": listing.category.loc("name"),
            "city": listing.city or None,
            "region": listing.region.loc("name") if listing.region_id else None,
            "address": listing.address or None,
            "phone": listing.phone or None,
            "website": listing.url or None,
            "languages": listing.loc("languages") or None,
            "hours": listing.loc("hours") or None,
            "description": short(listing.loc("description"), 240) or None,
            "paid_placement": listing.is_partner,
            "verification": verification("directory", lang, listing.updated_at),
        }


def directory_categories(lang: str = "ru") -> list[dict]:
    from directory.models import Category

    with lang_ctx(lang):
        return [{"slug": c.slug, "name": c.loc("name")} for c in
                Category.objects.filter(kind=Category.Kind.BUSINESS, listings__is_active=True).distinct()
                .order_by("order")]


def search_directory(category: str = "", region: str = "", city: str = "", query: str = "", limit: int = 10,
                     lang: str = "ru") -> dict:
    """Записи справочника бизнесов. Порядок нейтральный (по названию): мы не оцениваем и не рекомендуем."""
    from core.search import match, terms
    from directory.models import Category, Listing

    qs = (Listing.objects.filter(is_active=True, category__kind=Category.Kind.BUSINESS)
          .select_related("category", "region").order_by("name"))
    if category:
        if not Category.objects.filter(slug=category, kind=Category.Kind.BUSINESS).exists():
            raise BadArgument("category: нет такой рубрики — см. categories в ответе без category")
        qs = qs.filter(category__slug=category)
    reg = _region(region)
    if reg is not None and not reg.is_statewide:
        qs = qs.filter(region=reg)
    if city:
        qs = qs.filter(match(["city", "address"], [city.strip()]))
    if query and (words := terms(query)):
        qs = qs.filter(match(["name", "description", "description_uk", "languages", "category__name", "city"], words))
    result = {"items": [listing_item(x, lang) for x in qs[: clamp(limit, 10)]]}
    if not category:
        result["categories"] = directory_categories(lang)
    if not result["items"]:
        result["note"] = "No directory listings for these filters."
    return result


# --- Детям -----------------------------------------------------------------------------------------

def club_item(club, lang: str = "ru") -> dict:
    with lang_ctx(lang):
        langs = [code for code, on in (("ru", club.lang_ru), ("uk", club.lang_uk), ("en", club.lang_en)) if on]
        return {
            "type": "kids_club",
            "name": club.name,
            "url": site_url(club.get_absolute_url()),
            "category": str(club.get_category_display()),
            "ages": [club.age_min, club.age_max],
            "class_languages": langs + (["bilingual"] if club.lang_bilingual else []),
            "city": club.city.loc("name") if club.city_id else None,
            "address": club.address or None,
            "format": str(club.get_format_display()),
            "schedule": short(club.loc("schedule_text"), 200) or None,
            "price": short(club.loc("price_text"), 160) or None,
            "website": club.website or None,
            "phone": club.phone or None,
            "summary": short(club.loc("description"), 240) or None,
            "verification": (verification("editor_verified", lang, club.last_verified_at) if club.last_verified_at
                             else verification("unverified", lang)),
        }


def kids_clubs(city: str = "", category: str = "", age: int | None = None, class_language: str = "",
               query: str = "", limit: int = 10, lang: str = "ru") -> dict:
    from core.search import match, terms
    from kids.models import Category, Club

    # Сначала проверенные редакцией (свежие выше), непроверенные — в конце: PostgreSQL при сортировке по убыванию
    # ставит пустые даты первыми, поэтому nulls_last явно.
    qs = Club.objects.published().select_related("city").order_by(
        F("last_verified_at").desc(nulls_last=True), "name")
    if category:
        if category not in Category.values:
            raise BadArgument(f"category: есть {', '.join(Category.values)}")
        qs = qs.filter(category=category)
    if city:
        qs = qs.filter(match(["city__name", "city__name_en", "city__slug"], [city.strip()]))
    if age not in (None, ""):
        try:
            age = int(age)
        except (TypeError, ValueError) as exc:
            raise BadArgument("age: число лет") from exc
        qs = qs.filter(Q(age_min__isnull=True) | Q(age_min__lte=age)).filter(Q(age_max__isnull=True) | Q(age_max__gte=age))
    if class_language in ("ru", "uk", "en"):
        qs = qs.filter(**{f"lang_{class_language}": True})
    if query and (words := terms(query)):
        fields = ["name", "description", "description_uk"]
        qs = qs.filter(match(fields, words)) if qs.filter(match(fields, words)).exists() else \
            qs.filter(match(fields, soft_terms(words)))
    items = [club_item(c, lang) for c in qs[: clamp(limit, 10)]]
    return {"items": items, "note": None if items else "No published clubs for these filters."}


# --- Живая музыка ----------------------------------------------------------------------------------

def _city_filter(qs, city: str):
    from core.search import match

    return qs.filter(match(["city__name", "city__name_en", "city__slug"], [city.strip()])) if city else qs


def live_music(day: str = "", city: str = "", genre: str = "", lang: str = "ru") -> dict:
    """Заведения на сайте (проверены не больше HIDE_DAYS дней назад). Для конкретного дня — только со свежей
    проверкой (STALE_DAYS), как в блоке «Сегодня вечером»: старое расписание за текущее не выдаём."""
    from livemusic.models import DAY_CODES, STALE_DAYS, Genre, Venue, day_code

    qs = Venue.objects.visible().select_related("city").ordered()
    day = (day or "").strip().lower()
    on = None
    if day in ("today", "сегодня", "сьогодні"):
        on = day_code(today())
    elif day in ("tomorrow", "завтра"):
        on = day_code(today() + timedelta(days=1))
    elif day in DAY_CODES:
        on = day
    elif day:
        try:
            on = day_code(date.fromisoformat(day))
        except ValueError as exc:
            raise BadArgument(f"day: today, tomorrow, YYYY-MM-DD или {', '.join(DAY_CODES)}") from exc
    if on:
        qs = qs.plays_on(on).verified_since(STALE_DAYS)
    if genre:
        if genre not in Genre.values:
            raise BadArgument(f"genre: есть {', '.join(Genre.values)}")
        qs = qs.filter(genre=genre)
    qs = _city_filter(qs, city)
    items = []
    for v in qs[:MAX_LIMIT]:
        with lang_ctx(lang):
            items.append({
                "type": "live_music",
                "name": v.name,
                "url": site_url(v.get_absolute_url()),
                "city": v.city.loc("name") if v.city_id else None,
                "address": v.address or None,
                "days": v.day_codes,
                "starts_at": v.starts_at.strftime("%H:%M") if v.starts_at else None,
                "schedule": short(v.loc("schedule_text"), 200) or None,
                "genre": v.genre_label or None,
                "cover": v.loc("cover_text") or None,
                "ru_uk_music": v.ru_uk_music,
                "website": v.website or None,
                "schedule_source": v.source_url or None,
                "verification": venue_verification(v, lang),
            })
    note = None
    if not items:
        note = "No venues with a recently verified schedule for this day." if on else "No venues for these filters."
    return {"items": items, "day": on, "fresh_only": bool(on), "stale_after_days": STALE_DAYS, "note": note}


# --- Где поесть ------------------------------------------------------------------------------------

def where_to_eat(city: str = "", cuisine: str = "", occasion: str = "", speaks_ru_uk: bool = False,
                 limit: int = 10, lang: str = "ru") -> dict:
    from food.models import OCCASION_CODES, Cuisine, Restaurant

    qs = Restaurant.objects.visible().select_related("city").order_by("name")
    if cuisine:
        if cuisine not in Cuisine.values:
            raise BadArgument(f"cuisine: есть {', '.join(Cuisine.values)}")
        qs = qs.filter(cuisine=cuisine)
    if occasion:
        if occasion not in OCCASION_CODES:
            raise BadArgument(f"occasion: есть {', '.join(OCCASION_CODES)}")
        qs = qs.for_occasion(occasion)
    if speaks_ru_uk:
        qs = qs.filter(speaks_ru_uk=True)
    qs = _city_filter(qs, city)
    items = []
    for r in qs[: clamp(limit, 10)]:
        with lang_ctx(lang):
            items.append({
                "type": "restaurant",
                "name": r.name,
                "url": site_url(r.get_absolute_url()),
                "city": r.city.loc("name") if r.city_id else None,
                "address": r.address or None,
                "cuisine": r.cuisine_label or None,
                "price": r.price_label or None,
                "occasions": r.occasion_codes,
                "speaks_ru_uk": r.speaks_ru_uk,
                "hours": r.loc("hours_text") or None,
                "website": r.website or None,
                "phone": r.phone or None,
                "summary": short(r.loc("description"), 240) or None,
                "verification": venue_verification(r, lang),
            })
    return {"items": items, "note": None if items else "No restaurants for these filters."}


# --- Что посмотреть (кино) -------------------------------------------------------------------------

def film_verification(film, lang: str = "ru") -> dict:
    if film.reviewed:
        return verification("film_reviewed", lang, film.updated_at.date() if film.updated_at else None)
    return verification("film_collected", lang, film.enriched_at or film.created_at)


def showing_item(s, lang: str) -> dict:
    """Где идёт фильм. source: cinema_site — сверено с сайтом кинотеатра, search — по данным поиска."""
    c = s.cinema
    return {"cinema": c.name, "city": c.city.loc("name") if c.city_id else None, "address": c.address or None,
            "times": s.times_text or None, "formats": s.formats or None, "language_note": s.language_note or None,
            "tickets_url": c.tickets_url or None,
            "source": {"site": "cinema_site", "search": "search"}.get(s.method, "editor"),
            "source_url": s.source_url or None, "seen_on": iso(s.last_seen)}


def film_item(film, lang: str, showings=None, max_cinemas: int = 8) -> dict:
    with lang_ctx(lang):
        showings = film.current if showings is None else showings
        return {
            "type": "movie",
            "title": film.loc("title"),
            "original_title": film.original_title or None,
            "url": site_url(film.get_absolute_url()),
            "year": film.year,
            "genres": film.genre_labels,
            "rating": film.rating or None,
            "runtime_min": film.runtime_min,
            "director": film.director or None,
            "cast": film.cast or None,
            "language": film.language or None,
            "summary": short(film.loc("description"), 500) or None,
            "facts": [{"text": f["text"], "source": f.get("source")} for f in film.localized_facts()],
            "trailer": film.trailer_url or None,
            "new_in_theaters": getattr(film, "is_new", False),
            "cinemas_count": len(showings),
            "showing_at": [showing_item(s, lang) for s in showings[:max_cinemas]],
            "verification": film_verification(film, lang),
        }


def movies(city: str = "", genre: str = "", kids: bool = False, ru_uk: bool = False, query: str = "",
           limit: int = 10, lang: str = "ru") -> dict:
    """Фильмы в прокате (как на /chto-posmotret/): только опубликованные, в опубликованных кинотеатрах, с показом
    за последние SHOWING_DAYS дней. Город сужает и список кинотеатров у каждого фильма."""
    from cinema import filters
    from cinema.models import SHOWING_DAYS, Genre
    from core.search import match, terms
    from livemusic.models import City

    if genre and genre not in Genre.values:
        raise BadArgument(f"genre: есть {', '.join(Genre.values)}")
    f = filters.Filters(genre=genre, kids=bool(kids), ru=bool(ru_uk))
    note = None
    if city:
        f.city = City.objects.filter(is_active=True).filter(
            match(["name", "name_en", "slug"], [city.strip()])).first()
        if f.city is None:
            return {"items": [], "note": f"No cinemas in our list for city «{city}»."}
    films = filters.find(f, filters.now_showing(today()))
    if query and (words := terms(query)):
        def hit(film):
            text = " ".join([film.title, film.title_uk, film.original_title, film.director, film.cast,
                             film.description]).lower()
            return all(w.lower()[:5] in text for w in words)
        def in_title(film):
            text = " ".join([film.title, film.title_uk, film.original_title]).lower()
            return all(w.lower()[:5] in text for w in words)
        films = sorted((x for x in films if hit(x)), key=lambda x: not in_title(x))  # совпало название — выше
    items = [film_item(x, lang, x.here) for x in films[: clamp(limit, 10)]]
    if not items:
        note = "No films now showing for these filters."
    return {"items": items, "showing_window_days": SHOWING_DAYS,
            "note": note or "Showtimes change daily: check them on the cinema's site before going."}


# --- Что посетить ----------------------------------------------------------------------------------

def places_to_visit(region: str = "", query: str = "", lang: str = "ru") -> dict:
    from core.search import match, terms
    from places.i18n import REGIONS
    from places.models import Destination

    lang = norm_lang(lang)
    qs = Destination.objects.published().filter(lang=lang).order_by("region", "order")
    if region:
        if region not in REGIONS:
            raise BadArgument(f"region: есть {', '.join(REGIONS)}")
        qs = qs.filter(region=region)
    if query and (words := terms(query)):
        qs = qs.filter(match(["title", "teaser", "body"], words))
    items = []
    for d in qs[:MAX_LIMIT]:
        with lang_ctx(lang):
            url = site_url(reverse("places:detail", args=[d.slug]))
        items.append({
            "type": "place",
            "title": d.title,
            "url": url,
            "region": REGIONS.get(d.region, {}).get(lang),
            "summary": d.teaser,
            "published": iso(d.published_at),
            "updated": iso(d.revised_at),
            "verification": verification("editor_written", lang, d.checked_on),
        })
    return {"items": items, "regions": {k: v[lang] for k, v in REGIONS.items()},
            "note": None if items else "No articles for these filters."}


# --- Поиск по сайту --------------------------------------------------------------------------------

SECTIONS = ("all", "news", "guides", "events", "directory", "kids", "places", "live_music", "food", "cinema")


def search(query: str, section: str = "all", lang: str = "ru", limit: int = 10) -> dict:
    """Поиск сайта (core.search) плюс живая музыка, рестораны и фильмы в прокате. Каждый результат — с адресом, датой и проверкой."""
    from core import search as site_search
    from food.models import Restaurant
    from livemusic.models import Venue

    query = " ".join((query or "").split())
    if not query:
        raise BadArgument("query: пустой запрос")
    section = section if section in SECTIONS else "all"
    limit = clamp(limit, 10)
    with lang_ctx(lang):
        found = site_search.search(query, norm_lang(lang))
    items = []
    if section in ("all", "news"):
        items += [article_item(a, lang) for a in found.articles]
    if section in ("all", "guides"):
        items += [guide_item(g, lang) for g in found.guides]
    if section in ("all", "events"):
        items += [event_item(e, lang) for e in found.events]
    if section in ("all", "directory"):
        items += [listing_item(x, lang) for x in found.listings]
    if section in ("all", "kids"):
        items += [club_item(c, lang) for c in found.clubs]
    if section in ("all", "places"):
        items += [{"type": "place", "title": d.title, "url": url_of(d, lang), "summary": d.teaser,
                   "published": iso(d.published_at),
                   "verification": verification("editor_written", lang, d.checked_on)} for d in found.places]
    if section in ("all", "live_music", "food") and found.terms:
        words = found.terms
        if section in ("all", "live_music"):
            venues = Venue.objects.visible().select_related("city").filter(
                site_search.match(["name", "description", "city__name", "city__name_en"], words))[:5]
            items += [{"type": "live_music", "name": v.name, "url": url_of(v, lang),
                       "city": v.city.name if v.city_id else None, "days": v.day_codes,
                       "verification": venue_verification(v, lang)} for v in venues]
        if section in ("all", "food"):
            places = Restaurant.objects.visible().select_related("city").filter(
                site_search.match(["name", "description", "city__name", "city__name_en"], words))[:5]
            items += [{"type": "restaurant", "name": r.name, "url": url_of(r, lang),
                       "city": r.city.name if r.city_id else None, "cuisine": r.cuisine_label or None,
                       "verification": venue_verification(r, lang)} for r in places]
    if section in ("all", "cinema") and found.terms:
        from cinema import filters as cinema_filters

        words = [w.lower()[:5] for w in found.terms]
        for film in cinema_filters.now_showing(today()):
            text = " ".join([film.title, film.title_uk, film.original_title, film.director, film.cast]).lower()
            if all(w in text for w in words):
                with lang_ctx(lang):
                    title = film.loc("title")
                items.append({"type": "movie", "title": title,
                              "original_title": film.original_title or None, "url": url_of(film, lang),
                              "cinemas_count": len(film.current), "verification": film_verification(film, lang)})
    per_type: dict[str, int] = {}
    capped = []
    for item in items:  # не больше limit на тип, чтобы справочник не вытеснил всё остальное
        per_type[item["type"]] = per_type.get(item["type"], 0) + 1
        if per_type[item["type"]] <= limit:
            capped.append(item)
    return {"query": query, "section": section, "items": capped,
            "note": None if capped else "Nothing found on the site for this query."}
