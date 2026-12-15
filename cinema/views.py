from datetime import timedelta
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.decorators.cache import never_cache

from core import honeypot
from core.i18n import current_language
from livemusic.models import City, Region
from livemusic.views import ip_hash

from . import filters, models, seo
from .forms import CinemaSubmitForm, ReportForm
from .models import SHOWING_DAYS, STALE_DAYS, Cinema, Film, Genre, Report, Status

PER_PAGE = 30
MAX_SUBMISSIONS_PER_IP_PER_DAY = 5
MAX_REPORTS_PER_IP_PER_DAY = 10


def chip_rows(f: filters.Filters, films, cinemas) -> dict:
    """Ряды фильтров-ссылок. Остальные фильтры сохраняются; повторный клик — сбросить. Пустых вариантов нет."""
    base = reverse("cinema:list")

    def link(**changes) -> str:
        query = urlencode({k: v for k, v in {**f.params, **changes}.items() if v})
        return f"{base}?{query}" if query else base

    regions_present = {c.city.region for c in cinemas if c.city_id}
    city_ids = {c.city_id for c in cinemas}
    genres = {g for film in films for g in film.genres or []}
    city_qs = City.objects.filter(is_active=True, pk__in=city_ids)
    if f.region:
        city_qs = city_qs.filter(region=f.region)
    return {
        "regions": [{"label": label, "current": f.region == value,
                     "url": link(region="" if f.region == value else value, city="")}
                    for value, label in Region.choices if value in regions_present or value == f.region],
        "cities": [{"label": c.loc("name"), "current": f.city is not None and c.pk == f.city.pk,
                    "url": link(city="" if f.city and c.pk == f.city.pk else c.slug)} for c in city_qs],
        "genres": [{"label": label, "current": f.genre == value, "url": link(genre="" if f.genre == value else value)}
                   for value, label in Genre.choices if value in genres or value == f.genre],
        "kids": {"current": f.kids, "url": link(kids="" if f.kids else "1")},
        "ru": {"current": f.ru, "url": link(ru="" if f.ru else "1")},
        "all_regions": link(region="", city=""), "all_cities": link(city=""), "all_genres": link(genre=""),
    }


def map_points(cinemas, counts: dict) -> list[dict]:
    """Метки карты (static/js/livemusic-map.js — та же карта, что у «Живой музыки» и «Где поесть»)."""
    points = []
    for c in cinemas:
        if point := c.point:
            n = counts.get(c.pk, 0)
            films = ngettext("%(n)s фильм", "%(n)s фильмов", n) % {"n": n} if n else ""
            points.append({"lat": round(point[0], 5), "lng": round(point[1], 5), "name": c.name, "url": f"#{c.anchor}",
                           "city": c.city.loc("name") if c.city_id else "", "exact": c.point_is_exact,
                           "when": " · ".join(x for x in (c.chain, films) if x), "today": False, "today_time": ""})
    return points


def film_list(request):
    on = models.today()
    f = filters.parse(request.GET)
    every = filters.now_showing(on)
    films = filters.find(f, every)
    page_obj = Paginator(films, PER_PAGE).get_page(request.GET.get("page") or 1)
    cinemas = list(filters.cinemas(f))
    all_cinemas = list(Cinema.objects.published().select_related("city"))
    counts: dict[int, int] = {}
    for film in films:
        for s in film.here:
            counts[s.cinema_id] = counts.get(s.cinema_id, 0) + 1
    for c in cinemas:
        c.n_films = counts.get(c.pk, 0)
    state = seo.page_state(on)
    crumbs = seo.breadcrumbs()
    return render(request, "cinema/list.html", {
        "f": f, "films": page_obj.object_list, "count": len(films), "page_obj": page_obj, "total": len(every),
        "cinemas": cinemas, "today": on, "stale_days": STALE_DAYS, "showing_days": SHOWING_DAYS,
        "chips": chip_rows(f, every, all_cinemas), "points": map_points(cinemas, counts),
        "indexable": seo.is_indexable(state, current_language(), request.GET),
        "uk_alternate": {"has_uk": state["uk"]},
        "crumbs": crumbs[:1], "breadcrumbs_ld": seo.dumps(seo.breadcrumbs_jsonld(crumbs)),
        "itemlist_ld": seo.dumps(seo.itemlist_jsonld(_("Что посмотреть в кинотеатрах Флориды"), page_obj.object_list))
        if films and f.is_empty and page_obj.number == 1 else "",
    })


@never_cache
def submit(request):
    form = CinemaSubmitForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if honeypot.tripped(form):  # ловушка для ботов: им молча «спасибо»
            return redirect("cinema:submit-done")
        key = ip_hash(request, "cinema-submit")
        recent = Cinema.objects.filter(ip_hash=key, created_at__gte=timezone.now() - timedelta(hours=24))
        if recent.count() >= MAX_SUBMISSIONS_PER_IP_PER_DAY:
            form.add_error(None, _("С этого адреса уже отправлено несколько заявок за сутки. Попробуйте завтра."))
        else:
            cinema = form.save(commit=False)
            cinema.ip_hash = key
            cinema.save()
            return redirect("cinema:submit-done")
    return render(request, "cinema/submit.html", {"form": form})


def submit_done(request):
    return render(request, "cinema/submit_done.html")


def _report(request, *, film=None, cinema=None):
    obj = film or cinema
    reasons = ([Report.Reason.FACTS, Report.Reason.NOT_SHOWING, Report.Reason.ERROR] if film else
               [Report.Reason.NOT_SHOWING, Report.Reason.CLOSED, Report.Reason.ERROR])
    if request.method == "POST":
        form = ReportForm(request.POST, reasons=reasons)
        if form.is_valid():
            if not honeypot.tripped(form):
                key = ip_hash(request, "cinema-report")
                recent = Report.objects.filter(ip_hash=key, created_at__gte=timezone.now() - timedelta(hours=24))
                if recent.count() < MAX_REPORTS_PER_IP_PER_DAY:
                    report = form.save(commit=False)
                    report.film, report.cinema, report.ip_hash = film, cinema, key
                    report.save()
            return redirect(obj.get_report_url() + "?sent=1")
    else:
        form = ReportForm(reasons=reasons)
    return render(request, "cinema/report.html", {"obj": obj, "film": film, "cinema": cinema, "form": form,
                                                  "sent": request.GET.get("sent")})


@never_cache
def report_film(request, slug):
    return _report(request, film=get_object_or_404(Film, slug=slug, status=Status.PUBLISHED))


@never_cache
def report_cinema(request, slug):
    return _report(request, cinema=get_object_or_404(Cinema.objects.select_related("city"), slug=slug,
                                                     status=Status.PUBLISHED))
