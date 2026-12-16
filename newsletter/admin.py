from django.contrib import admin
from django.db.models import Count

from . import resend
from .models import Mailing, Subscriber


@admin.register(Subscriber)
class SubscriberAdmin(admin.ModelAdmin):
    list_display = ("email", "region", "status", "urgent_alerts", "created_at", "confirmed_at", "last_digest_on")
    list_filter = ("status", "region", "urgent_alerts")
    search_fields = ("email",)
    date_hierarchy = "created_at"
    fields = ("email", "region", "urgent_alerts", "status", "note", "created_at", "confirm_sent_at", "confirmed_at",
              "unsubscribed_at", "last_digest_on", "last_alert_at")
    readonly_fields = ("note", "created_at", "confirm_sent_at", "confirmed_at", "unsubscribed_at", "last_digest_on",
                       "last_alert_at")

    def has_add_permission(self, request):
        return False  # адреса попадают в рассылку только через форму с подтверждением


@admin.register(Mailing)
class MailingAdmin(admin.ModelAdmin):
    change_list_template = "admin/newsletter/mailing/change_list.html"
    list_display = ("created_at", "kind", "subject", "recipients", "sent", "failed", "dry_run", "note")
    list_filter = ("kind", "dry_run")
    readonly_fields = [f.name for f in Mailing._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        counts = dict(Subscriber.objects.values_list("status").annotate(n=Count("pk")))
        by_region = (Subscriber.objects.active().values_list("region__name").annotate(n=Count("pk"))
                     .order_by("region__order"))
        extra = {
            "nl_reason": resend.not_ready_reason(),
            "nl_active": counts.get(Subscriber.Status.ACTIVE, 0),
            "nl_pending": counts.get(Subscriber.Status.PENDING, 0),
            "nl_stopped": sum(n for status, n in counts.items()
                              if status not in (Subscriber.Status.ACTIVE, Subscriber.Status.PENDING)),
            "nl_by_region": [(name or "Весь штат", n) for name, n in by_region],
        }
        return super().changelist_view(request, {**(extra_context or {}), **extra})
