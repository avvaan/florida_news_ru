from django.contrib import admin, messages
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.html import format_html

from core.i18n import uk_fieldset

from . import models
from .models import HIDE_DAYS, STALE_DAYS, Restaurant, RestaurantReport, Submission


class FreshnessFilter(admin.SimpleListFilter):
    title = "проверка"
    parameter_name = "verified"

    def lookups(self, request, model_admin):
        return [("fresh", f"свежая (до {STALE_DAYS} дней)"),
                ("stale", f"могла устареть ({STALE_DAYS + 1}–{HIDE_DAYS} дней)"),
                ("due", f"пора проверить (больше {HIDE_DAYS} дней или ни разу) — скрыто с сайта")]

    def queryset(self, request, queryset):
        if self.value() == "fresh":
            return queryset.verified_since(STALE_DAYS)
        if self.value() == "stale":
            return queryset.verified_since(HIDE_DAYS).exclude(pk__in=queryset.verified_since(STALE_DAYS))
        if self.value() == "due":
            return queryset.due(HIDE_DAYS)
        return queryset


class ReportInline(admin.TabularInline):
    model = RestaurantReport
    extra = 0
    fields = ("created_at", "reason", "comment", "contact", "status")
    readonly_fields = ("created_at", "reason", "comment", "contact")


def publish_problems(queryset):
    """Кого нельзя публиковать: без города, без описания, без проверки за HIDE_DAYS дней."""
    return (queryset.filter(city__isnull=True), queryset.filter(description=""),
            queryset.exclude(city__isnull=True).exclude(description="").due(HIDE_DAYS))


def _set_status(status, label):
    @admin.action(description=label)
    def action(modeladmin, request, queryset):
        if status == Restaurant.Status.PUBLISHED:
            for problem, text in zip(publish_problems(queryset), ("нет города", "нет описания",
                                                                  f"не проверено за {HIDE_DAYS} дней — сначала "
                                                                  "«Отметить «проверено сегодня»»")):
                if problem.exists():
                    modeladmin.message_user(request, f"Не опубликованы — {text}: " +
                                            ", ".join(problem.values_list("name", flat=True)), messages.WARNING)
                    queryset = queryset.exclude(pk__in=problem)
        n = queryset.update(status=status, updated_at=timezone.now())
        modeladmin.message_user(request, f"{label}: {n}", messages.SUCCESS)
    action.__name__ = f"set_{status}"
    return action


@admin.action(description="Отметить «проверено сегодня»")
def mark_verified(modeladmin, request, queryset):
    n = queryset.update(last_verified_at=models.today(), verified_by=Restaurant.VerifiedBy.EDITOR, updated_at=timezone.now())
    modeladmin.message_user(request, f"Проверено сегодня: {n}", messages.SUCCESS)


@admin.register(Restaurant)
class RestaurantAdmin(admin.ModelAdmin):
    list_display = ("name", "cuisine", "city", "price", "status", "last_verified_at", "speaks_ru_uk", "origin",
                    "n_reports", "view_link")
    list_filter = ("status", FreshnessFilter, "city__region", "city", "cuisine", "price", "speaks_ru_uk",
                   "for_snack", "for_breakfast", "for_business", "for_date", "for_kids", "for_group", "for_party",
                   "origin")
    search_fields = ("name", "address", "website", "instagram", "description", "editor_note")
    actions = [mark_verified, _set_status(Restaurant.Status.PUBLISHED, "Опубликовать"),
               _set_status(Restaurant.Status.DRAFT, "В черновики"), _set_status(Restaurant.Status.ARCHIVED, "В архив")]
    readonly_fields = ("origin", "created_at", "updated_at", "submitter_role", "submitter_name", "submitter_email")
    inlines = [ReportInline]
    fieldsets = (
        (None, {"fields": ("status", "name", "slug", "cuisine", "price", "speaks_ru_uk", "description")}),
        ("Для какого повода", {"fields": (("for_snack", "for_breakfast", "for_business", "for_date"),
                                          ("for_kids", "for_group", "for_party"))}),
        ("Где и когда", {"fields": ("city", "address", ("lat", "lng"), "hours_text")}),
        ("Ссылки и телефон", {"fields": ("website", "instagram", "facebook", "phone")}),
        ("Проверка", {"fields": ("source_url", ("last_verified_at", "verified_by"), "editor_note"),
                      "description": f"Проверено больше {STALE_DAYS} дней назад — на карточке пометка «информация могла "
                                     f"устареть»; больше {HIDE_DAYS} — ресторан скрыт с сайта."}),
        ("Заявка с сайта", {"classes": ("collapse",),
                            "fields": ("origin", "submitter_role", "submitter_name", "submitter_email", "created_at",
                                       "updated_at")}),
        uk_fieldset(Restaurant),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("city").annotate(
            _reports=Count("reports", filter=Q(reports__status=RestaurantReport.Status.NEW)))

    @admin.display(description="сообщений", ordering="_reports")
    def n_reports(self, obj):
        return obj._reports or ""

    @admin.display(description="")
    def view_link(self, obj):
        if not obj.pk or not obj.is_visible:
            return ""
        return format_html('<a href="{}" target="_blank">на сайте</a>', obj.get_absolute_url())


@admin.register(Submission)
class SubmissionAdmin(RestaurantAdmin):
    list_display = ("name", "cuisine", "city", "submitter_role", "submitter_name", "created_at", "status")
    list_filter = ("status", "submitter_role", "city")

    def get_queryset(self, request):
        qs = super().get_queryset(request).filter(origin=Restaurant.Origin.FORM)  # находки бота публикуются сразу
        return qs if "status__exact" in request.GET else qs.filter(status=Restaurant.Status.DRAFT)


@admin.action(description="Отметить «разобрано»")
def mark_done(modeladmin, request, queryset):
    queryset.update(status=RestaurantReport.Status.DONE)


@admin.register(RestaurantReport)
class ReportAdmin(admin.ModelAdmin):
    list_display = ("restaurant", "reason", "comment", "contact", "status", "created_at")
    list_filter = ("status", "reason")
    search_fields = ("restaurant__name", "comment")
    actions = [mark_done]
    raw_id_fields = ("restaurant",)
