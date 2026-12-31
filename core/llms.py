"""/llms.txt — путеводитель по сайту для ИИ-помощников (соглашение https://llmstxt.org).

В начале по-английски: кто мы и как готовятся материалы. Дальше разделы со ссылками. Регионы, темы, гайды, рубрики
справочника и статьи «Что посетить» собираются из базы, поэтому файл не устаревает. В файл попадает только то, что
открыто для поиска, по тем же правилам, что и sitemap.xml (docs/SEO_RULES.md): раздел, закрытый noindex
(мало проверенных записей, нет перевода), здесь не упоминается.
"""

from __future__ import annotations

from django.conf import settings
from django.urls import reverse
from django.utils import translation


def _url(path: str) -> str:
    return f"{settings.SITE_URL}{path}"


def _link(title: str, path: str, note: str = "") -> str:
    title = " ".join(str(title).replace("[", "(").replace("]", ")").split())
    note = " ".join(str(note).split())
    return f"- [{title}]({_url(path)})" + (f": {note}" if note else "")


def build() -> str:
    """Текст llms.txt. Названия разделов — по-русски, как на сайте; пояснения — по-английски."""
    with translation.override(settings.LANGUAGE_CODE):  # русские адреса и названия, без префикса /uk/
        return "\n".join(_lines()) + "\n"


def _lines() -> list[str]:
    from core.models import SiteSettings
    from guides.models import Guide
    from news.feeds import feed_links
    from news.models import Article
    from news.sitemaps import (CinemaSitemap, ClassifiedSitemap, DestinationSitemap, FoodSitemap, KidsSitemap,
                               LiveMusicSitemap)
    from directory.models import Category

    conf = SiteSettings.load()
    feeds = feed_links()
    lines = [
        "# TutFlorida",
        "",
        "> TutFlorida (tutflorida.com) is an independent news and reference site for Russian- and Ukrainian-speaking "
        "residents of Florida (Miami, Orlando, Tampa, Jacksonville and the rest of the state). We publish our own "
        "short retellings of local media and official Florida sources, always with links to the primary sources, plus "
        "long practical guides and a directory of Russian-speaking businesses and services.",
        "",
        "- News is collected and published twice a day, in the morning and in the evening (Florida time). Each news "
        "note is drafted with AI from its primary sources, checked against them by an automatic fact-check, and "
        "links to those sources. Guides are published only after an editor has reviewed them.",
        "- We do not republish other outlets' articles or photos: only our own text with links. When citing us, "
        "please link the page and give its date; for facts, also link the primary source named on the page.",
        f"- Corrections: {_url(reverse('core-corrections'))}. Contact: {conf.contact_email}.",
        "- Our content is general information, not legal, immigration, medical or financial advice.",
        f"- Every section also has a Ukrainian version: the same address under /uk/ (for example "
        f"{_url('/uk/guides/')}). Ukrainian pages without a translation are not indexed.",
        "- Publisher: CITRUSTACK LLC.",
        "",
        "## News",
        "",
        _link("Главная: все новости", reverse("news:home"), f"latest news; RSS {_url(feeds['all'])}"),
    ]
    for region, feed in feeds["regions"]:
        lines.append(_link(f"Новости: {region.name}", region.get_absolute_url(),
                           f"{region.description or 'news for this region'}; RSS {_url(feed)}"))
    lines += ["", "## News by topic", ""]
    for topic, feed in feeds["topics"]:
        lines.append(_link(topic.name, topic.get_absolute_url(),
                           f"{topic.seo_description or 'news on this topic'}; RSS {_url(feed)}"))

    lines += [
        "",
        "## Weather alerts and hurricanes",
        "",
        _link("Ураганы и погода", reverse("hubs:hurricanes"),
              "active National Weather Service alerts for Florida (our copy is refreshed twice a day; for real-time "
              "alerts use weather.gov), hurricane season, evacuation zones and official county emergency links"),
    ]

    lines += ["", "## Guides", "", _link("Все гайды", reverse("guides:list"),
                                          "long reviewed guides on life in Florida, by section")]
    for section in Guide.objects.by_section():
        lines += ["", f"### {section['name']}", ""]
        for guide in section["guides"]:
            lines.append(_link(guide.title, guide.get_absolute_url(), guide.teaser))

    lines += ["", "## Things to do", "",
              _link("Афиша: куда сходить", reverse("events:list"),
                    "upcoming events in Florida sent by organisers and checked by moderation; past events are removed")]
    if KidsSitemap().items():
        lines.append(_link("Детям: кружки и секции", reverse("kids:list"),
                           "clubs and classes for children; each card shows when the editors last verified it"))
    if LiveMusicSitemap().items():
        lines.append(_link("Живая музыка", reverse("livemusic:list"),
                           "bars and restaurants with live music by day of the week; schedules show their last check"))
    if FoodSitemap().items():
        lines.append(_link("Где поесть", reverse("food:list"),
                           "restaurants and cafes by city, cuisine and occasion; each card shows its last check"))
    if CinemaSitemap().items():
        lines.append(_link("Что посмотреть", reverse("cinema:list"),
                           "films now in Florida cinemas with descriptions and sourced facts; repertoire checked daily"))

    destinations = [d for d in DestinationSitemap().items() if not isinstance(d, str)]
    if destinations:
        lines += ["", "## Places to visit", "",
                  _link("Что посетить", reverse("places:list"), "long articles about parks and sights of Florida")]
        lines += [_link(d.title, reverse("places:detail", args=[d.slug]), d.teaser) for d in destinations]

    # Те же рубрики, что в sitemap.xml (DirectorySitemap): только с действующими записями.
    categories = Category.objects.filter(listings__is_active=True).distinct().order_by("kind", "order")
    lines += ["", "## Directory", "",
              _link("Справочник", reverse("directory:index"),
                    "Russian-speaking doctors, lawyers, services and useful links in Florida; listings are not "
                    "endorsements")]
    lines += [_link(c.name, c.get_absolute_url(), c.description) for c in categories]

    if ClassifiedSitemap().items():
        lines += ["", "## Classifieds", "",
                  _link("Объявления", reverse("classifieds:index"), "classified ads from readers, moderated")]

    lines += [
        "",
        "## Immigration",
        "",
        _link("Иммиграция", reverse("hubs:immigration"),
              "immigration news and guides with official sources; general information only, not legal advice"),
        _link("Только переехали", reverse("hubs:newcomers"),
              "step-by-step checklist for new Florida residents: first week, first month, first six months"),
        "",
        "## About",
        "",
        _link("О сайте", reverse("core-about"), "who we are, how notes are prepared with AI, editors, contacts"),
        _link("Исправления", reverse("core-corrections"), "how to report an error and corrections we made"),
        "",
        "## For AI agents",
        "",
        _link("MCP server", "/mcp",
              "public Model Context Protocol server, no sign-in (Streamable HTTP without sessions; protocol "
              "2026-07-28 and 2025-11-25): search, news, active weather alerts, events, guides, directory, kids' "
              "clubs, live music, restaurants, places, plus one action — suggest an event for moderation"),
        _link("Ask", "/ask",
              "ask a question in plain language (GET /ask?query=… or POST JSON {\"query\": …}, NLWeb-style): a short "
              "answer written only from our materials, with footnotes, sources, dates and verification status"),
        "",
        "## Optional",
        "",
        _link("Sitemap", "/sitemap.xml", "all indexable pages"),
        _link("Google News sitemap", "/news-sitemap.xml", "news from the last 48 hours"),
    ]
    latest = Article.objects.published().order_by("-published_at").values_list("published_at", flat=True).first()
    if latest:
        lines += ["", f"Last news published: {latest:%Y-%m-%d %H:%M} UTC."]
    return lines
