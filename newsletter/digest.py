"""Что попадает в выпуск рассылки. Собирается из того, что уже есть на сайте, без ИИ.

Блоки сверху вниз: срочное → главная тема → ваш город → остальная Флорида → афиша → полезное →
объявления и новые бизнесы. Пустой блок в письмо не попадает.

Утренний выпуск (каждый день): заметки с прошлого выпуска; афиша — в четверг и пятницу, гайд — во вторник
и субботу, объявления и бизнесы — в среду. Не выходит, если за сутки меньше трёх заметок и нет срочного.
Недельный выпуск (по понедельникам, тем, кто подписан раз в неделю): заметки за семь дней, афиша и гайд — всегда.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from django.db.models import Q
from django.db.models.functions import Length
from django.utils import timezone

from classifieds.models import Ad
from directory.models import Category, Listing
from events.models import Event
from guides.models import Guide
from news.models import BUSINESS, Article
from news.views import is_substantial
from sources.models import WeatherAlert

from .models import Mailing

DAILY, WEEKLY = Mailing.Kind.DAILY, Mailing.Kind.WEEKLY

MIN_ARTICLES = 3            # меньше заметок за сутки — утренний выпуск пропускаем
WINDOW = timedelta(hours=24)
MAX_WINDOW = timedelta(hours=48)
URGENT_TTL = timedelta(hours=6)  # как на сайте: срочное без срока действует 6 часов
SEVERE = ("Extreme", "Severe")   # слабые предупреждения во Флориде почти каждый день — в письмо не берём
LEAD_WORDS = 130            # главная тема: первые абзацы примерно на столько слов, дальше — ссылка на сайт

# Дни недели утреннего выпуска: понедельник — 0.
EVENT_DAYS = {3, 4}   # афиша на выходные — в четверг и пятницу
GUIDE_DAYS = {1, 5}   # «Полезное» — во вторник и субботу
LOCAL_DAYS = {2}      # объявления и новые бизнесы — в среду


@dataclass
class Content:
    """Всё, из чего собираются выпуски для разных городов и языков: читается из базы один раз."""

    kind: str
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
    def weekly(self) -> bool:
        return self.kind == WEEKLY

    @property
    def worth_sending(self) -> bool:
        if self.weekly:
            return bool(self.articles)
        return len(self.articles) >= MIN_ARTICLES or bool(self.urgent or self.alerts)


@dataclass
class Issue:
    """Выпуск для одного города. Тексты берутся на языке письма уже в шаблоне ({{ a.tr.title }})."""

    kind: str
    date: date
    region: object | None      # город подписчика; None — вся Флорида
    lead: Article | None
    urgent: list
    alerts: list
    local: list
    rest: list
    events: list
    guide: Guide | None
    classifieds: list
    listings: list

    @property
    def weekly(self) -> bool:
        return self.kind == WEEKLY

    @property
    def more(self) -> list:
        """Что ещё в выпуске, кроме главной темы, — для строки рядом с темой письма."""
        return (self.local + self.rest)[:2]


def window_start(kind: str, now: datetime) -> datetime:
    """С какого момента брать заметки. Недельный выпуск — за семь дней; утренний — с прошлого утреннего
    выпуска (не больше двух суток), чтобы не было ни пропусков, ни повторов."""
    if kind == WEEKLY:
        return now - timedelta(days=7)
    today = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
    last = Mailing.objects.filter(kind=DAILY, sent__gt=0, created_at__lt=today).first()
    return max(last.created_at, now - MAX_WINDOW) if last else now - WINDOW


def rank(article: Article) -> tuple:
    """Полноценные заметки выше коротких, внутри — по оценке важности, потом по свежести."""
    return (not is_substantial(article), -(article.score or 0), -article.published_at.timestamp())


def collect(kind: str = DAILY, now: datetime | None = None) -> Content:
    now = now or timezone.now()
    today = timezone.localtime(now).date()
    weekday = today.weekday()
    weekly = kind == WEEKLY
    published = (Article.objects.published().exclude(topic__slug=BUSINESS)  # у бизнеса свой раздел, как на сайте
                 .annotate(body_len=Length("body")).select_related("region", "topic").prefetch_related("sources"))
    content = Content(kind=kind, now=now, since=window_start(kind, now))
    content.articles = sorted(published.filter(published_at__gt=content.since), key=rank)
    content.urgent = list(published.filter(is_urgent=True).filter(
        Q(expires_at__gt=now) | Q(expires_at__isnull=True, published_at__gte=now - URGENT_TTL)
    ))
    order = {severity: n for n, severity in enumerate(SEVERE)}
    content.alerts = sorted(
        WeatherAlert.objects.filter(is_active=True, is_hidden=False, severity__in=SEVERE)
        .filter(Q(expires__isnull=True) | Q(expires__gte=now)),
        key=lambda a: order[a.severity],
    )[:3]
    if weekly or weekday in EVENT_DAYS:
        until = today + timedelta(days=21 if weekly else 7)
        content.events = list(Event.objects.upcoming(today).filter(starts_on__lte=until).select_related("region")[:40])
    if weekly or weekday in GUIDE_DAYS:
        content.guide = Guide.objects.of_the_day(today)
    if weekly or weekday in LOCAL_DAYS:
        week_ago = now - timedelta(days=7)
        content.classifieds = list(
            Ad.objects.active().filter(published_at__gte=week_ago).newest().select_related("region")[:30]
        )
        content.listings = list(
            Listing.objects.filter(is_active=True, category__kind=Category.Kind.BUSINESS, created_at__gte=week_ago)
            .select_related("category", "region").order_by("-created_at")[:20]
        )
    return content


def _near_first(items: list, region, limit: int) -> list:
    """Сначала то, что в городе подписчика, потом остальное — порядок внутри групп сохраняется."""
    if region is None:
        return items[:limit]
    return sorted(items, key=lambda item: item.region_id != region.pk)[:limit]


def build(region, content: Content, lang: str = "ru") -> Issue:
    """Выпуск для одного города (region=None — для подписчиков без города) и одной языковой версии."""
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
    events = [e for e in content.events if e.language in ("", lang)]  # событие может быть только для одной версии
    return Issue(
        kind=content.kind,
        date=content.date,
        region=region,
        lead=lead,
        urgent=urgent,
        alerts=content.alerts,
        local=local,
        rest=rest,
        events=_near_first(events, region, 6 if content.weekly else 3),
        guide=content.guide,
        classifieds=_near_first(content.classifieds, region, 3),
        listings=_near_first(content.listings, region, 2),
    )


def lead_excerpt(article: Article) -> tuple[list[str], bool]:
    """Начало главной темы на языке письма: первые абзацы примерно на LEAD_WORDS слов.
    Возвращает абзацы и признак «на сайте есть продолжение». Подзаголовки и фото внутри текста не берём."""
    from news.models import INLINE_PHOTO_RE

    paragraphs = [p for p in article.paragraphs if not p.startswith("## ") and not INLINE_PHOTO_RE.fullmatch(p)]
    taken, words = [], 0
    for p in paragraphs:
        if taken and words + len(p.split()) > LEAD_WORDS:
            break
        taken.append(p)
        words += len(p.split())
    return taken, len(taken) < len(paragraphs)
