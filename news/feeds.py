"""RSS-ленты новостей: общая (/rss/), по регионам (/rss/region/<slug>/) и по темам (/rss/topic/<slug>/).

У каждой есть украинская версия под /uk/ (адреса внутри i18n_patterns). В ленту идут анонс и ссылка, а не полный
текст. Попадает только то, что открыто для поиска по правилам docs/SEO_RULES.md, — как в sitemap.xml: короткие
заметки (Article.is_indexable) в ленту не идут, а в украинскую — только переведённые (страница /uk/ без перевода
закрыта noindex). Ссылки — только на канонический домен (SITE_URL).
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.syndication.views import Feed
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.translation import gettext_lazy

from core.i18n import is_uk

from .models import HIDDEN_IN_NAV, Article, Region, Topic

ITEMS = 30
# Короткие заметки отсеиваются в Python (длина текста), поэтому кандидатов берём с запасом.
CANDIDATES = 150


def feed_items(qs) -> list[Article]:
    """Заметки для ленты: опубликованные, открытые для поиска, на украинской версии — только переведённые."""
    qs = qs.defer("body_uk", "for_you", "for_you_uk", "verification")
    if is_uk():
        qs = qs.exclude(title_uk="")
    return [a for a in qs[:CANDIDATES] if a.is_indexable][:ITEMS]


class LatestFeed(Feed):
    title = gettext_lazy("TutFlorida — новости штата")
    description = gettext_lazy("Короткие новости Флориды на русском со ссылками на первоисточники")

    def link(self, obj=None):
        return f"{settings.SITE_URL}{reverse('news:home')}"  # / или /uk/

    def feed_url(self, obj=None):
        return f"{settings.SITE_URL}{reverse('news:rss')}"

    def articles(self, obj=None):
        return Article.objects.published().select_related("region", "topic")

    def items(self, obj=None):
        return feed_items(self.articles(obj))

    def item_link(self, item):
        return f"{settings.SITE_URL}{item.get_absolute_url()}"

    def item_guid(self, item):
        return self.item_link(item)

    item_guid_is_permalink = True

    def item_title(self, item):
        return ("🚨 " if item.urgent_now else "") + item.loc("title")

    def item_description(self, item):
        return item.loc("teaser")

    def item_pubdate(self, item):
        return item.published_at

    def item_updateddate(self, item):
        return item.revised_at or item.published_at

    def item_categories(self, item):
        return [x.loc("name") for x in (item.topic, item.region) if x is not None]


class RegionFeed(LatestFeed):
    """Новости региона плюс общештатные — как на странице региона."""

    def get_object(self, request, slug):
        return get_object_or_404(Region, slug=slug)

    def title(self, obj):
        return f"TutFlorida — {obj.loc('name')}"

    def description(self, obj):
        return obj.loc("description") or LatestFeed.description

    def link(self, obj=None):
        return f"{settings.SITE_URL}{obj.get_absolute_url()}"

    def feed_url(self, obj=None):
        return f"{settings.SITE_URL}{reverse('news:rss-region', args=[obj.slug])}"

    def articles(self, obj=None):
        qs = super().articles(obj)
        return qs.filter(region=obj) if obj.is_statewide else qs.for_region(obj)


class TopicFeed(LatestFeed):
    """Заметки темы вместе с влитыми в неё («ЧП» с «Происшествиями»). Влитые и скрытые темы — 404:
    у них нет своей страницы, а у ленты должна быть страница, на которую она ссылается."""

    def get_object(self, request, slug):
        return get_object_or_404(Topic.objects.exclude(slug__in=HIDDEN_IN_NAV), slug=slug)

    def title(self, obj):
        return f"TutFlorida — {obj.loc('name')}"

    def description(self, obj):
        return obj.loc("description") or LatestFeed.description

    def link(self, obj=None):
        return f"{settings.SITE_URL}{obj.get_absolute_url()}"

    def feed_url(self, obj=None):
        return f"{settings.SITE_URL}{reverse('news:rss-topic', args=[obj.slug])}"

    def articles(self, obj=None):
        return Article.objects.published().select_related("region", "topic").filter(topic__slug__in=obj.page_slugs)


def feed_links() -> dict:
    """Адреса лент для llms.txt и шаблонов: {"all": url, "regions": [(region, url)], "topics": [(topic, url)]}."""
    return {
        "all": reverse("news:rss"),
        "regions": [(r, reverse("news:rss-region", args=[r.slug])) for r in Region.objects.all()],
        "topics": [(t, reverse("news:rss-topic", args=[t.slug])) for t in Topic.objects.exclude(slug__in=HIDDEN_IN_NAV)],
    }
