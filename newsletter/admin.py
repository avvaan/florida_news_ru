from django.contrib import admin

from .models import Subscriber


@admin.register(Subscriber)
class SubscriberAdmin(admin.ModelAdmin):
    list_display = ("email", "lang", "created_at", "confirmed_at", "unsubscribed_at", "last_sent_at", "sent_count")
    list_filter = ("lang", ("confirmed_at", admin.EmptyFieldListFilter), ("unsubscribed_at", admin.EmptyFieldListFilter))
    search_fields = ("email",)
    readonly_fields = ("token", "created_at", "confirm_sent_at", "confirmed_at", "last_sent_at", "sent_count", "ip_hash")
    fields = ("email", "lang", "unsubscribed_at", *readonly_fields)
