from datetime import timedelta

from django.conf import settings
from django.contrib.sitemaps import Sitemap
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone

from core.i18n import Translatable
from core.models import Author, Page
from directory.models import Category, Listing
from classifieds.models import Ad
from classifieds.models import Category as AdCategory
from events.models import Event
from guides.models import Guide
from kids.models import Club
from places.models import Destination

from .models import HIDDEN_IN_NAV, Article, Region, Topic


RU_ONLY_URL_NAMES = {"guides:visit-cost"}  # страницы только на русском: /uk/-адреса нет (404)


class SiteRootSitemap(Sitemap):
    """Sitemap без django.contrib.sites: домен берём из SITE_URL."""

    protocol = "https"
    # Украинская версия (/uk/…) — отдельными адресами со ссылками hreflang друг на друга.
    # Материалы без перевода и чужой текст (объявления) — только русский адрес.
    i18n = True
    alternates = True
    x_default = True

    def get_languages_for_item(self, item):
        if isinstance(item, Event) and item.language:  # событие только для одной версии сайта
            return [item.language]
        if isinstance(item, Translatable) and not item.has_uk:
            return [settings.LANGUAGE_CODE]
        if isinstance(item, Ad) or getattr(item, "ru_only", False):  # текст специалистов тоже не переводим
            return [settings.LANGUAGE_CODE]
        if item in RU_ONLY_URL_NAMES:
            return [settings.LANGUAGE_CODE]
        return super().get_languages_for_item(item)

    def get_domain(self, site=None):
        return settings.SITE_URL.split("://", 1)[-1]

    def get_protocol(self, protocol=None):
        return settings.SITE_URL.split("://", 1)[0]

    def images(self, item) -> list[dict]:
        """Картинки страницы для расширения image: sitemap — [{"loc", "title"}]."""
        return []

    def get_urls(self, page=1, site=None, protocol=None):
        urls = super().get_urls(page=page, site=site, protocol=protocol)
        for url in urls:
            item = url["item"]
            url["images"] = self.images(item[0] if isinstance(item, tuple) else item)
        return urls


def static_url(path: str) -> str:
    return f"{settings.SITE_URL}{static(path)}"


def absolute_url(url: str) -> str:
    return url if url.startswith("http") else f"{settings.SITE_URL}{url}"


class ArticleSitemap(SiteRootSitemap):
    changefreq = "daily"
    priority = 0.8
    limit = 5000

    def items(self):
        # короткие заметки закрыты noindex — в sitemap только полноценные материалы
        articles = Article.objects.published().select_related("topic", "photo").order_by("-published_at")
        return [a for a in articles if a.is_indexable]

    def lastmod(self, obj):
        return obj.revised_at or obj.published_at

    def images(self, item):
        if item.photo_id:  # своё фото или фото со стока (news/stock.py)
            return [{"loc": absolute_url(item.photo.sized(1200)), "title": item.title}]
        return [{"loc": static_url(f"{item.cover}.jpg"), "title": item.title}]


class SectionSitemap(SiteRootSitemap):
    changefreq = "hourly"
    priority = 0.6

    def items(self):
        return ["home", *Region.objects.all(), *Topic.objects.exclude(slug__in=HIDDEN_IN_NAV), "stocks", "deals"]

    def location(self, item):
        if item == "home":
            return reverse("news:home")
        if item in ("stocks", "deals"):
            return reverse("news:business-kind", args=[item])
        return item.get_absolute_url()

    def lastmod(self, item):
        if item == "home":
            latest = Article.objects.published().order_by("-published_at").first()
            return latest.published_at if latest else None
        return None


class PageSitemap(SiteRootSitemap):
    changefreq = "monthly"
    priority = 0.3

    def items(self):
        return Page.objects.exclude(slug="about")  # /p/about/ отдаёт 301 на /about/ — она в LegalSitemap


class LegalSitemap(SiteRootSitemap):
    changefreq = "monthly"
    priority = 0.3

    def items(self):
        return ["guides:list", "guides:visit-cost", "hubs:hurricanes", "hubs:immigration", "hubs:newcomers", "core-about", "core-dmca", "core-corrections"]

    def lastmod(self, item):
        if item == "guides:visit-cost":
            from guides.visit_cost import RULES_CHECKED
            return RULES_CHECKED
        return None

    def location(self, item):
        return reverse(item)


class GuideSitemap(SiteRootSitemap):
    changefreq = "weekly"
    priority = 0.7

    def items(self):
        return Guide.objects.published().order_by("title")

    def lastmod(self, obj):
        return obj.revised_at or obj.published_at

    def location(self, obj):
        return obj.get_absolute_url()

    def images(self, item):
        return [{"loc": absolute_url(url), "title": item.title} for url in item.image_urls]


class DestinationSitemap(SiteRootSitemap):
    """«Что посетить»: список и статьи; украинские адреса (/uk/chto-posetit/…) добавляет i18n сайтмапа."""

    changefreq = "weekly"
    priority = 0.7

    def items(self):
        # Русская версия каждой статьи — одна запись; у каждой статьи есть украинская пара (проверяет import_places).
        return ["places:list", *Destination.objects.published().filter(lang="ru").order_by("region", "order")]

    def location(self, item):
        return reverse(item) if isinstance(item, str) else reverse("places:detail", args=[item.slug])

    def lastmod(self, item):
        return None if isinstance(item, str) else item.revised_at or item.published_at

    def images(self, item):
        if isinstance(item, str):
            return []
        return [{"loc": static_url(path), "title": item.title} for path in item.image_files]


class DirectorySitemap(SiteRootSitemap):
    changefreq = "weekly"
    priority = 0.5

    def items(self):
        # пустые категории закрыты noindex — в sitemap только те, где есть записи
        # карточки бизнесов — только с отзывами или нормальным описанием (Listing.is_indexable)
        listings = (Listing.objects.filter(is_active=True, category__kind=Category.Kind.BUSINESS)
                    .with_review_count().select_related("category").order_by("category__order", "pk"))
        return ["index", *Category.objects.filter(listings__is_active=True).distinct().order_by("kind", "order"),
                *[item for item in listings if item.is_indexable]]

    def location(self, item):
        return reverse("directory:index") if item == "index" else item.get_absolute_url()


class DirectoryRegionSitemap(SiteRootSitemap):
    """Страницы «категория + регион» (/links/stomatologi/miami/) — только с MIN_REGION_PAGE и больше мест."""

    changefreq = "weekly"
    priority = 0.6

    def items(self):
        from collections import defaultdict

        from directory.views import region_pages

        by_category = defaultdict(list)
        for item in (Listing.objects.active().filter(category__kind=Category.Kind.BUSINESS)
                     .select_related("category", "region")):
            by_category[item.category].append(item)
        return [(category, region) for category in sorted(by_category, key=lambda c: c.order)
                for region in region_pages(category, by_category[category])]

    def location(self, item):
        category, region = item
        return reverse("directory:category-region", args=[category.slug, region.slug])


class EventSitemap(SiteRootSitemap):
    changefreq = "daily"
    priority = 0.6

    def items(self):
        # прошедшие и тонкие (короткое описание) события закрыты noindex — их в sitemap нет
        return ["list", *[event for event in Event.objects.upcoming() if event.is_indexable]]

    def location(self, item):
        return reverse("events:list") if item == "list" else item.get_absolute_url()

    def lastmod(self, item):
        return None if item == "list" else item.moderated_at

    def images(self, item) -> list[dict]:
        if item == "list" or not item.image_url:
            return []
        return [{"loc": item.image_url, "title": item.title}]


class ClassifiedSitemap(SiteRootSitemap):
    changefreq = "daily"
    priority = 0.5

    def items(self):
        # рубрики, где меньше MIN_INDEXABLE_ADS живых объявлений, и короткие или истёкшие объявления закрыты
        # noindex — их в sitemap нет
        from collections import Counter

        from classifieds.models import MIN_INDEXABLE_ADS

        active = list(Ad.objects.active().select_related("category").newest().prefetch_related("photos"))
        counts = Counter()
        for ad in active:
            counts[ad.category_id] += 1
            if ad.category.parent_id:
                counts[ad.category.parent_id] += 1
        cats = AdCategory.objects.filter(pk__in=[pk for pk, n in counts.items() if n >= MIN_INDEXABLE_ADS])
        index = ["index"] if len(active) >= MIN_INDEXABLE_ADS else []
        return [*index, *cats.order_by("parent_id", "order"), *[ad for ad in active if ad.is_indexable]]

    def location(self, item):
        return reverse("classifieds:index") if item == "index" else item.get_absolute_url()

    def lastmod(self, item):
        return item.moderated_at if isinstance(item, Ad) else None

    def images(self, item) -> list[dict]:
        if not isinstance(item, Ad):
            return []
        return [{"loc": p.url, "title": item.title} for p in item.public_photos()]


class KidsSitemap(SiteRootSitemap):
    """«Детям»: списки с MIN_INDEXABLE и больше кружков (остальные закрыты noindex) и опубликованные карточки."""

    changefreq = "weekly"
    priority = 0.6

    def items(self):
        from kids import seo
        from kids.views import indexable_sections

        pages = indexable_sections()
        if seo.ESA_PAGE_VERIFIED:
            pages.append("esa")
        # Карточки — только проверенные редакцией (непроверенные закрыты noindex, см. Club.is_indexable).
        return [*pages, *Club.objects.published().filter(last_verified_at__isnull=False)
                .select_related("city").order_by("pk")]

    def get_languages_for_item(self, item):
        if item == "esa":  # страница только по-русски
            return [settings.LANGUAGE_CODE]
        return super().get_languages_for_item(item)

    def location(self, item):
        if item == "esa":
            return reverse("kids:esa")
        return item.get_absolute_url()  # Club или kids.views.Section

    def lastmod(self, item):
        return item.updated_at if isinstance(item, Club) else None

    def images(self, item) -> list[dict]:
        if not isinstance(item, Club):
            return []
        return [{"loc": p.media.url, "title": item.name} for p in item.public_photos()]


class LiveMusicSitemap(SiteRootSitemap):
    """«Живая музыка»: страница раздела — только когда на ней достаточно заведений (livemusic.seo).

    Украинский адрес — только когда все заведения на странице переведены. Своих страниц у заведений пока нет.
    """

    changefreq = "weekly"
    priority = 0.5

    def items(self):
        from livemusic import seo

        self._state = seo.page_state()
        return ["list"] if self._state["ru"] else []

    def get_languages_for_item(self, item):
        return ["ru", "uk"] if self._state["uk"] else [settings.LANGUAGE_CODE]

    def location(self, item):
        return reverse("livemusic:list")

    def lastmod(self, item):
        from livemusic.models import Venue

        latest = Venue.objects.visible().order_by("-updated_at").first()
        return latest.updated_at if latest else None


class FoodSitemap(SiteRootSitemap):
    """«Где поесть»: страница раздела — только когда на ней достаточно ресторанов (food.seo); /uk/ — когда всё переведено."""

    changefreq = "weekly"
    priority = 0.5

    def items(self):
        from food import seo

        self._state = seo.page_state()
        return ["list"] if self._state["ru"] else []

    def get_languages_for_item(self, item):
        return ["ru", "uk"] if self._state["uk"] else [settings.LANGUAGE_CODE]

    def location(self, item):
        return reverse("food:list")

    def lastmod(self, item):
        from food.models import Restaurant

        latest = Restaurant.objects.visible().order_by("-updated_at").first()
        return latest.updated_at if latest else None


class CinemaSitemap(SiteRootSitemap):
    """«Что посмотреть»: страница раздела — только когда на ней достаточно фильмов (cinema.seo); /uk/ — когда всё
    переведено."""

    changefreq = "daily"
    priority = 0.5

    def items(self):
        from cinema import seo

        self._state = seo.page_state()
        return ["list"] if self._state["ru"] else []

    def get_languages_for_item(self, item):
        return ["ru", "uk"] if self._state["uk"] else [settings.LANGUAGE_CODE]

    def location(self, item):
        return reverse("cinema:list")

    def lastmod(self, item):
        from cinema.models import Film

        latest = Film.objects.now_showing().order_by("-updated_at").first()
        return latest.updated_at if latest else None


class AuthorSitemap(SiteRootSitemap):
    changefreq = "monthly"
    priority = 0.3

    def items(self):
        return Author.objects.filter(is_active=True)


class ExpertSitemap(SiteRootSitemap):
    """«Эксперты»: раздел, темы, страницы специалистов, их статьи и вопросы с ответами."""

    changefreq = "weekly"
    priority = 0.6

    def items(self):
        from experts.models import Article as ExpertArticle
        from experts.models import Expert, Question
        from experts.models import Topic as ExpertTopic

        experts = list(Expert.objects.active())
        if not experts:  # пустой раздел закрыт noindex
            return []
        return ["experts:index", *ExpertTopic.objects.filter(experts__is_active=True).distinct(), *experts,
                *ExpertArticle.objects.published().select_related("expert"), *Question.objects.published()]

    def location(self, item):
        return reverse(item) if isinstance(item, str) else item.get_absolute_url()

    def lastmod(self, item):
        return getattr(item, "revised_at", None) or getattr(item, "published_at", None)


def google_news_items():
    """Google News sitemap: только заметки за последние 48 часов."""
    since = timezone.now() - timedelta(hours=48)
    articles = Article.objects.published().filter(published_at__gte=since).order_by("-published_at")[:1000]
    return [a for a in articles if a.is_indexable]


SITEMAPS = {"sections": SectionSitemap, "articles": ArticleSitemap, "guides": GuideSitemap, "pages": PageSitemap,
            "places": DestinationSitemap,
            "authors": AuthorSitemap, "legal": LegalSitemap,
            "directory": DirectorySitemap, "directory-regions": DirectoryRegionSitemap, "events": EventSitemap,
            "classifieds": ClassifiedSitemap, "kids": KidsSitemap, "livemusic": LiveMusicSitemap,
            "food": FoodSitemap, "cinema": CinemaSitemap, "experts": ExpertSitemap}
