import hashlib
import hmac
from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache

from core import honeypot
from core.i18n import current_language
from livemusic.models import City, Region

from . import filters, models, seo
from .forms import ReportForm, RestaurantSubmitForm
from .models import OCCASIONS, STALE_DAYS, Cuisine, Price, Restaurant, RestaurantReport

MAX_SUBMISSIONS_PER_IP_PER_DAY = 5
PER_PAGE = 60  # карточек на странице; страницы со 2-й — noindex (любой параметр в адресе), карта — по всей выборке
MAX_REPORTS_PER_IP_PER_DAY = 10


def ip_hash(request, purpose: str) -> str:
    """Обезличенный IP для лимитов (как в «Детям» и «Живой музыке»): сам адрес не храним."""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    ip = forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR", "")
    return hmac.new(settings.SECRET_KEY.encode(), f"{purpose}:{ip}".encode(), hashlib.sha256).hexdigest()[:32]


def chip_rows(f: filters.Filters, items) -> dict:
    """Ряды фильтров-ссылок; остальные фильтры в ссылке сохраняются, повторный клик — сбросить.
    Регионы, города, кухни и цены — только те, что есть среди ресторанов на сайте."""
    base = reverse("food:list")

    def link(**changes) -> str:
        query = urlencode({k: v for k, v in {**f.params, **changes}.items() if v})
        return f"{base}?{query}" if query else base

    def row(values, current, name, labels):
        return [{"label": labels[v], "current": current == v, "url": link(**{name: "" if current == v else v})}
                for v in values]

    occasions_present = {code for r in items for code in r.occasion_codes}
    regions = {r.city.region for r in items if r.city_id}
    cuisines = {r.cuisine for r in items if r.cuisine}
    prices = {r.price for r in items if r.price}
    city_qs = City.objects.filter(is_active=True, pk__in={r.city_id for r in items})
    if f.region:
        city_qs = city_qs.filter(region=f.region)
    return {
        "occasions": [{"label": label, "current": f.occasion == code,
                       "url": link(occasion="" if f.occasion == code else code)}
                      for code, _field, label in OCCASIONS if code in occasions_present or code == f.occasion],
        "regions": [{"label": label, "current": f.region == value,
                     "url": link(region="" if f.region == value else value, city="")}
                    for value, label in Region.choices if value in regions or value == f.region],
        "cities": [{"label": c.loc("name"), "current": f.city is not None and c.pk == f.city.pk,
                    "url": link(city="" if f.city and c.pk == f.city.pk else c.slug)} for c in city_qs],
        "cuisines": row([v for v in Cuisine.values if v in cuisines or v == f.cuisine], f.cuisine, "cuisine",
                        dict(Cuisine.choices)),
        "prices": row([v for v in Price.values if v in prices or v == f.price], f.price, "price", dict(Price.choices)),
        "ru": {"current": f.ru, "url": link(ru="" if f.ru else "1")},
        "all_occasions": link(occasion=""), "all_regions": link(region="", city=""), "all_cities": link(city=""),
        "all_cuisines": link(cuisine=""), "all_prices": link(price=""),
    }


def map_points(items) -> list[dict]:
    """Метки карты (static/js/livemusic-map.js — та же карта, что у «Живой музыки»)."""
    points = []
    for r in items:
        if point := r.point:
            when = " · ".join(x for x in (str(r.cuisine_label), r.price_label.split(" — ")[0] if r.price else "") if x)
            points.append({"lat": round(point[0], 5), "lng": round(point[1], 5), "name": r.name, "url": f"#{r.anchor}",
                           "city": r.city.loc("name") if r.city_id else "", "exact": r.point_is_exact,
                           "when": when, "today": False, "today_time": ""})
    return points


def restaurant_list(request):
    on = models.today()
    f = filters.parse(request.GET)
    visible = list(Restaurant.objects.visible(on).select_related("city"))
    items = list(filters.find(f, on))
    page_obj = Paginator(items, PER_PAGE).get_page(request.GET.get("page") or 1)
    state = seo.page_state(on)
    crumbs = seo.breadcrumbs()
    return render(request, "food/list.html", {
        "f": f, "items": page_obj.object_list, "count": len(items), "page_obj": page_obj, "total": len(visible),
        "today": on, "stale_days": STALE_DAYS, "chips": chip_rows(f, visible), "points": map_points(items),
        "indexable": seo.is_indexable(state, current_language(), request.GET),
        "uk_alternate": {"has_uk": state["uk"]},
        "crumbs": crumbs[:1], "breadcrumbs_ld": seo.dumps(seo.breadcrumbs_jsonld(crumbs)),
        "itemlist_ld": seo.dumps(seo.itemlist_jsonld(_("Где поесть во Флориде"), page_obj.object_list))
        if items and f.is_empty and page_obj.number == 1 else "",
    })


@never_cache
def submit(request):
    form = RestaurantSubmitForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if honeypot.tripped(form):  # ловушка для ботов: им молча «спасибо»
            return redirect("food:submit-done")
        key = ip_hash(request, "food-submit")
        recent = Restaurant.objects.filter(ip_hash=key, created_at__gte=timezone.now() - timedelta(hours=24))
        if recent.count() >= MAX_SUBMISSIONS_PER_IP_PER_DAY:
            form.add_error(None, _("С этого адреса уже отправлено несколько заявок за сутки. Попробуйте завтра."))
        else:
            item = form.save(commit=False)
            item.ip_hash = key
            item.save()
            return redirect("food:submit-done")
    return render(request, "food/submit.html", {"form": form})


def submit_done(request):
    return render(request, "food/submit_done.html")


@never_cache
def report(request, slug):
    item = get_object_or_404(Restaurant.objects.select_related("city"), slug=slug, status=Restaurant.Status.PUBLISHED)
    if request.method == "POST":
        form = ReportForm(request.POST)
        if form.is_valid():
            if not honeypot.tripped(form):
                key = ip_hash(request, "food-report")
                recent = RestaurantReport.objects.filter(ip_hash=key,
                                                         created_at__gte=timezone.now() - timedelta(hours=24))
                if recent.count() < MAX_REPORTS_PER_IP_PER_DAY:
                    obj = form.save(commit=False)
                    obj.restaurant, obj.ip_hash = item, key
                    obj.save()
            return redirect(item.get_report_url() + "?sent=1")
    else:
        form = ReportForm()
    return render(request, "food/report.html", {"item": item, "form": form, "sent": request.GET.get("sent")})
