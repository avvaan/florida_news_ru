"""Что попадает в утренний дайджест.

Блоки сверху вниз: срочное → главная тема дня → ваш город → остальная Флорида → афиша (чт, пт)
→ полезное (вт, сб) → объявления и бизнесы (ср) → реклама. Пустой блок в письмо не попадает.
Выпуск не выходит, если за сутки меньше трёх заметок и нет ничего срочного.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from django.db.models import Q
from django.utils import timezone

from ads.models import AdBanner
from classifieds.models import Ad
from directory.models import Category, Listing
from events.models import Event
from guides.models import Guide
from news.models import BUSINESS, Article
from sources.models import WeatherAlert

from .models import Mailing

MIN_ARTICLES = 3            # меньше заметок за сутки — выпуск пропускаем
WINDOW = timedelta(hours=24)
MAX_WINDOW = timedelta(hours=48)
URGENT_TTL = timedelta(hours=6)  # как на сайте: срочное без срока действует 6 часов
SEVERE = ("Extreme", "Severe")   # слабые предупреждения во Флориде почти каждый день — в письмо не берём

# Дни недели: понедельник — 0.
EVENT_DAYS = {3, 4}   # афиша на выходные — в четверг и пятницу
GUIDE_DAYS = {1, 5}   # «Полезное» — во вторник и субботу
LOCAL_DAYS = {2}      # объявления и новые бизнесы — в среду

# Гайды по сезону: сезон ураганов — июнь–ноябрь, налоги — январь–апрель.
SEASON_SECTIONS = {**dict.fromkeys(range(6, 12), "hurricanes"), **dict.fromkeys(range(1, 5), "money")}


@dataclass
class Content:
    """Всё, из чего собираются выпуски для разных городов: читается из базы один раз."""

    now: datetime
    since: datetime
    articles: list = field(default_factory=list)   # заметки за окно, важные первыми
    urgent: list = field(default_factory=list)     # действующее срочное
    alerts: list = field(default_factory=list)     # сильные погодные предупреждения
    events: list = field(default_factory=list)
    guide: Guide | None = None
    classifieds: list = field(default_factory=list)
    listings: list = field(default_factory=list)

    @property
    def date(self) -> date:
        return timezone.localtime(self.now).date()

    @property
    def worth_sending(self) -> bool:
        return len(self.articles) >= MIN_ARTICLES or bool(self.urgent or self.alerts)


@dataclass
class Digest:
    date: date
    region: object | None      # город подписчика; None — весь штат
    lead: Article | None
    urgent: list
    alerts: list
    local: list
    rest: list
    events: list
    guide: Guide | None
    classifieds: list
    listings: list
    ad: AdBanner | None

    @property
    def subject(self) -> str:
        if not self.lead:
            return f"Florida RU: главное за {self.date:%d.%m}"
        return ("🚨 " if self.lead.urgent_now else "") + self.lead.title

    @property
    def preheader(self) -> str:
        """Строка, которую почта показывает рядом с темой: что ещё в выпуске."""
        more = [a.title for a in (self.local + self.rest)[:2]]
        return "Ещё в выпуске: " + "; ".join(more) if more else (self.lead.teaser if self.lead else "")


def window_start(now: datetime) -> datetime:
    """С какого момента брать заметки: с прошлого выпуска, чтобы не было ни пропусков, ни повторов."""
    today = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    last = Mailing.objects.filter(
        kind=Mailing.Kind.DIGEST, dry_run=False, sent__gt=0, created_at__lt=today,
    ).first()
    return max(last.created_at, now - MAX_WINDOW) if last else now - WINDOW


def rank(article: Article) -> tuple:
    return (-(article.score or 0), -article.published_at.timestamp())


def collect(now: datetime | None = None) -> Content:
    now = now or timezone.now()
    since = window_start(now)
    today = timezone.localtime(now).date()
    weekday = today.weekday()
    published = (Article.objects.published().exclude(topic__slug=BUSINESS)  # у бизнеса свой раздел, как на сайте
                 .select_related("region", "topic").prefetch_related("sources"))
    content = Content(now=now, since=since)
    content.articles = sorted(published.filter(published_at__gt=since), key=rank)
    content.urgent = list(published.filter(is_urgent=True).filter(
        Q(expires_at__gt=now) | Q(expires_at__isnull=True, published_at__gte=now - URGENT_TTL)
    ))
    order = {severity: n for n, severity in enumerate(SEVERE)}
    content.alerts = sorted(
        WeatherAlert.objects.filter(is_active=True, is_hidden=False, severity__in=SEVERE)
        .filter(Q(expires__isnull=True) | Q(expires__gte=now)),
        key=lambda a: order[a.severity],
    )[:3]
    if weekday in EVENT_DAYS:
        content.events = list(
            Event.objects.upcoming().filter(starts_on__lte=today + timedelta(days=7)).select_related("region")[:30]
        )
    if weekday in GUIDE_DAYS:
        content.guide = pick_guide(today)
    if weekday in LOCAL_DAYS:
        week_ago = now - timedelta(days=7)
        content.classifieds = list(
            Ad.objects.active().filter(published_at__gte=week_ago).newest().select_related("region")[:30]
        )
        content.listings = list(
            Listing.objects.filter(is_active=True, category__kind=Category.Kind.BUSINESS, created_at__gte=week_ago)
            .select_related("category", "region").order_by("-created_at")[:20]
        )
    return content


def pick_guide(today: date) -> Guide | None:
    """Гайд выпуска: во вторник — по сезону (если такие есть), в субботу — по очереди из всех."""
    guides = list(Guide.objects.published().order_by("section", "order", "title"))
    seasonal = [g for g in guides if g.section == SEASON_SECTIONS.get(today.month)]
    pool = seasonal if seasonal and today.weekday() == min(GUIDE_DAYS) else guides
    return pool[(today.toordinal() // 7) % len(pool)] if pool else None


def _near_first(items: list, region, limit: int) -> list:
    """Сначала то, что в городе подписчика, потом остальное — порядок внутри групп сохраняется."""
    if region is None:
        return items[:limit]
    return sorted(items, key=lambda item: item.region_id != region.pk)[:limit]


def build(region, content: Content) -> Digest:
    """Выпуск для одного города (region=None — для подписчиков «на весь штат»)."""
    def for_reader(article) -> bool:
        return region is None or article.region is None or article.region.is_statewide \
            or article.region_id == region.pk

    mine = [a for a in content.articles if for_reader(a)]
    # Главная тема: действующее срочное для читателя, иначе самое важное для него, иначе самое важное в штате.
    lead = ([a for a in content.urgent if for_reader(a)] or mine or content.articles or [None])[0]
    # Полоса «Срочно» — как на сайте: всё действующее срочное по штату, в том числе из других городов.
    urgent = [a for a in content.urgent if a != lead][:3]
    local = [a for a in content.articles if region and a.region_id == region.pk and a != lead and a not in urgent][:4]
    rest = [a for a in content.articles if a != lead and a not in local and a not in urgent][:5 if local else 7]
    return Digest(
        date=content.date,
        region=region,
        lead=lead,
        urgent=urgent,
        alerts=content.alerts,
        local=local,
        rest=rest,
        events=_near_first(content.events, region, 3),
        guide=content.guide,
        classifieds=_near_first(content.classifieds, region, 3),
        listings=_near_first(content.listings, region, 2),
        ad=AdBanner.objects.running(AdBanner.Slot.INFEED, region).first(),
    )
