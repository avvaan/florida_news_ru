from django.contrib import admin

from .models import Mailing, Subscriber


@admin.register(Subscriber)
class SubscriberAdmin(admin.ModelAdmin):
    """Счётчики рядом с фильтрами справа (show_facets) — сколько подписчиков дал каждый источник, кампания и страница."""

    list_display = ("email", "lang", "region", "frequency", "created_at", "confirmed_at", "source", "utm_campaign",
                    "form_page", "unsubscribed_at", "sent_count")
    list_filter = (("confirmed_at", admin.EmptyFieldListFilter), ("unsubscribed_at", admin.EmptyFieldListFilter),
                   "frequency", "region", "source", "utm_campaign", "form_page", "lang")
    show_facets = admin.ShowFacets.ALWAYS
    date_hierarchy = "created_at"
    search_fields = ("email",)
    origin_fields = ("source", "utm_source", "utm_medium", "utm_campaign", "entry_page", "form_page")
    readonly_fields = ("token", "created_at", "confirm_sent_at", "confirmed_at", "last_sent_at", "last_alert_at",
                       "sent_count", "ip_hash", *origin_fields)
    fields = ("email", "lang", "region", "frequency", "urgent_alerts", "switch_notice", "unsubscribed_at",
              *readonly_fields)


@admin.register(Mailing)
class MailingAdmin(admin.ModelAdmin):
    """Журнал: что и когда ушло, почему выпуск пропущен. Сверху — ссылки на предпросмотр писем."""

    change_list_template = "admin/newsletter/mailing/change_list.html"
    list_display = ("created_at", "kind", "subject", "sent", "failed", "note")
    list_filter = ("kind",)
    readonly_fields = [f.name for f in Mailing._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
