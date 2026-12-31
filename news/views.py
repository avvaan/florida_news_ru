from datetime import timedelta

from django.conf import settings
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.db.models.functions import Length
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy

from ads.models import AdBanner
from classifieds.models import Ad
from core.i18n import is_uk
from core.models import SiteSettings
from experts.context_processors import ask_buttons
from guides.models import Guide
from sources.models import WeatherAlert

from .models import BUSINESS, HIDDEN_IN_NAV, SUBSTANTIAL_CHARS, Article, Region, Tag, Topic

PER_PAGE = 20
# Тег, где полноценных заметок меньше, закрыт noindex — на него не ссылаемся, чтобы Google не тратил обход.
TAG_MIN_ARTICLES = 3
# Раздел «Акции» или «Сделки» с меньшим числом заметок — почти пустая страница: noindex и не в sitemap.
SECTION_MIN_ARTICLES = 3


# Поля, которых карточки в лентах не показывают: полный текст и служебное. Лента без них легче в разы.
CARD_DEFER = ("body", "body_uk", "for_you", "for_you_uk", "verification")


def published():
    return Article.objects.published().select_related("region", "topic")


def cards():
    """Опубликованные заметки для лент и блоков: без полного текста (карточке он не нужен)."""
    return published().defer(*CARD_DEFER)


def active_alerts():
    alerts = WeatherAlert.objects.filter(is_active=True, is_hidden=False).filter(
        Q(expires__isnull=True) | Q(expires__gte=timezone.now())
    )
    order = {"Extreme": 0, "Severe": 1, "Moderate": 2, "Minor": 3, "Unknown": 4}
    return sorted(alerts, key=lambda a: (order.get(a.severity, 5), a.expires or timezone.now()))


def ads_for(region=None) -> dict:
    """Баннер на каждое место страницы — одним запросом: в каждом месте первый по приоритету, среди равных случайный."""
    slots = (AdBanner.Slot.TOP, AdBanner.Slot.SIDEBAR, AdBanner.Slot.INFEED)
    found = dict.fromkeys(slots)
    for banner in AdBanner.objects.running(slots, region):
        if found[banner.slot] is None:
            found[banner.slot] = banner
    return found


def urgent_strip():
    """Плашка «Срочно»: только пока не истёк срок (expires_at — окончание предупреждения NWS или +6 часов)."""
    now = timezone.now()
    return cards().filter(is_urgent=True).filter(
        Q(expires_at__gt=now) | Q(expires_at__isnull=True, published_at__gte=now - timedelta(hours=6))
    )[:4]


def _filtered(region=None, topic=None):
    qs = cards()
    if topic is None:
        qs = qs.exclude(topic__slug=BUSINESS)  # у бизнеса своя страница /business/
    if region and not region.is_statewide:
        qs = qs.for_region(region)
    elif region:
        qs = qs.filter(region=region)
    if topic:
        qs = qs.filter(topic__slug__in=topic.page_slugs)  # «ЧП» вместе с «Происшествиями»
    return qs


def is_substantial(article) -> bool:
    """Заметка, которую не стыдно поставить на главное место: развёрнутая или оставленная редактором в индексе.
    Короткая «X случилось, подробностей пока нет» на месте главной темы подрывает доверие ко всему сайту."""
    length = getattr(article, "body_len", None)
    return article.keep_indexed or length is None or length >= SUBSTANTIAL_CHARS


def substantial_first(articles):
    """Устойчиво: сначала полноценные заметки, потом короткие — внутри групп порядок прежний."""
    return sorted(articles, key=lambda a: not is_substantial(a))


def pick_lead(articles):
    """Главная тема: свежее срочное за 12 часов, иначе самое важное за сутки, иначе последнее.
    Среди несрочных — только полноценные заметки, если такие есть."""
    if not articles:
        return None
    now = timezone.now()
    recent = [a for a in articles if a.published_at >= now - timedelta(hours=24)]
    urgent = [a for a in recent if a.is_urgent and a.published_at >= now - timedelta(hours=12)]
    if urgent:
        return urgent[0]
    by_score = sorted(recent, key=lambda a: -(a.score or 0))
    return (substantial_first(by_score) or substantial_first(articles))[0]


def featured_pick():
    """Материал, который редакция поставила справа от главной темы (настройки сайта), если он ещё в силе."""
    site = SiteSettings.load()
    article, now = site.featured_article, timezone.now()
    if (article and article.status == Article.Status.PUBLISHED and article.published_at
            and article.published_at <= now and (site.featured_until is None or site.featured_until > now)):
        return article
    return None


LEAD_MORE = 4  # сколько свежих заметок подложить под главную тему (front.js покажет столько, сколько влезет)


HOME_ADS = 4  # свежие объявления в блоке на главной


def front(request, region=None, topic=None, template="news/front.html", extra=None):
    """Главная и страницы регионов/тем: одна и та же лента с фильтрами."""
    # Фильтры в адресе главной: /?region=miami&topic=weather — вариант ленты «тема в регионе» (noindex).
    # Один фильтр — это уже страница региона или темы: одна страница — один адрес, поэтому 301 на неё.
    is_filter = False
    if region is None and topic is None and ("region" in request.GET or "topic" in request.GET):
        region = Region.objects.filter(slug=request.GET.get("region") or "").first()
        topic = Topic.objects.exclude(slug__in=HIDDEN_IN_NAV).filter(slug=request.GET.get("topic") or "").first()
        if bool(region) != bool(topic):
            target = (region or topic).get_absolute_url()
            page = request.GET.get("page") or ""
            return redirect(f"{target}?page={page}" if page.isdigit() and int(page) > 1 else target, permanent=True)
        is_filter = bool(region and topic)
    qs = _filtered(region, topic).annotate(body_len=Length("body"))

    page_number = request.GET.get("page") or 1
    paginator = Paginator(qs, PER_PAGE)
    page = paginator.get_page(page_number)
    first_page = page.number == 1

    top, feed = [], list(page.object_list)
    # Главная тема видна на каждой странице ленты: на второй и дальше — та же, что на первой.
    lead = pick_lead(feed if first_page else list(qs[:PER_PAGE]))
    if lead in feed:
        feed.remove(lead)
    if first_page:
        # Плитки под главной — три самые свежие полноценные заметки; короткие остаются в ленте.
        top = substantial_first(feed)[:3]
        feed = [a for a in feed if a not in top]

    since = timezone.now() - timedelta(hours=24)
    shown = [a.pk for a in ([lead] if lead else []) + top]
    most_important = list(
        qs.filter(published_at__gte=since).exclude(pk__in=shown).order_by("-score", "-published_at")[:5]
    )
    if first_page and lead:  # дайджест стоит рядом с главной темой — в ленте те же заметки не повторяем
        digest = {a.pk for a in most_important}
        feed = [a for a in feed if a.pk not in digest]

    # Под главной темой — ещё несколько свежих заметок: закрывают пустоту, когда колонка справа выше.
    # Сколько из них влезает, решает front.js; лишние он переносит в начало ленты, так что ничего не теряется.
    lead_more = []
    if first_page and lead:
        lead_more, feed = feed[:LEAD_MORE], feed[LEAD_MORE:]

    # Карточка редакции справа от главной темы — только на главной; саму заметку ниже не повторяем.
    featured = featured_pick() if region is None and topic is None and first_page and lead else None
    if featured and featured.pk == lead.pk:
        featured = None
    if featured:
        top = [a for a in top if a.pk != featured.pk]
        lead_more = [a for a in lead_more if a.pk != featured.pk]
        feed = [a for a in feed if a.pk != featured.pk]
        most_important = [a for a in most_important if a.pk != featured.pk][:4]
    # Если редакция ничего не поставила — на этом месте «Гайд дня», каждый день другой.
    daily_guide = Guide.objects.of_the_day() if region is None and topic is None and first_page and lead and not featured else None
    # Гайды для блоков страницы — одним запросом (без текстов).
    all_guides = list(Guide.objects.cards())
    # В ленте — баннер гайдов: новый гайд неделю после публикации, потом случайные гайды.
    guide_banner = (Guide.objects.banner(exclude=[daily_guide], guides=all_guides)
                    if region is None and topic is None and first_page else None)
    # «Лента и блоги» — компактная карточка в дайджесте справа: свежий пост читателя или ИИ-автора и счётчик.
    lenta_banner = None
    if region is None and topic is None and first_page and lead:
        from lenta.models import lenta_teaser

        lenta_banner = lenta_teaser()

    context = {
        "region": region,
        "topic": topic,
        "lead": lead,
        "lenta_banner": lenta_banner,
        "featured": featured,
        "daily_guide": daily_guide,
        "guide_banner": guide_banner,
        # Блок объявлений — только на главной; при пустой доске в нём остаётся приглашение разместить своё.
        "latest_ads": (Ad.objects.active().newest().select_related("category", "region").prefetch_related("photos")[:HOME_ADS]
                       if region is None and topic is None and first_page else None),
        "top": top,
        "lead_more": lead_more,
        "feed": feed,
        "page_obj": page,
        "most_important": most_important,
        "alerts": active_alerts(),
        "urgent": urgent_strip(),
        "ads": ads_for(region),
        "is_filter": is_filter,
        # Адрес варианта «тема в регионе» для canonical и og:url: только свои параметры, без меток вроде utm.
        "filter_url": (f"{reverse('news:home')}?region={region.slug}&topic={topic.slug}"
                       + (f"&page={page.number}" if page.number > 1 else "")) if is_filter else "",
        "is_home": region is None and topic is None and first_page,
        "ask_buttons": ask_buttons() if region is None and topic is None and first_page else [],
        # Лента раздела для <link rel="alternate"> в шапке (у общей ленты своя строка в base.html).
        "section_feed": (reverse("news:rss-region", args=[region.slug]) if region else
                         reverse("news:rss-topic", args=[topic.slug]) if topic and topic.slug not in HIDDEN_IN_NAV
                         else ""),
        # На главной ниже есть полный блок гайдов — справа хватит пяти, иначе на телефоне страница в 14 экранов.
        "guides": Guide.objects.featured(limit=5 if region is None and topic is None else 8, guides=all_guides),
        "guide_sections": Guide.objects.by_section(all_guides) if region is None and topic is None and first_page else [],
        "home_memo": max((g for g in all_guides if g.on_home), key=lambda g: g.published_at, default=None)
        if region is None and topic is None and first_page and not is_uk() else None,
        **(extra or {}),
    }
    return render(request, template, context)


def archive(request):
    """Архив новостей (/news/): все заметки подряд, от свежих к старым, без блоков первой полосы.
    Раньше адрес отдавал 404, хотя с него начинается адрес каждой заметки (/news/<slug>/)."""
    page = Paginator(cards(), PER_PAGE).get_page(request.GET.get("page") or 1)
    return render(request, "news/archive.html", {
        "feed": page.object_list, "page_obj": page, "ads": ads_for(), "urgent": urgent_strip(),
    })


def to_home(request):
    """/tag/, /topic/, /region/, /author/ без названия — страницы нет: 301 на главную своей языковой версии."""
    return redirect("news:home", permanent=True)


def region_view(request, slug):
    region = get_object_or_404(Region, slug=slug)
    return front(request, region=region)


def topic_view(request, slug):
    topic = get_object_or_404(Topic, slug=slug)
    if slug == BUSINESS or slug in HIDDEN_IN_NAV:  # одна страница — один адрес: влитые темы ведут в общий раздел
        return redirect(topic.get_absolute_url(), permanent=True)
    return front(request, topic=topic)


BUSINESS_KINDS = {"stocks": gettext_lazy("Акции"), "deals": gettext_lazy("Сделки")}


def business_view(request, kind=None):
    """Раздел «Бизнес: акции и сделки»: обзор с блоками и общая лента; /business/stocks/ и /deals/ — фильтры."""
    if kind is not None and kind not in BUSINESS_KINDS:
        raise Http404
    topic = get_object_or_404(Topic, slug=BUSINESS)
    qs = published().filter(topic__slug__in=topic.page_slugs)  # бизнес вместе с «Деньгами и ценами»
    if kind:
        qs = qs.filter(business_kind=kind)
    page = Paginator(qs, PER_PAGE).get_page(request.GET.get("page") or 1)
    overview = kind is None and page.number == 1
    stocks = list(qs.filter(business_kind="stocks")[:4]) if overview else []
    deals = list(qs.filter(business_kind="deals")[:4]) if overview else []
    shown = {a.pk for a in stocks + deals}
    return render(request, "news/business.html", {
        "topic": topic,
        "kind": kind,
        "kind_name": BUSINESS_KINDS.get(kind, ""),
        "kinds": BUSINESS_KINDS,
        "stocks": stocks,
        "deals": deals,
        "feed": [a for a in page.object_list if a.pk not in shown],  # без повторов блоков
        "page_obj": page,
        "is_thin": page.paginator.count < SECTION_MIN_ARTICLES,
        "ads": ads_for(),
        "urgent": urgent_strip(),
    })


def tag_view(request, slug):
    tag = get_object_or_404(Tag, slug=slug)
    qs = published().filter(tags=tag)
    page = Paginator(qs, PER_PAGE).get_page(request.GET.get("page") or 1)
    return render(request, "news/tag.html", {
        "tag": tag, "feed": page.object_list, "page_obj": page, "ads": ads_for(),
        "is_thin": not indexable_tags([tag]).exists(),
    })


def indexable_tags(tags=None):
    """Теги, у которых своя страница открыта для индексации: не меньше TAG_MIN_ARTICLES полноценных заметок.

    Короткие заметки (они сами закрыты noindex) не в счёт: страница из трёх коротких пересказов — такая же
    тонкая, как каждый из них. tags — среди каких тегов искать (по умолчанию среди всех).
    """
    good = Article.objects.published().substantial().values("pk")
    qs = Tag.objects.all() if tags is None else Tag.objects.filter(pk__in=[t.pk for t in tags])
    return qs.annotate(n=Count("article", filter=Q(article__in=good))).filter(n__gte=TAG_MIN_ARTICLES)


def indexable_tag_ids(tags) -> set:
    """Среди тегов tags — те, на чью страницу можно ссылаться: она открыта для индексации."""
    return set(indexable_tags(tags).values_list("pk", flat=True))


def article_view(request, slug):
    article = get_object_or_404(
        Article.objects.select_related("region", "topic").prefetch_related("tags", "sources"), slug=slug
    )
    if article.merged_into_id and article.status == Article.Status.MERGED:
        return redirect(article.merged_into.get_absolute_url(), permanent=True)  # дубль → основная заметка
    is_preview = article.status != Article.Status.PUBLISHED
    if is_preview and not request.user.is_staff:
        raise Http404
    others = cards().exclude(pk=article.pk)
    # «Похожие»: сначала полноценные заметки той же темы или региона — на них и читателю есть что прочитать,
    # и поисковик по ссылке приходит на страницу, открытую для индекса, а не на короткий пересказ с noindex.
    related = []
    for pool in (others.filter(Q(topic_id=article.topic_id) | Q(region_id=article.region_id)).substantial(),
                 others.filter(Q(topic_id=article.topic_id) | Q(region_id=article.region_id)),
                 others.substantial(), others):  # добираем свежими, чтобы колонка не пустовала
        if len(related) < 4:
            related += list(pool.exclude(pk__in=[a.pk for a in related]).order_by("-published_at")[: 4 - len(related)])
    return render(request, "news/article.html", {
        "article": article,
        "related": related,
        "ads": ads_for(article.region),
        "is_preview": is_preview,
        "urgent": urgent_strip(),
        "linked_tag_ids": indexable_tag_ids(article.tags.all()),
    })


