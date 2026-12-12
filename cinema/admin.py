from datetime import timedelta

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.urls import path, reverse
from django.db.models import Count, Max, Q
from django.utils import timezone
from django.utils.html import format_html

from core.i18n import uk_fieldset

from . import models, runs
from .models import SHOWING_DAYS, Cinema, CinemaSubmission, Film, RepertoireCheck, Report, Showing, Status


def _set_status(model, status, label):
    @admin.action(description=label)
    def action(modeladmin, request, queryset):
        if model is Cinema and status == Status.PUBLISHED:
            no_city = queryset.filter(city__isnull=True)
            if no_city.exists():
                modeladmin.message_user(request, "Не опубликованы — нет города: " +
                                        ", ".join(no_city.values_list("name", flat=True)), messages.WARNING)
            queryset = queryset.exclude(pk__in=no_city)
        n = queryset.update(status=status, updated_at=timezone.now())
        modeladmin.message_user(request, f"{label}: {n}", messages.SUCCESS)
    action.__name__ = f"set_{model.__name__.lower()}_{status}"
    return action


@admin.action(description="Сверить репертуар сейчас")
def check_now(modeladmin, request, queryset):
    ids = list(queryset.exclude(status=Status.ARCHIVED).values_list("pk", flat=True)[:40])
    if not ids:
        modeladmin.message_user(request, "Архивные кинотеатры бот не сверяет.", messages.WARNING)
        return None
    modeladmin.start_run(request, cinemas=ids)
    return None


class ShowingInline(admin.TabularInline):
    model = Showing
    extra = 0
    fields = ("film", "first_seen", "last_seen", "times_text", "formats", "language_note", "method", "source_url")
    raw_id_fields = ("film",)
    ordering = ("-last_seen", "film__title")


class FilmShowingInline(ShowingInline):
    fields = ("cinema", "first_seen", "last_seen", "times_text", "formats", "language_note", "method", "source_url")
    raw_id_fields = ("cinema",)


class CheckInline(admin.TabularInline):
    model = RepertoireCheck
    extra = 0
    max_num = 0
    can_delete = False
    fields = ("created_at", "method", "result", "note", "url")
    readonly_fields = fields
    verbose_name_plural = "проверки бота"


class ReportInline(admin.TabularInline):
    model = Report
    extra = 0
    fields = ("created_at", "reason", "comment", "contact", "status")
    readonly_fields = ("created_at", "reason", "comment", "contact")


@admin.register(Cinema)
class CinemaAdmin(admin.ModelAdmin):
    list_display = ("name", "chain", "city", "status", "last_checked_at", "checked_on_site", "n_films", "origin",
                    "n_reports", "view_link")
    list_filter = ("status", "checked_on_site", "city__region", "city", "chain", "shows_ru_uk", "origin")
    search_fields = ("name", "chain", "address", "website", "editor_note")
    actions = [_set_status(Cinema, Status.PUBLISHED, "Опубликовать"), _set_status(Cinema, Status.DRAFT, "В черновики"),
               _set_status(Cinema, Status.ARCHIVED, "В архив"), check_now]
    change_list_template = "admin/cinema/cinema_change_list.html"
    readonly_fields = ("origin", "created_at", "updated_at", "submitter_role", "submitter_name", "submitter_email",
                       "last_checked_at", "checked_on_site")
    inlines = [ReportInline, ShowingInline, CheckInline]
    fieldsets = (
        (None, {"fields": ("status", "name", "slug", "chain", "description", "shows_ru_uk")}),
        ("Где", {"fields": ("city", "address", ("lat", "lng"))}),
        ("Ссылки", {"fields": ("website", "showtimes_url", "phone"),
                    "description": "Бот раз в три дня читает «страницу сеансов» (иначе сайт). Не прочитал — ищет "
                                   "репертуар поиском и помечает «по данным поиска»."}),
        ("Проверка", {"fields": (("last_checked_at", "checked_on_site"), "editor_note")}),
        ("Заявка с сайта", {"classes": ("collapse",),
                            "fields": ("origin", "submitter_role", "submitter_name", "submitter_email", "created_at",
                                       "updated_at")}),
        uk_fieldset(Cinema),
    )

    def get_queryset(self, request):
        border = models.today() - timedelta(days=SHOWING_DAYS)
        return super().get_queryset(request).select_related("city").annotate(
            _reports=Count("reports", filter=Q(reports__status=Report.Status.NEW), distinct=True),
            _films=Count("showings", filter=Q(showings__last_seen__gte=border), distinct=True))

    def get_urls(self):
        name = f"{self.opts.app_label}_{self.opts.model_name}_collect_now"
        return [path("collect-now/", self.admin_site.admin_view(self.collect_now_view), name=name),
                *super().get_urls()]

    def changelist_view(self, request, extra_context=None):
        extra_context = {
            **(extra_context or {}), **runs.status(),
            "can_run": self.has_change_permission(request),
            "run_url": reverse(f"admin:{self.opts.app_label}_{self.opts.model_name}_collect_now"),
        }
        return super().changelist_view(request, extra_context=extra_context)

    def start_run(self, request, *, cinemas=None, search=True):
        if not self.has_change_permission(request):
            raise PermissionDenied
        try:
            runs.start(cinemas=cinemas, search=search, by=f"admin:{request.user.get_username()}")
        except runs.AlreadyRunning as busy:
            self.message_user(request, f"Бот уже работает (запуск {(busy.info or {}).get('started_at', '')}) — "
                                       "дождитесь конца.", messages.WARNING)
            return
        except OSError as exc:
            self.message_user(request, f"Не удалось запустить бота: {exc}", messages.ERROR)
            return
        what = f"Сверка {len(cinemas)} кинотеатр(ов) запущена" if cinemas else "Бот запущен"
        self.message_user(request, f"{what}. Это займёт несколько минут — обновите страницу: итог появится "
                                   "в рамке над списком, проверки — в «Проверках репертуара».", messages.SUCCESS)

    def collect_now_view(self, request):
        """Кнопка «Сверить все сейчас»: тот же проход, что cron делает утром."""
        if request.method == "POST":
            self.start_run(request, search=request.POST.get("mode") != "check")
        return HttpResponseRedirect(reverse(f"admin:{self.opts.app_label}_{self.opts.model_name}_changelist"))

    @admin.display(description="фильмов сейчас", ordering="_films")
    def n_films(self, obj):
        return obj._films or ""

    @admin.display(description="сообщений", ordering="_reports")
    def n_reports(self, obj):
        return obj._reports or ""

    @admin.display(description="")
    def view_link(self, obj):
        if obj.status != Status.PUBLISHED:
            return ""
        return format_html('<a href="{}" target="_blank">на сайте</a>', obj.get_absolute_url())


@admin.register(CinemaSubmission)
class CinemaSubmissionAdmin(CinemaAdmin):
    """Очередь новых кинотеатров: заявки из формы и находки бота."""

    list_display = ("name", "chain", "city", "origin", "submitter_role", "submitter_name", "created_at", "status")
    list_filter = ("status", "origin", "city")

    def get_queryset(self, request):
        qs = super().get_queryset(request).filter(origin__in=[models.Origin.FORM, models.Origin.BOT])
        return qs if "status__exact" in request.GET else qs.filter(status=Status.DRAFT)


@admin.action(description="Отметить «проверено редакцией»")
def mark_reviewed(modeladmin, request, queryset):
    n = queryset.update(reviewed=True, updated_at=timezone.now())
    modeladmin.message_user(request, f"Проверено: {n}", messages.SUCCESS)


@admin.action(description="Собрать описание и факты заново (бот, при следующем проходе)")
def re_enrich(modeladmin, request, queryset):
    n = queryset.update(enriched_at=None, enrich_attempts=0, reviewed=False, media_checked_at=None,
                        updated_at=timezone.now())
    modeladmin.message_user(request, f"В очереди бота: {n}", messages.SUCCESS)


@admin.register(Film)
class FilmAdmin(admin.ModelAdmin):
    list_display = ("title", "original_title", "year", "rating", "status", "reviewed", "n_facts", "n_cinemas",
                    "last_seen", "origin")
    list_filter = ("status", "reviewed", "origin", "rating", "language")
    search_fields = ("title", "original_title", "director", "cast")
    actions = [mark_reviewed, _set_status(Film, Status.PUBLISHED, "Опубликовать"),
               _set_status(Film, Status.DRAFT, "В черновики"), _set_status(Film, Status.ARCHIVED, "Скрыть (в архив)"),
               re_enrich]
    readonly_fields = ("origin", "created_at", "updated_at", "enriched_at", "enrich_attempts")
    inlines = [ReportInline, FilmShowingInline]
    fieldsets = (
        (None, {"fields": ("status", "reviewed", "title", "original_title", "slug", "year", "runtime_min", "rating",
                           "genres", "language")}),
        ("Описание и факты", {
            "fields": ("description", "facts", "director", "cast", "countries", "trailer_url", "poster_url"),
            "description": "Собирает бот по открытым источникам; у каждого факта должна быть ссылка-источник. "
                           "Отметка «проверено редакцией» запрещает боту переписывать карточку."}),
        ("Служебное", {"classes": ("collapse",),
                       "fields": ("origin", "enriched_at", "enrich_attempts", "editor_note", "created_at",
                                  "updated_at")}),
        uk_fieldset(Film),
    )

    def get_queryset(self, request):
        border = models.today() - timedelta(days=SHOWING_DAYS)
        return super().get_queryset(request).annotate(
            _cinemas=Count("showings", filter=Q(showings__last_seen__gte=border), distinct=True),
            _last=Max("showings__last_seen"))

    @admin.display(description="фактов")
    def n_facts(self, obj):
        return len(obj.facts or [])

    @admin.display(description="кинотеатров сейчас", ordering="_cinemas")
    def n_cinemas(self, obj):
        return obj._cinemas or ""

    @admin.display(description="последний раз в прокате", ordering="_last")
    def last_seen(self, obj):
        return obj._last or "—"


@admin.register(Showing)
class ShowingAdmin(admin.ModelAdmin):
    list_display = ("film", "cinema", "first_seen", "last_seen", "times_text", "method")
    list_filter = ("method", "cinema__city")
    search_fields = ("film__title", "film__original_title", "cinema__name")
    raw_id_fields = ("film", "cinema")


@admin.register(RepertoireCheck)
class RepertoireCheckAdmin(admin.ModelAdmin):
    list_display = ("cinema", "created_at", "method", "result", "n_found", "note", "page_link")
    list_filter = ("result", "method")
    search_fields = ("cinema__name", "note")
    readonly_fields = ("cinema", "created_at", "method", "url", "result", "found", "page_hash", "note")

    def has_add_permission(self, request):
        return False

    @admin.display(description="фильмов")
    def n_found(self, obj):
        return len(obj.found or [])

    @admin.display(description="")
    def page_link(self, obj):
        return format_html('<a href="{}" target="_blank" rel="noopener">страница</a>', obj.url) if obj.url else ""


@admin.action(description="Отметить «разобрано»")
def mark_done(modeladmin, request, queryset):
    queryset.update(status=Report.Status.DONE)


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    list_display = ("__str__", "reason", "comment", "contact", "status", "created_at")
    list_filter = ("status", "reason")
    search_fields = ("film__title", "cinema__name", "comment")
    actions = [mark_done]
    raw_id_fields = ("film", "cinema")
