from django.contrib import admin, messages
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.html import format_html

from core.i18n import uk_fieldset

from . import models
from .collector import apply_check
from .models import HIDE_DAYS, STALE_DAYS, City, ScheduleCheck, Submission, Venue, VenueReport


class FreshnessFilter(admin.SimpleListFilter):
    title = "проверка расписания"
    parameter_name = "verified"

    def lookups(self, request, model_admin):
        return [("fresh", f"свежая (до {STALE_DAYS} дней)"),
                ("stale", f"могло измениться ({STALE_DAYS + 1}–{HIDE_DAYS} дней)"),
                ("due", f"пора проверить (больше {HIDE_DAYS} дней или ни разу) — скрыто с сайта")]

    def queryset(self, request, queryset):
        if self.value() == "fresh":
            return queryset.verified_since(STALE_DAYS)
        if self.value() == "stale":
            return queryset.verified_since(HIDE_DAYS).exclude(pk__in=queryset.verified_since(STALE_DAYS))
        if self.value() == "due":
            return queryset.due(HIDE_DAYS)
        return queryset


class ScheduleCheckInline(admin.TabularInline):
    model = ScheduleCheck
    extra = 0
    max_num = 0
    can_delete = False
    fields = ("created_at", "method", "result", "status", "found", "evidence", "url")
    readonly_fields = fields
    verbose_name_plural = "проверки бота"


class VenueReportInline(admin.TabularInline):
    model = VenueReport
    extra = 0
    fields = ("created_at", "reason", "comment", "contact", "status")
    readonly_fields = ("created_at", "reason", "comment", "contact")


def publish_problems(queryset):
    """Кого нельзя публиковать: без города; без проверки за HIDE_DAYS дней (на сайте такие всё равно не видны)."""
    return queryset.filter(city__isnull=True), queryset.filter(city__isnull=False).due(HIDE_DAYS)


def _set_status(status, label):
    @admin.action(description=label)
    def action(modeladmin, request, queryset):
        if status == Venue.Status.PUBLISHED:
            no_city, unverified = publish_problems(queryset)
            if no_city.exists():
                modeladmin.message_user(request, "Не опубликованы — нет города: " +
                                        ", ".join(no_city.values_list("name", flat=True)), messages.WARNING)
            if unverified.exists():
                modeladmin.message_user(request, f"Не опубликованы — расписание не проверено за {HIDE_DAYS} дней "
                                        "(сначала «Отметить «проверено сегодня»»): " +
                                        ", ".join(unverified.values_list("name", flat=True)), messages.WARNING)
            queryset = queryset.exclude(pk__in=no_city).exclude(pk__in=unverified)
        n = queryset.update(status=status, updated_at=timezone.now())
        modeladmin.message_user(request, f"{label}: {n}", messages.SUCCESS)
    action.__name__ = f"set_{status}"
    return action


@admin.action(description="Отметить «проверено сегодня»")
def mark_verified(modeladmin, request, queryset):
    n = queryset.update(last_verified_at=models.today(), verified_by=Venue.VerifiedBy.EDITOR, updated_at=timezone.now())
    modeladmin.message_user(request, f"Проверено сегодня: {n}", messages.SUCCESS)


VENUE_FIELDSETS = (
    (None, {"fields": ("status", "name", "slug", "kind", "genre", "ru_uk_music", "description")}),
    ("Когда играет музыка", {
        "fields": (("on_mon", "on_tue", "on_wed", "on_thu", "on_fri", "on_sat", "on_sun"), "starts_at",
                   "schedule_text", "cover_text"),
        "description": "Только проверенные данные. Неизвестно — оставьте пустым: на сайте будет «не указано». "
                       "Дни недели нужны для фильтра и блока «Сегодня вечером».",
    }),
    ("Где", {"fields": ("city", "address", ("lat", "lng"))}),
    ("Ссылки и телефон", {"fields": ("website", "instagram", "facebook", "phone")}),
    ("Проверка", {"fields": ("source_url", ("last_verified_at", "verified_by"), "editor_note"),
                  "description": f"Проверено больше {STALE_DAYS} дней назад — на карточке пометка «расписание могло "
                                 f"измениться»; больше {HIDE_DAYS} — заведение скрыто с сайта."}),
    ("Заявка с сайта", {"classes": ("collapse",),
                        "fields": ("origin", "submitter_role", "submitter_name", "submitter_email", "created_at",
                                   "updated_at")}),
    uk_fieldset(Venue),
)


@admin.register(Venue)
class VenueAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "genre", "city", "status", "last_verified_at", "freshness", "ru_uk_music",
                    "origin", "n_reports", "view_link")
    list_filter = ("status", FreshnessFilter, "city__region", "city", "kind", "genre", "ru_uk_music", "origin")
    search_fields = ("name", "address", "website", "instagram", "facebook", "schedule_text", "editor_note")
    actions = [mark_verified, _set_status(Venue.Status.PUBLISHED, "Опубликовать"),
               _set_status(Venue.Status.DRAFT, "В черновики"), _set_status(Venue.Status.ARCHIVED, "В архив")]
    readonly_fields = ("origin", "created_at", "updated_at", "submitter_role", "submitter_name", "submitter_email")
    inlines = [VenueReportInline, ScheduleCheckInline]
    fieldsets = VENUE_FIELDSETS

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("city").annotate(
            _reports=Count("reports", filter=Q(reports__status=VenueReport.Status.NEW)))

    @admin.display(description="свежесть")
    def freshness(self, obj):
        days = obj.verified_days_ago
        if days is None:
            return "не проверялось"
        if days <= STALE_DAYS:
            return f"{days} дн."
        if days <= HIDE_DAYS:
            return f"{days} дн. — могло измениться"
        return f"{days} дн. — скрыто, пора проверить"

    @admin.display(description="сообщений", ordering="_reports")
    def n_reports(self, obj):
        return obj._reports or ""

    @admin.display(description="")
    def view_link(self, obj):
        if not obj.pk or not obj.is_visible:
            return ""
        return format_html('<a href="{}" target="_blank">на сайте</a>', obj.get_absolute_url())


@admin.register(Submission)
class SubmissionAdmin(VenueAdmin):
    """Очередь новых мест: черновики из формы «Добавить заведение» и находки бота."""

    list_display = ("name", "kind", "city", "origin", "submitter_role", "submitter_name", "created_at", "status")
    list_filter = ("status", "origin", "submitter_role", "city")

    def get_queryset(self, request):
        qs = super().get_queryset(request).filter(origin__in=[Venue.Origin.FORM, Venue.Origin.BOT])
        # По умолчанию — только неразобранные (черновики); фильтр «статус» показывает и остальные.
        return qs if "status__exact" in request.GET else qs.filter(status=Venue.Status.DRAFT)


@admin.register(City)
class CityAdmin(admin.ModelAdmin):
    list_display = ("name", "name_en", "slug", "region", "n_venues", "order", "is_active")
    list_editable = ("order", "is_active")
    list_filter = ("region", "is_active")
    prepopulated_fields = {"slug": ("name_en",)}
    fieldsets = ((None, {"fields": ("name", "name_en", "name_locative", "slug", "region", ("lat", "lng"), "order",
                                    "is_active")}),
                 uk_fieldset(City))

    @admin.display(description="опубликовано заведений")
    def n_venues(self, obj):
        return obj.venues.filter(status=Venue.Status.PUBLISHED).count()


@admin.action(description="Применить найденное к карточке и отметить «проверено сегодня»")
def apply_found(modeladmin, request, queryset):
    n = 0
    for check in queryset.select_related("venue").filter(result__in=[ScheduleCheck.Result.CHANGED,
                                                                      ScheduleCheck.Result.NEW]):
        apply_check(check)
        n += 1
    modeladmin.message_user(request, f"Применено: {n}. Опубликовать заведение — в списке заведений.", messages.SUCCESS)


@admin.action(description="Отклонить (карточку не менять)")
def dismiss_found(modeladmin, request, queryset):
    n = queryset.update(status=ScheduleCheck.Status.DISMISSED)
    modeladmin.message_user(request, f"Отклонено: {n}", messages.SUCCESS)


@admin.register(ScheduleCheck)
class ScheduleCheckAdmin(admin.ModelAdmin):
    """Что бот прочитал на сайтах заведений и нашёл поиском. «Ждёт редакцию» — расхождения и новые места."""

    list_display = ("venue", "created_at", "method", "result", "status", "found_short", "page_link")
    list_filter = ("status", "result", "method")
    search_fields = ("venue__name", "note", "evidence")
    actions = [apply_found, dismiss_found]
    readonly_fields = ("venue", "created_at", "method", "url", "result", "found", "evidence", "page_hash", "note")
    fields = ("venue", "created_at", "method", "url", "result", "status", "found", "evidence", "note", "page_hash")

    def has_add_permission(self, request):
        return False

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("venue")

    @admin.display(description="что нашёл")
    def found_short(self, obj):
        data = obj.found or {}
        days = ", ".join(data.get("days") or []) or "—"
        return f"{days} {data.get('starts_at') or ''} · {(data.get('schedule_text') or '')[:80]}"

    @admin.display(description="")
    def page_link(self, obj):
        return format_html('<a href="{}" target="_blank" rel="noopener">страница</a>', obj.url) if obj.url else ""


@admin.action(description="Отметить «разобрано»")
def mark_done(modeladmin, request, queryset):
    queryset.update(status=VenueReport.Status.DONE)


@admin.register(VenueReport)
class VenueReportAdmin(admin.ModelAdmin):
    list_display = ("venue", "reason", "comment", "contact", "status", "created_at")
    list_filter = ("status", "reason")
    search_fields = ("venue__name", "comment")
    actions = [mark_done]
    raw_id_fields = ("venue",)

