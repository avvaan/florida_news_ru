import hashlib
import hmac
from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache

from core import honeypot
from core.i18n import current_language

from . import filters, models, seo
from .forms import ReportForm, VenueSubmitForm
from .models import DAYS, STALE_DAYS, City, Genre, Region, Venue, VenueReport, day_code

MAX_SUBMISSIONS_PER_IP_PER_DAY = 5
MAX_REPORTS_PER_IP_PER_DAY = 10


def ip_hash(request, purpose: str) -> str:
    """Обезличенный IP для лимитов (как в «Детям»): сам адрес не храним."""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    ip = forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR", "")
    return hmac.new(settings.SECRET_KEY.encode(), f"{purpose}:{ip}".encode(), hashlib.sha256).hexdigest()[:32]


def chip_rows(f: filters.Filters, venues) -> dict:
    """Ряды фильтров-ссылок. В каждой ссылке остальные фильтры сохраняются; повторный клик — сбросить.

    Города и жанры — только те, что есть среди заведений на сайте (пустых вариантов не показываем).
    """
    base = reverse("livemusic:list")

    def link(**changes) -> str:
        query = urlencode({k: v for k, v in {**f.params, **changes}.items() if v})
        return f"{base}?{query}" if query else base

    city_ids = {v.city_id for v in venues}
    regions_present = {v.city.region for v in venues if v.city_id}
    genres = {v.genre for v in venues if v.genre}
    regions = [{"label": label, "current": f.region == value,
                "url": link(region="" if f.region == value else value, city="")}
               for value, label in Region.choices if value in regions_present or value == f.region]
    city_qs = City.objects.filter(is_active=True, pk__in=city_ids)
    if f.region:  # выбрана часть штата — только её города
        city_qs = city_qs.filter(region=f.region)
    cities = [{"label": c.loc("name"), "current": f.city is not None and c.pk == f.city.pk,
               "url": link(city="" if f.city and c.pk == f.city.pk else c.slug)}
              for c in city_qs]
    days = [{"label": short, "title": label, "current": f.day == code,
             "url": link(day="" if f.day == code else code)} for code, _field, short, label in DAYS]
    genre_rows = [{"label": label, "current": f.genre == value, "url": link(genre="" if f.genre == value else value)}
                  for value, label in Genre.choices if value in genres or value == f.genre]
    return {
        "regions": regions, "cities": cities, "days": days, "genres": genre_rows,
        "ru": {"current": f.ru, "url": link(ru="" if f.ru else "1")},
        "all_regions": link(region="", city=""), "all_cities": link(city=""), "all_days": link(day=""),
        "all_genres": link(genre=""),
    }


def map_points(venues, tonight) -> list[dict]:
    """Метки карты: места из текущего списка с координатами (свои или центр города, с пометкой «примерно»)."""
    today_times = {v.pk: v.time_today for v in tonight}  # сегодня играют — время именно сегодня (из текста)
    points = []
    for v in venues:
        if not (point := v.point):
            continue
        when = v.days_text
        if v.starts_at:
            when = f"{when}, {_('с %(time)s') % {'time': v.starts_at.strftime('%H:%M')}}" if when else \
                _("с %(time)s") % {"time": v.starts_at.strftime("%H:%M")}
        points.append({"lat": round(point[0], 5), "lng": round(point[1], 5), "name": v.name, "url": f"#{v.anchor}",
                       "city": v.city.loc("name") if v.city_id else "", "exact": v.point_is_exact,
                       "when": when[:1].upper() + when[1:] if when else "", "today": v.pk in today_times,
                       "today_time": today_times[v.pk].strftime("%H:%M") if today_times.get(v.pk) else ""})
    return points


def venue_list(request):
    on = models.today()
    f = filters.parse(request.GET)
    visible = list(Venue.objects.visible(on).select_related("city"))
    venues = list(filters.find(f, on))
    tonight = [] if f.day else filters.tonight(f, on)
    state = seo.page_state(on)
    crumbs = seo.breadcrumbs()
    context = {
        "f": f, "venues": venues, "tonight": tonight, "total": len(visible), "today": on,
        "today_label": next(label for code, _f, _s, label in DAYS if code == day_code(on)),
        "chips": chip_rows(f, visible), "stale_days": STALE_DAYS, "points": map_points(venues, tonight),
        "indexable": seo.is_indexable(state, current_language(), request.GET),
        "uk_alternate": {"has_uk": state["uk"]},
        "crumbs": crumbs[:1], "breadcrumbs_ld": seo.dumps(seo.breadcrumbs_jsonld(crumbs)),
        "itemlist_ld": seo.dumps(seo.itemlist_jsonld(_("Живая музыка в ресторанах и барах Флориды"),
                                                     venues)) if venues and f.is_empty else "",
    }
    return render(request, "livemusic/list.html", context)


@never_cache
def submit(request):
    form = VenueSubmitForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if honeypot.tripped(form):  # ловушка для ботов: им молча «спасибо»
            return redirect("livemusic:submit-done")
        key = ip_hash(request, "livemusic-submit")
        recent = Venue.objects.filter(ip_hash=key, created_at__gte=timezone.now() - timedelta(hours=24))
        if recent.count() >= MAX_SUBMISSIONS_PER_IP_PER_DAY:
            form.add_error(None, _("С этого адреса уже отправлено несколько заявок за сутки. Попробуйте завтра."))
        else:
            venue = form.save(commit=False)
            venue.ip_hash = key
            venue.save()
            return redirect("livemusic:submit-done")
    return render(request, "livemusic/submit.html", {"form": form})


def submit_done(request):
    return render(request, "livemusic/submit_done.html")


@never_cache
def report(request, slug):
    venue = get_object_or_404(Venue.objects.select_related("city"), slug=slug, status=Venue.Status.PUBLISHED)
    if request.method == "POST":
        form = ReportForm(request.POST)
        if form.is_valid():
            if not honeypot.tripped(form):
                key = ip_hash(request, "livemusic-report")
                recent = VenueReport.objects.filter(ip_hash=key,
                                                    created_at__gte=timezone.now() - timedelta(hours=24))
                if recent.count() < MAX_REPORTS_PER_IP_PER_DAY:
                    obj = form.save(commit=False)
                    obj.venue, obj.ip_hash = venue, key
                    obj.save()
            return redirect(venue.get_report_url() + "?sent=1")
    else:
        form = ReportForm()
    return render(request, "livemusic/report.html", {"venue": venue, "form": form, "sent": request.GET.get("sent")})
