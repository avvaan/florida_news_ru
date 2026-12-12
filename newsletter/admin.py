from django.contrib import admin

from .models import Subscriber


@admin.register(Subscriber)
class SubscriberAdmin(admin.ModelAdmin):
    """Счётчики рядом с фильтрами справа (show_facets) — сколько подписчиков дал каждый источник, кампания и страница."""

    list_display = ("email", "lang", "created_at", "confirmed_at", "source", "utm_campaign", "form_page",
                    "unsubscribed_at", "sent_count")
    list_filter = (("confirmed_at", admin.EmptyFieldListFilter), ("unsubscribed_at", admin.EmptyFieldListFilter),
                   "source", "utm_campaign", "form_page", "lang")
    show_facets = admin.ShowFacets.ALWAYS
    date_hierarchy = "created_at"
    search_fields = ("email",)
    origin_fields = ("source", "utm_source", "utm_medium", "utm_campaign", "entry_page", "form_page")
    readonly_fields = ("token", "created_at", "confirm_sent_at", "confirmed_at", "last_sent_at", "sent_count", "ip_hash",
                       *origin_fields)
    fields = ("email", "lang", "unsubscribed_at", *readonly_fields)
