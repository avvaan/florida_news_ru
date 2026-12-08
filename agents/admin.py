from django.contrib import admin
from django.db.models import Count, Sum
from django.utils import timezone

from .models import AgentRequest


class NoAnswerFilter(admin.SimpleListFilter):
    """Вопросы, на которые ответа не нашлось, — прямой сигнал, каких материалов не хватает."""

    title = "ответ"
    parameter_name = "answered"

    def lookups(self, request, model_admin):
        return [("no", "ответа не нашлось"), ("yes", "ответ есть")]

    def queryset(self, request, queryset):
        if self.value() == "no":
            return queryset.filter(status=AgentRequest.Status.EMPTY)
        if self.value() == "yes":
            return queryset.filter(status=AgentRequest.Status.OK)
        return queryset


@admin.register(AgentRequest)
class AgentRequestAdmin(admin.ModelAdmin):
    list_display = ("created_at", "channel", "tool", "short_question", "status", "result_count", "language",
                    "cached", "cost_usd", "duration_ms", "client_or_agent")
    list_filter = (NoAnswerFilter, "channel", "status", "tool", "language", "cached", "created_at")
    search_fields = ("question", "answer", "user_agent", "client")
    date_hierarchy = "created_at"
    list_per_page = 100
    readonly_fields = [f.name for f in AgentRequest._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description="вопрос")
    def short_question(self, obj):
        return obj.question[:90] + ("…" if len(obj.question) > 90 else "")

    @admin.display(description="кто спрашивал")
    def client_or_agent(self, obj):
        return (obj.client or obj.user_agent)[:60]

    def changelist_view(self, request, extra_context=None):
        today = AgentRequest.objects.today()
        month_start = timezone.localtime().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        stats = today.aggregate(n=Count("pk"), cost=Sum("cost_usd"))
        month = AgentRequest.objects.filter(created_at__gte=month_start).aggregate(cost=Sum("cost_usd"))
        empty = today.filter(status=AgentRequest.Status.EMPTY).count()
        self.message_user(request, f"Сегодня обращений: {stats['n']}, без ответа: {empty}, расход на ИИ сегодня "
                                   f"${stats['cost'] or 0:.4f}, за месяц ${month['cost'] or 0:.4f}.")
        return super().changelist_view(request, extra_context)
