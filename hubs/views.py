import json
import re
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

from django.db.models import Q
from django.shortcuts import render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from guides.models import Guide
from news.models import Article, Region

from .models import Program

DATA = Path(__file__).parent / "data"

HURRICANE_GUIDES = ["podgotovka-k-uraganu", "zony-evakuacii", "generator-bez-ugarnogo-gaza", "posle-uragana",
                    "strahovka-doma-i-navodneniya", "zhara-molnii-techeniya-alligatory"]
IMMIGRATION_GUIDES = ["grin-karta", "grazhdanstvo-ssha", "ssn-i-itin", "prava-vo-floride-dlya-priezzhih",
                      "florida-id", "perevod-notarius-apostil", "besplatnyj-anglijskij"]
# Заметки об иммиграции: по словам в заголовке и анонсе (своей рубрики у иммиграции нет).
IMMIGRATION_WORDS = ["иммигра", "мигрант", "USCIS", "TPS", "грин-карт", "гражданств", "депорт", "виз", "parole",
                     "убежищ", "ICE", "U4U", "натурализац", "беженц"]


@lru_cache(maxsize=1)
def hurricane_resources() -> dict:
    """Официальные ссылки штата и округов (hubs/data/hurricane.json). Файл правится вручную и при деплое."""
    path = DATA / "hurricane.json"
    if not path.exists():
        return {"statewide": {}, "counties": []}
    return json.loads(path.read_text(encoding="utf-8"))


def season(today: date | None = None) -> dict:
    """Сезон ураганов в Атлантике: 1 июня — 30 ноября."""
    today = today or timezone.localdate()
    start, end = date(today.year, 6, 1), date(today.year, 11, 30)
    if start <= today <= end:
        return {"active": True, "ends": end, "days_left": (end - today).days}
    next_start = start if today < start else date(today.year + 1, 6, 1)
    return {"active": False, "starts": next_start, "days_to": (next_start - today).days}


def guides_in_order(slugs):
    found = {g.slug: g for g in Guide.objects.published().filter(slug__in=slugs)}
    return [found[s] for s in slugs if s in found]


def last_modified(guides, *checked) -> date | None:
    """Когда хаб менялся по существу — для dateModified в разметке: самая поздняя из дат проверки его данных
    (checked: даты или строки ГГГГ-ММ-ДД) и правки гайдов, на которые он ведёт."""
    stamps = [date.fromisoformat(d) if isinstance(d, str) else d for d in checked if d]
    stamps += [timezone.localtime(g.revised_at or g.published_at).date() for g in guides
               if g.revised_at or g.published_at]
    return max(stamps, default=None)


def hurricanes(request):
    from news.views import active_alerts
    from sources.models import FeedItem

    data = hurricane_resources()
    regions = {r.slug: r for r in Region.objects.filter(is_statewide=False)}
    groups = []
    for slug, region in regions.items():
        counties = [c for c in data.get("counties", []) if c.get("region") == slug]
        if counties:
            groups.append({"region": region, "counties": counties})
    others = [c for c in data.get("counties", []) if c.get("region") not in regions]
    if others:
        groups.append({"region": None, "counties": others})
    nhc = (FeedItem.objects.filter(source__url__icontains="nhc.noaa.gov",
                                   fetched_at__gte=timezone.now() - timedelta(days=7))
           .order_by("-published_at", "-fetched_at")[:8])
    nhc = list(nhc)
    for item in nhc:  # описание из фида NHC приходит с HTML — показываем короткий текст
        item.short = strip_tags_short(item.summary)
    news = Article.objects.published().filter(topic__slug="weather").order_by("-published_at")[:6]
    guides = guides_in_order(HURRICANE_GUIDES)
    return render(request, "hubs/hurricanes.html", {
        "alerts": active_alerts(), "nhc": nhc, "news": list(news), "season": season(),
        "statewide": data.get("statewide", {}), "groups": groups,
        "guides": guides, "modified": last_modified(guides, data.get("checked_on")),
    })


def immigration_news(limit=10):
    since = timezone.now() - timedelta(days=180)
    words = Q()
    for word in IMMIGRATION_WORDS:
        words |= Q(title__icontains=word) | Q(teaser__icontains=word)
    return list(Article.objects.published().filter(published_at__gte=since).filter(words)
                .order_by("-published_at")[:limit])


def immigration(request):
    from directory.models import Listing

    programs = list(Program.objects.published())
    guides = {g.slug: g for g in Guide.objects.published().filter(slug__in=[p.guide_slug for p in programs])}
    for program in programs:
        program.guide = guides.get(program.guide_slug)
    checked = max((p.checked_on for p in programs), default=None)
    lawyers = Listing.objects.active().filter(category__slug="yuristy").filter(
        Q(name__icontains="иммиграц") | Q(description__icontains="иммиграц")).count()
    hub_guides = guides_in_order(IMMIGRATION_GUIDES)
    return render(request, "hubs/immigration.html", {
        "programs": programs, "checked": checked, "news": immigration_news(),
        "guides": hub_guides, "lawyers": lawyers, "modified": last_modified(hub_guides, checked),
    })


# «Только переехали»: шаги по порядку, у каждого — гайд с подробностями. Сроки и цифры здесь не пишем:
# они в гайдах, где их проверяет редакция, — иначе на хабе устареют первыми.
NEWCOMER_STAGES = [
    {"slug": "nedelya", "title": _("В первую неделю"), "steps": [
        ("arenda-zhilya-prava-arendatora", _("Жильё: прочитайте договор аренды и узнайте свои права арендатора — депозит, ремонт, выселение.")),
        ("podklyuchenie-kommunalnyh-uslug", _("Подключите свет, воду, газ и интернет: какая компания обслуживает ваш адрес и что попросят при открытии счёта.")),
        ("bankovskij-schet-i-kreditnaya-istoriya", _("Откройте банковский счёт — с ним проще снять жильё, получать зарплату и начать кредитную историю.")),
        ("ssn-i-itin", _("Узнайте, нужен ли вам SSN или ITIN, и подайте документы: без номера не обойтись ни на работе, ни в банке.")),
        ("zony-evakuacii", _("Узнайте зону эвакуации по своему адресу — это пять минут, а во время урагана важно знать заранее.")),
    ]},
    {"slug": "mesyac", "title": _("В первый месяц"), "steps": [
        ("prava-vo-floride-dlya-priezzhih", _("Права: у новых жителей ограниченный срок, чтобы обменять права на флоридские. Что сдавать и какие документы нести.")),
        ("florida-id", _("Не водите — получите Florida ID: удостоверение личности штата пригодится везде.")),
        ("registraciya-mashiny", _("Перерегистрируйте машину и получите флоридские номера.")),
        ("avtostrahovka", _("Оформите автостраховку по требованиям Флориды — без неё машину не зарегистрируют.")),
        ("smena-adresa", _("Сообщите новый адрес: USCIS, почте, IRS и в другие ведомства.")),
        ("medstrahovka-marketplace-medicaid", _("Медстраховка: Marketplace, Medicaid или KidCare для детей — кому что положено.")),
        ("kak-najti-vracha", _("Найдите семейного врача в сети своей страховки, пока ничего не болит.")),
        ("zapis-v-shkolu", _("Дети: запишите ребёнка в школу — документы, прививки и выбор школы.")),
    ]},
    {"slug": "polgoda", "title": _("В первые полгода"), "steps": [
        ("domashnij-byudzhet", _("Составьте бюджет по американским ценам: аренда, страховки, машина и налоги.")),
        ("nalogi-shtata", _("Налоги: подоходного налога штата во Флориде нет — разберитесь, какие налоги всё же есть.")),
        ("prava-rabotnika", _("Работа: минимальная зарплата, сверхурочные и что делать, если не платят.")),
        ("besplatnyj-anglijskij", _("Английский бесплатно: курсы ESOL, библиотеки и онлайн-программы для взрослых.")),
        ("perevod-notarius-apostil", _("Переведите документы и узнайте, как признают дипломы.")),
        ("podgotovka-k-uraganu", _("Подготовьтесь к сезону ураганов заранее: запасы, документы и план семьи.")),
        ("moshennichestvo", _("Узнайте схемы мошенников против новичков: звонки «из IRS и USCIS», фальшивые «нотариусы».")),
    ]},
]


def newcomers(request):
    """Хаб «Только переехали»: что сделать в первую неделю, месяц и полгода — со ссылками на гайды."""
    from directory.models import Category

    slugs = [slug for stage in NEWCOMER_STAGES for slug, _text in stage["steps"]]
    guides = {g.slug: g for g in Guide.objects.published().filter(slug__in=slugs)}
    stages = []
    for stage in NEWCOMER_STAGES:
        steps = [{"text": text, "guide": guides[slug]} for slug, text in stage["steps"] if slug in guides]
        if steps:
            stages.append({**stage, "steps": steps})
    doctors = Category.objects.filter(slug="vrachi").first()
    hub_guides = [step["guide"] for stage in stages for step in stage["steps"]]
    return render(request, "hubs/newcomers.html", {"stages": stages, "doctors": doctors, "hub_guides": hub_guides,
                                                   "modified": last_modified(hub_guides)})


def strip_tags_short(text: str, n: int = 220) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"
