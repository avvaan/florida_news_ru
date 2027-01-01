import html
import json

from django import template
from django.conf import settings
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.formats import date_format
from django.utils.html import conditional_escape
from django.utils.safestring import mark_safe
from django.utils.translation import gettext as _

from core.seed import SITE_OWNER
from core.typograf import typograf_html

register = template.Library()

# --- <head>: заголовок, описание и robots страницы — общие правила в одном месте (base.html) ----------------
# Длиннее этого Google обрезает заголовок в выдаче. Название сайта он показывает отдельной строкой над
# заголовком (берёт из разметки WebSite), поэтому длинному заголовку хвост «— TutFlorida» только мешает.
TITLE_MAX = 65
# Описание длиннее Google обрежет сам и где придётся; режем по границе слова.
DESCRIPTION_MAX = 155


def _page_number(context) -> int:
    """Номер страницы списка (2, 3 …) или 1: все списки кладут в контекст page_obj."""
    number = getattr(context.get("page_obj"), "number", 1)
    return number if isinstance(number, int) and number > 1 else 1


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


class HeadTextNode(template.Node):
    """{% seotitle %}…{% endseotitle %} и {% seodescription %}…{% endseodescription %} вокруг блока шаблона."""

    def __init__(self, nodelist, kind):
        self.nodelist, self.kind = nodelist, kind

    def render(self, context):
        text = self.nodelist.render(context)  # уже экранировано шаблоном
        page = _page_number(context)
        if self.kind == "title":
            return seo_title(text, page)
        return seo_description(text, page)


def seo_title(text: str, page: int = 1) -> str:
    """Заголовок страницы: в одну строку; у страниц 2+ — номер; длинному — без названия сайта в конце."""
    text = _one_line(text)
    suffix = f" — {settings.SITE_NAME}"
    branded = text.endswith(suffix)
    core = text[: -len(suffix)] if branded else text
    if page > 1:
        core = f"{core} — {_('страница %(n)s') % {'n': page}}"
    full = f"{core}{suffix}" if branded else core
    return full if len(html.unescape(full)) <= TITLE_MAX else core


def seo_description(text: str, page: int = 1) -> str:
    """Описание страницы: в одну строку (без переносов из базы), не длиннее DESCRIPTION_MAX, у страниц 2+ — номер."""
    text = _one_line(text)
    plain = html.unescape(text)
    if len(plain) > DESCRIPTION_MAX:  # с многоточием — не длиннее DESCRIPTION_MAX
        text = conditional_escape(plain[:DESCRIPTION_MAX].rsplit(" ", 1)[0].rstrip(" ,;:—-.") + "…")
    if page > 1:
        text = f"{text} {_('Страница %(n)s.') % {'n': page}}"
    return text


def _head_text_tag(kind):
    def tag(parser, token):
        nodelist = parser.parse((f"endseo{kind}",))
        parser.delete_first_token()
        return HeadTextNode(nodelist, kind)
    return tag


register.tag("seotitle", _head_text_tag("title"))
register.tag("seodescription", _head_text_tag("description"))


class RobotsNode(template.Node):
    """{% seorobots %}…{% endseorobots %}: страницы 2+ любого списка — всегда noindex (docs/SEO_RULES.md)."""

    def __init__(self, nodelist):
        self.nodelist = nodelist

    def render(self, context):
        value = _one_line(self.nodelist.render(context))
        if _page_number(context) > 1 and "noindex" not in value:
            return "noindex, follow"
        return value


@register.tag
def seorobots(parser, token):
    nodelist = parser.parse(("endseorobots",))
    parser.delete_first_token()
    return RobotsNode(nodelist)


@register.filter
def absolute(path: str) -> str:
    if path.startswith("http"):
        return path
    return f"{settings.SITE_URL}{path}"


@register.filter
def oneline(text) -> str:
    """Текст в одну строку (описания из базы бывают с абзацами): {{ description|oneline }}."""
    return _one_line(text or "")


@register.filter(needs_autoescape=True)
def nbsp_ru(value, lang=None, autoescape=True):
    """Типографика видимого текста: неразрывный пробел после предлогов и коротких слов, между числом и единицей,
    в инициалах и перед тире (core/typograf.py): {{ article.tr.title|nbsp_ru }}.

    Список коротких слов — по языку страницы (на /uk/ — украинский), можно задать: |nbsp_ru:"uk".
    Обычный текст сначала экранируется, готовый HTML (блоки гайдов, |linebreaksbr) меняется только в тексте
    между тегами. Только для видимого текста: в <title>, meta, alt/title и JSON-LD фильтр не ставим.
    """
    if value is None or value == "":
        return value
    html_text = conditional_escape(value) if autoescape else str(value)
    return mark_safe(typograf_html(str(html_text), lang))


@register.simple_tag(takes_context=True)
def page_url(context, number) -> str:
    """Адрес страницы number того же списка (includes/pager.html).

    Фильтры из адреса сохраняются (иначе «Ещё новости» с ленты «тема в регионе» уводит в общую ленту),
    а у первой страницы ?page не пишем: /region/miami/?page=1 — второй адрес той же страницы.
    """
    request = context["request"]
    params = request.GET.copy()
    params.pop("page", None)
    if int(number) > 1:
        params["page"] = number
    query = params.urlencode()
    return f"{request.path}?{query}" if query else request.path


@register.simple_tag
def region_description(region) -> str:
    """Описание страницы региона для поисковой выдачи: «описание для SEO» из базы плюс о чём и как пишем.

    Одного описания из базы («Новости Джексонвилла на русском») мало: Google показывает до ~160 знаков,
    короткое описание он чаще заменяет случайным куском страницы.
    """
    lead = str(loc(region, "description")).rstrip(" .")
    if region.is_statewide:  # в описании штата темы уже перечислены
        return _("%(lead)s — коротко и со ссылкой на первоисточник.") % {"lead": lead}
    full = _("%(lead)s: погода и ураганы, ЧП, законы, дороги, жильё и цены — коротко и со ссылкой "
             "на первоисточник.") % {"lead": lead}
    if len(full) <= DESCRIPTION_MAX:
        return full
    # у длинного описания (Майами с пятью городами) — короткий перечень: иначе фразу обрежет на полуслове
    return _("%(lead)s: погода, ЧП, законы и цены — коротко, со ссылкой на первоисточник.") % {"lead": lead}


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


# Штат Флорида для spatialCoverage / areaServed. У типа State нет свойства addressCountry (оно у PostalAddress) —
# страну указываем через containedInPlace.
FLORIDA = {"@type": "State", "name": "Florida", "containedInPlace": {"@type": "Country", "name": "United States"}}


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
    if photo := author.photo_url:  # только если файл на месте: битая картинка в разметке хуже её отсутствия
        data["image"] = absolute(photo)
    if links := author.link_list:
        data["sameAs"] = links
    return data


def editorial_author() -> dict:
    return {"@type": "Organization", "name": _("Редакция %(site)s") % {"site": settings.SITE_NAME},
            "url": f"{settings.SITE_URL}{reverse('core-about')}"}


@register.simple_tag(takes_context=True)
def organization_jsonld(context) -> str:
    """Издание целиком — на главной и на «О проекте»: кто мы, где работаем, на каких языках, где нас найти.

    Настройки сайта и ссылку на канал берём из контекста страницы (core.context_processors.site) — без
    лишних запросов к базе.
    """
    data = {"@context": "https://schema.org", **publisher(), "alternateName": "Тут Флорида",
            "areaServed": FLORIDA,
            "knowsLanguage": [code for code, _name in settings.LANGUAGES]}
    # Официальные страницы в соцсетях (sameAs): так Google связывает сайт с каналом и страницей.
    profiles = [context.get("telegram_url") or ""]
    if settings.FACEBOOK_PAGE_ID.isdigit():
        profiles.append(f"https://www.facebook.com/{settings.FACEBOOK_PAGE_ID}")
    if profiles := [url for url in profiles if url]:
        data["sameAs"] = profiles
    if email := getattr(context.get("site_conf"), "contact_email", ""):
        data["contactPoint"] = {"@type": "ContactPoint", "contactType": "newsroom", "email": email,
                                "availableLanguage": data["knowsLanguage"]}
    return _jsonld(data)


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
    if article.region:  # у общештатных новостей место — сам штат, а не «Весь штат, Florida»
        place = "Florida" if article.region.is_statewide else f"{loc(article.region, 'name')}, Florida"
        data["contentLocation"] = {"@type": "Place", "name": place}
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
        "spatialCoverage": FLORIDA,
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
def collection_jsonld(name, description, url, items, modified=None) -> str:
    """CollectionPage со списком ссылок: гайды, заметки региона, рубрики или тега.
    modified — когда подборка менялась по существу (дата или дата со временем): уходит в dateModified."""
    return _jsonld({
        "@context": "https://schema.org",
        "@type": "CollectionPage",
        "name": str(name),
        "description": str(description),
        "url": absolute(str(url)),
        "inLanguage": lang(),
        **({"dateModified": modified.isoformat()} if modified else {}),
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


def business_type(category, item) -> str:
    """Тип записи справочника для разметки. LocalBusiness и его подтипы (Dentist, Church…) Google принимает
    только с адресом, а у трети записей его нет (риелторы, переводчики, мастера на выезде) — они Organization."""
    return (category.schema_type or "LocalBusiness") if item.address else "Organization"


def business_address(item) -> dict | None:
    """PostalAddress записи: улица, если известна, и город."""
    if not (item.address or item.city):
        return None
    return {"@type": "PostalAddress", **({"streetAddress": item.address} if item.address else {}),
            **({"addressLocality": item.city} if item.city else {}), "addressRegion": "FL", "addressCountry": "US"}


@register.simple_tag
def directory_jsonld(category, listings) -> str:
    """ItemList записей справочника: бизнесы — LocalBusiness (или Church и т. п.; без адреса — Organization),
    ссылки — WebSite."""
    def entry(item):
        if category.kind == "links":
            return {"@type": "WebSite", "name": item.name, "url": item.url, "description": loc(item, "description")}
        # в списке — только первый абзац: полное описание живёт на странице записи
        lede = next(iter(paragraphs(loc(item, "description"))), "")
        data = {"@type": business_type(category, item), "name": item.name, "description": lede}
        if item.url:
            data["url"] = item.url
        if item.phone:
            data["telephone"] = item.phone
        if address := business_address(item):
            data["address"] = address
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
    """LocalBusiness (или Church, Dentist…; без адреса — Organization) со средней оценкой и последними отзывами
    читателей."""
    data = {"@context": "https://schema.org", "@type": business_type(item.category, item),
            "name": item.name, "url": absolute(item.get_absolute_url())}
    if description := loc(item, "description"):
        data["description"] = description
    if item.url:
        data["sameAs"] = item.url
    if item.phone:
        data["telephone"] = item.phone
    if address := business_address(item):
        data["address"] = address
    if item.photo:
        data["image"] = absolute(item.photo.sized(1200))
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
