import json

from django import template
from django.conf import settings
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.formats import date_format
from django.utils.safestring import mark_safe
from django.utils.translation import gettext as _

from core.seed import SITE_OWNER

register = template.Library()


@register.filter
def absolute(path: str) -> str:
    if path.startswith("http"):
        return path
    return f"{settings.SITE_URL}{path}"


@register.simple_tag
def cover(article, size: str = "") -> str:
    """URL обложки: size="" — 1200px webp, "640" — 640px webp, "jpg" — 1200px jpeg.

    Если у заметки есть своё фото из медиатеки — его адрес нужной ширины.
    """
    photo = getattr(article, "photo", None)
    if photo is not None:
        return photo.sized(640 if size == "640" else 1200)
    base = article.cover if hasattr(article, "cover") else str(article)
    if size == "640":
        return static(f"{base}-640.webp")
    if size == "jpg":
        return static(f"{base}.jpg")
    return static(f"{base}.webp")


@register.filter
def guide_image(guide, number) -> bool:
    """Есть ли у гайда картинка номер number (1 — обложка, 2, 3 … — в тексте): фото или иллюстрация."""
    return guide.has_image(int(number))


@register.filter
def guide_photo(guide, number):
    """Фото со стока вместо иллюстрации номер number (MediaItem) или None."""
    return guide.photo(int(number))


@register.simple_tag
def guide_src(guide, number, size: str = "") -> str:
    """URL картинки гайда: фото со стока, если подобрано, иначе иллюстрация. size: "" — 1200, "640", "jpg"."""
    return guide.image_src(int(number), str(size))


@register.filter
def plural_ru(n, forms: str) -> str:
    """{{ n|plural_ru:"минута,минуты,минут" }}"""
    one, few, many = forms.split(",")
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


@register.filter
def paragraphs(text) -> list[str]:
    """Текст, разбитый по пустым строкам: {% for p in item.description|paragraphs %}."""
    return [p.strip() for p in str(text or "").replace("\r\n", "\n").split("\n\n") if p.strip()]


@register.filter
def reading_minutes(article) -> int:
    return max(1, round(article.word_count / 180))


@register.filter
def ago(value) -> str:
    """«12 минут назад», «3 часа назад», иначе дата."""
    if not value:
        return ""
    delta = timezone.now() - value
    minutes = int(delta.total_seconds() // 60)
    if minutes < 1:
        return _("только что")
    if minutes < 60:
        return _("%(n)s %(unit)s назад") % {"n": minutes, "unit": plural_ru(minutes, _("минуту,минуты,минут"))}
    hours = minutes // 60
    if hours < 24:
        return _("%(n)s %(unit)s назад") % {"n": hours, "unit": plural_ru(hours, _("час,часа,часов"))}
    return date_format(timezone.localtime(value), "j E, H:i")  # «21 ноября, 14:05» на языке страницы


def lang() -> str:
    """Язык страницы для разметки (inLanguage): ru или uk."""
    return translation.get_language() or settings.LANGUAGE_CODE


def loc(obj, name: str):
    """Поле на языке страницы, если у модели есть перевод (Translatable), иначе как есть."""
    return obj.loc(name) if hasattr(obj, "loc") else getattr(obj, name)


@register.filter
def alert_event(alert) -> str:
    """Название погодного предупреждения на языке страницы."""
    from sources.weather import event_label

    return event_label(alert.event, alert.event_ru)


@register.filter
def alert_severity(alert) -> str:
    """Степень опасности предупреждения на языке страницы."""
    from sources.weather import severity_label

    return severity_label(alert.severity) or alert.get_severity_display()


def _jsonld(data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return mark_safe(f'<script type="application/ld+json">{payload}</script>')


def publisher() -> dict:
    """Издание и его издатель — для NewsArticle, Article и страницы «О проекте»."""
    return {
        "@type": "NewsMediaOrganization",
        "@id": f"{settings.SITE_URL}/#organization",
        "name": settings.SITE_NAME,
        "url": f"{settings.SITE_URL}/",
        "logo": {"@type": "ImageObject", "url": f"{settings.SITE_URL}{static('img/logo-512.png')}"},
        "publishingPrinciples": f"{settings.SITE_URL}{reverse('core-about')}",
        "correctionsPolicy": f"{settings.SITE_URL}{reverse('core-corrections')}",
        "parentOrganization": {
            "@type": "Organization", "name": SITE_OWNER,
            "address": {"@type": "PostalAddress", "addressRegion": "FL", "addressCountry": "US"},
        },
    }


def person(author) -> dict:
    """Автор-человек для разметки: имя, страница, должность, профили."""
    data = {"@type": "Person", "name": author.name, "url": f"{settings.SITE_URL}{author.get_absolute_url()}"}
    if role := loc(author, "role"):
        data["jobTitle"] = role
    if author.photo:
        data["image"] = f"{settings.SITE_URL}{author.photo.url}"
    if links := author.link_list:
        data["sameAs"] = links
    return data


def editorial_author() -> dict:
    return {"@type": "Organization", "name": _("Редакция %(site)s") % {"site": settings.SITE_NAME},
            "url": f"{settings.SITE_URL}{reverse('core-about')}"}


@register.simple_tag
def organization_jsonld() -> str:
    return _jsonld({"@context": "https://schema.org", **publisher()})


@register.simple_tag
def article_jsonld(article) -> str:
    url = f"{settings.SITE_URL}{article.get_absolute_url()}"
    published = article.published_at or article.created_at
    data = {
        "@context": "https://schema.org",
        "@type": "NewsArticle",
        "mainEntityOfPage": {"@type": "WebPage", "@id": url},
        "headline": article.loc("title")[:110],
        "description": article.loc("teaser"),
        "image": [absolute(cover(article, "jpg")),
                  *(absolute(block.item.sized(1200)) for kind, block in article.blocks if kind == "img")],
        "datePublished": published.isoformat(),
        "dateModified": (article.revised_at or published).isoformat(),
        "inLanguage": lang(),
        "author": person(author) if (author := article.byline_author) else editorial_author(),
        "publisher": publisher(),
        "wordCount": article.word_count,
        "isBasedOn": [s.url for s in article.sources.all()],
        "keywords": [loc(t, "name") for t in article.tags.all()],
    }
    if article.topic:
        data["articleSection"] = loc(article.topic, "name")
    if article.region:
        data["contentLocation"] = {"@type": "Place", "name": f"{loc(article.region, 'name')}, Florida"}
    return _jsonld(data)


@register.simple_tag
def guide_jsonld(guide, editor=None) -> str:
    url = f"{settings.SITE_URL}{guide.get_absolute_url()}"
    published = guide.published_at or guide.created_at
    data = {
        "@context": "https://schema.org",
        "@type": "Article",
        "mainEntityOfPage": {"@type": "WebPage", "@id": url},
        "headline": loc(guide, "title")[:110],
        "description": loc(guide, "teaser"),
        "datePublished": published.isoformat(),
        "dateModified": (guide.revised_at or published).isoformat(),
        "inLanguage": lang(),
        "author": (
            {"@type": "Organization", "name": guide.author_name, "url": guide.author_url}
            if guide.is_partner else editorial_author()
        ),
        "publisher": publisher(),
        **({"sponsor": {"@type": "Organization", "name": guide.author_name, "url": guide.author_url}}
           if guide.is_sponsored else {}),
        "citation": [s.url for s in guide.sources.all()],
        **({"editor": person(editor)} if editor else {}),
        "wordCount": guide.word_count,
        "about": [loc(t, "name") for t in guide.topics.all()],
        "spatialCoverage": {"@type": "State", "name": "Florida", "addressCountry": "US"},
    }
    if guide.section:
        data["articleSection"] = str(guide.get_section_display())
    if images := guide.image_urls:
        data["image"] = [absolute(url) for url in images]
    return _jsonld(data)


@register.simple_tag
def guide_faq_jsonld(guide) -> str:
    """FAQPage из раздела «Вопросы и ответы» гайда; пусто, если вопросов нет."""
    if not (faq := guide.faq):
        return ""
    return _jsonld({
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faq
        ],
    })


@register.simple_tag
def breadcrumbs_jsonld(*pairs) -> str:
    """{% breadcrumbs_jsonld "Главная" "/" "Гайды" "/guides/" guide.title guide.get_absolute_url %}"""
    names, urls = pairs[0::2], pairs[1::2]
    return _jsonld({
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": n, "name": str(name), "item": absolute(str(url))}
            for n, (name, url) in enumerate(zip(names, urls), start=1)
        ],
    })


@register.simple_tag
def website_jsonld() -> str:
    return _jsonld({
        "@context": "https://schema.org",
        "@type": "WebSite",
        "@id": f"{settings.SITE_URL}/#website",
        "name": settings.SITE_NAME,
        "alternateName": "Тут Флорида",
        "url": f"{settings.SITE_URL}/",
        "inLanguage": lang(),
        "publisher": {"@id": f"{settings.SITE_URL}/#organization"},
        "potentialAction": {  # поле поиска Google по сайту
            "@type": "SearchAction",
            "target": {"@type": "EntryPoint", "urlTemplate": f"{settings.SITE_URL}/poisk/?q={{search_term_string}}"},
            "query-input": "required name=search_term_string",
        },
    })


@register.simple_tag
def collection_jsonld(name, description, url, items) -> str:
    """CollectionPage со списком ссылок: гайды, заметки региона, рубрики или тега."""
    return _jsonld({
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": str(name),
        "description": str(description),
        "url": absolute(str(url)),
        "inLanguage": lang(),
        "isPartOf": {"@id": f"{settings.SITE_URL}/#website"},
        "mainEntity": {
            "@type": "ItemList",
            "itemListElement": [
                {"@type": "ListItem", "position": n, "url": absolute(item.get_absolute_url()),
                 "name": loc(item, "title")}
                for n, item in enumerate(items, start=1)
            ],
        },
    })


@register.simple_tag
def directory_jsonld(category, listings) -> str:
    """ItemList записей справочника: бизнесы — LocalBusiness (или Church и т. п.), ссылки — WebSite."""
    def entry(item):
        if category.kind == "links":
            return {"@type": "WebSite", "name": item.name, "url": item.url, "description": loc(item, "description")}
        # в списке — только первый абзац: полное описание живёт на странице записи
        lede = next(iter(paragraphs(loc(item, "description"))), "")
        data = {"@type": category.schema_type or "LocalBusiness", "name": item.name, "description": lede}
        if item.url:
            data["url"] = item.url
        if item.phone:
            data["telephone"] = item.phone
        if item.address:
            data["address"] = {"@type": "PostalAddress", "streetAddress": item.address,
                               "addressRegion": "FL", "addressCountry": "US"}
        if item.languages and "уточн" not in item.languages:  # только подтверждённые языки
            data["knowsLanguage"] = item.languages
        return data

    return _jsonld({
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": loc(category, "name"),
        "itemListElement": [{"@type": "ListItem", "position": n, "item": entry(item)}
                            for n, item in enumerate(listings, start=1)],
    })


@register.simple_tag
def listing_jsonld(item) -> str:
    """LocalBusiness (или Church, Dentist…) со средней оценкой и последними отзывами читателей."""
    data = {"@context": "https://schema.org", "@type": item.category.schema_type or "LocalBusiness",
            "name": item.name, "url": absolute(item.get_absolute_url())}
    if description := loc(item, "description"):
        data["description"] = description
    if item.url:
        data["sameAs"] = item.url
    if item.phone:
        data["telephone"] = item.phone
    if item.address:
        data["address"] = {"@type": "PostalAddress", "streetAddress": item.address,
                           "addressRegion": "FL", "addressCountry": "US"}
    reviews = [c for c in item.comments.published() if c.rating][-10:]
    if reviews:
        rating = item.comments.rating()
        data["aggregateRating"] = {"@type": "AggregateRating", "ratingValue": rating["avg"],
                                   "reviewCount": rating["count"], "bestRating": 5, "worstRating": 1}
        data["review"] = [{
            "@type": "Review", "author": {"@type": "Person", "name": c.name},
            "datePublished": f"{c.created_at:%Y-%m-%d}", "reviewBody": c.text,
            "reviewRating": {"@type": "Rating", "ratingValue": c.rating, "bestRating": 5, "worstRating": 1},
        } for c in reviews]
    return _jsonld(data)


@register.simple_tag
def person_jsonld(author) -> str:
    data = {"@context": "https://schema.org", **person(author),
            "worksFor": {"@id": f"{settings.SITE_URL}/#organization", "name": settings.SITE_NAME}}
    if author.email:
        data["email"] = author.email
    return _jsonld(data)


@register.filter
def ik(url: str, width: int = 800) -> str:
    """Картинка из ImageKit нужной ширины: {{ event.image_url|ik:640 }}"""
    from core.images import resized

    return resized(url, int(width))


@register.simple_tag
def event_jsonld(event) -> str:
    """Event для расширенных результатов Google: дата, место, цена, картинка."""
    def iso(day, time=None):
        return f"{day:%Y-%m-%d}T{time:%H:%M}" if time else f"{day:%Y-%m-%d}"

    data = {
        "@context": "https://schema.org",
        "@type": "Event",
        "name": loc(event, "title"),
        "description": loc(event, "description"),
        "startDate": iso(event.starts_on, event.starts_at),
        "eventStatus": "https://schema.org/EventScheduled",
        "eventAttendanceMode": "https://schema.org/OfflineEventAttendanceMode",
        "location": {
            "@type": "Place", "name": event.venue,
            "address": {"@type": "PostalAddress", **({"streetAddress": event.address} if event.address else {}),
                        "addressLocality": event.city, "addressRegion": "FL", "addressCountry": "US"},
        },
        "organizer": {"@type": "Organization", "name": event.organizer, **({"url": event.url} if event.url else {})},
        "url": absolute(event.get_absolute_url()),
        "inLanguage": lang(),
    }
    if event.ends_on:
        data["endDate"] = iso(event.ends_on)
    if event.image_url:
        data["image"] = [event.image_url]
    if event.is_free:
        data["isAccessibleForFree"] = True
    if event.url or event.price:
        data["offers"] = {"@type": "Offer", "url": event.url or absolute(event.get_absolute_url()),
                          "availability": "https://schema.org/InStock"}
        if event.is_free:
            data["offers"].update({"price": "0", "priceCurrency": "USD"})
    return _jsonld(data)


@register.filter
def media_sized(item, width) -> str:
    """Фото из медиатеки нужной ширины: {{ photo|media_sized:800 }}"""
    return item.sized(int(width)) if item else ""


@register.filter
def money(value) -> str:
    """{{ 1234.5|money }} → «$1 234,50», как в гайдах."""
    from guides.visit_cost import money as fmt
    return "" if value is None or value == "" else fmt(value)
