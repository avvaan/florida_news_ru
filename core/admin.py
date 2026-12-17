from django.contrib import admin
from django.shortcuts import redirect

from .models import Author, Page, SiteSettings

admin.site.site_header = "TutFlorida — редакция"
admin.site.site_title = "TutFlorida"
admin.site.index_title = "Управление сайтом"


@admin.register(Author)
class AuthorAdmin(admin.ModelAdmin):
    list_display = ("name", "role", "is_active", "order")
    list_editable = ("is_active", "order")
    prepopulated_fields = {"slug": ("name",)}
    fields = ("name", "slug", "role", "bio", "role_uk", "bio_uk", "photo", "email", "links", "is_active", "order")


@admin.register(SiteSettings)
class SiteSettingsAdmin(admin.ModelAdmin):
    fieldsets = (
        ("Отбор и публикация", {"fields": (
            "min_score_to_write", "publish_without_review", "auto_publish_enabled", "auto_publish_min_score", "min_verifier_confidence",
        )}),
        ("Качество, лимиты и разнообразие ленты", {"fields": (
            "max_articles_per_day", "max_business_per_day", "max_per_topic_per_day", "urgent_per_topic_12h",
            "max_buzz_per_day", "min_buzz_score",
            "min_article_words", "default_author",
            "ai_budget_per_day_usd",
        )}),
        ("Сбор и склейка", {"fields": ("max_items_per_source", "cluster_window_hours", "cluster_similarity")}),
        ("Telegram", {"fields": ("telegram_enabled", "telegram_channel_url")}),
        ("Сайт", {"fields": ("contact_email", "newsletter_postal_address", "adsense_enabled", "adsense_client")}),
        ("Главная: материал справа от главной темы", {"fields": ("featured_article", "featured_until")}),
        ("Сигналы из соцсетей (только подсказки, не источник публикаций)", {"fields": (
            "signals_perplexity_enabled", "signals_grok_enabled", "signals_telegram_enabled",
            "signals_max_per_source",
        )}),
        ("Вопросы ИИ-агентов (/ask)", {"fields": ("ask_enabled", "ask_budget_per_day_usd", "ask_per_ip_per_day"),
                                       "description": "Обращения и расходы — «ИИ-агенты → Обращения ИИ-агентов»."}),
        ("Агент DMCA (страница /dmca/)", {"fields": (
            "dmca_agent_name", "dmca_agent_address", "dmca_agent_phone", "dmca_agent_email",
        )}),
    )

    raw_id_fields = ("featured_article",)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        obj = SiteSettings.load()
        return redirect("admin:core_sitesettings_change", obj.pk)


@admin.register(Page)
class PageAdmin(admin.ModelAdmin):
    list_display = ("title", "slug", "in_footer", "order", "updated_at")
    list_editable = ("in_footer", "order")


# Главная админки — сводка: что требует внимания, конвейер, расходы, публикации, посещаемость.
from .dashboard import install as install_dashboard  # noqa: E402

install_dashboard(admin.site)
