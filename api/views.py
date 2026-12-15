"""API удалённого управления сайтом. Документация: /api/docs/ (Swagger)."""

from datetime import timedelta

from django.conf import settings
from django.db.models import Count, Q, Sum
from django.templatetags.static import static
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from ads.models import AdBanner
from classifieds.models import Ad
from comments.models import Comment
from directory.models import Listing, Submission
from events.models import Event
from gallery.models import MediaItem
from guides.models import Guide
from core import translation
from core.models import Page, SiteSettings
from news.covers import cover_pools, describe
from news.models import Article, Region, Topic
from pipeline import ai, facebook
from pipeline.budget import current_budget
from pipeline.models import AICall, PipelineRun
from pipeline.runner import AlreadyRunning, start_covers, start_pipeline
from pipeline.services import choose_cover, publish_article, reject_article
from pipeline.telegram import post_article
from sources.fetch import check_source, fetch_all
from sources.models import Source, WeatherAlert

from . import serializers as s


@extend_schema(parameters=[
    OpenApiParameter("status", str, description="review / published / rejected / draft"),
    OpenApiParameter("region", str, description="slug региона"),
    OpenApiParameter("topic", str, description="slug темы"),
    OpenApiParameter("urgent", bool),
    OpenApiParameter("q", str, description="поиск по заголовку и тексту"),
])
class ArticleViewSet(viewsets.ModelViewSet):
    """Заметки: список с фильтрами, создание, правка, удаление, публикация."""

    serializer_class = s.ArticleSerializer

    def get_queryset(self):
        qs = (Article.objects.select_related("region", "topic", "guide", "photo", "video")
              .prefetch_related("tags", "sources", "gallery").order_by("-created_at"))
        params = self.request.query_params
        if value := params.get("status"):
            qs = qs.filter(status=value)
        if value := params.get("region"):
            qs = qs.filter(region__slug=value)
        if value := params.get("topic"):
            qs = qs.filter(topic__slug=value)
        if params.get("urgent") in ("1", "true"):
            qs = qs.filter(is_urgent=True)
        if value := params.get("q"):
            qs = qs.filter(Q(title__icontains=value) | Q(body__icontains=value) | Q(teaser__icontains=value))
        return qs

    @extend_schema(request=None, responses=s.ArticleSerializer)
    @action(detail=True, methods=["post"])
    def publish(self, request, pk=None):
        """Опубликовать на сайте (и отправить в Telegram, если он включён)."""
        article = publish_article(self.get_object())
        translation.spawn_translation()  # украинская версия — сразу, а не к следующему проходу
        return Response(self.get_serializer(article).data)

    @extend_schema(request=None, responses=s.ArticleSerializer)
    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        """Отклонить / снять с сайта."""
        article = reject_article(self.get_object())
        return Response(self.get_serializer(article).data)

    @extend_schema(request=None, responses={200: dict})
    @action(detail=True, methods=["post"])
    def telegram(self, request, pk=None):
        """Отправить опубликованную заметку в Telegram (повторно не отправляет)."""
        article = self.get_object()
        if article.status != Article.Status.PUBLISHED:
            return Response({"detail": "Сначала опубликуйте заметку"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            result = post_article(article)
        except Exception as exc:  # noqa: BLE001
            return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        return Response({"result": result})

    @extend_schema(request=None, responses={200: dict})
    @action(detail=True, methods=["post"])
    def facebook(self, request, pk=None):
        """Отправить опубликованную заметку на страницу Facebook (повторно не отправляет).

        «dry-run» — на сервере не заданы FACEBOOK_PAGE_ID / FACEBOOK_PAGE_TOKEN, пост не ушёл."""
        article = self.get_object()
        if article.status != Article.Status.PUBLISHED:
            return Response({"detail": "Сначала опубликуйте заметку"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            result = facebook.post_article(article)
        except Exception as exc:  # noqa: BLE001
            return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        article.refresh_from_db()
        return Response({"result": result, "facebook_post_id": article.facebook_post_id,
                         "facebook_posted_at": article.facebook_posted_at})

    @extend_schema(request=None, responses={200: s.ArticleSerializer, 429: dict, 502: dict})
    @action(detail=True, methods=["post"], url_path="pick-cover")
    def pick_cover(self, request, pk=None):
        """ИИ заново подбирает обложку по тексту заметки (один дешёвый запрос, несколько секунд)."""
        article = self.get_object()
        budget = current_budget()
        if budget.money_exceeded:
            return Response({"detail": f"Лимит ИИ на сегодня исчерпан (${budget.spent_today:.2f}/${budget.budget})"},
                            status=status.HTTP_429_TOO_MANY_REQUESTS)
        try:
            cover = choose_cover(article)
        except ai.AIError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_502_BAD_GATEWAY)
        if not cover:
            return Response({"detail": "ИИ вернул неизвестную обложку, оставили прежнюю"},
                            status=status.HTTP_502_BAD_GATEWAY)
        return Response(self.get_serializer(article).data)

    @extend_schema(request=s.CoverBatchSerializer, responses={202: s.PipelineRunSerializer, 409: dict})
    @action(detail=False, methods=["post"], url_path="pick-covers")
    def pick_covers(self, request):
        """Подобрать обложки ИИ пачке заметок в фоне. Ход и журнал — в GET /pipeline/{id}/."""
        params = s.CoverBatchSerializer(data=request.data)
        params.is_valid(raise_exception=True)
        ids = params.article_ids()
        if not ids:
            return Response({"detail": "Под условия не попала ни одна заметка"}, status=status.HTTP_400_BAD_REQUEST)
        try:
            run = start_covers(ids)
        except AlreadyRunning as busy:
            return Response({"detail": "Конвейер уже работает", "run": s.PipelineRunSerializer(busy.run).data},
                            status=status.HTTP_409_CONFLICT)
        return Response(s.PipelineRunSerializer(run).data, status=status.HTTP_202_ACCEPTED)


class SourceViewSet(viewsets.ModelViewSet):
    """Источники новостей: включение, вес доверия, проверка фида, сбор."""

    queryset = Source.objects.select_related("region").order_by("source_type", "name")
    serializer_class = s.SourceSerializer

    @extend_schema(request=None, responses={200: dict})
    @action(detail=True, methods=["post"])
    def check(self, request, pk=None):
        """Проверить, что адрес отдаёт RSS/Atom. С ?activate=1 — включить/выключить по итогам."""
        source = self.get_object()
        ok, detail = check_source(source)
        source.is_verified = ok
        source.verified_at = timezone.now()
        if request.query_params.get("activate") in ("1", "true"):
            source.is_active = ok
            if ok:
                source.is_broken, source.consecutive_failures = False, 0
        source.save()
        return Response({"ok": ok, "detail": detail, "source": self.get_serializer(source).data})

    @extend_schema(request=None, responses={200: dict})
    @action(detail=True, methods=["post"])
    def fetch(self, request, pk=None):
        """Собрать новые записи из этого источника прямо сейчас (без ИИ)."""
        result = fetch_all(Source.objects.filter(pk=self.get_object().pk), include_broken=True)[0]
        return Response({"created": result.created, "skipped": result.skipped,
                         "not_modified": result.not_modified, "error": result.error})

    @extend_schema(request=None, responses=s.SourceSerializer)
    @action(detail=True, methods=["post"])
    def reset(self, request, pk=None):
        """Сбросить счётчик ошибок и отметку «сломан»."""
        source = self.get_object()
        source.is_broken, source.consecutive_failures, source.last_error = False, 0, ""
        source.save()
        return Response(self.get_serializer(source).data)


class WeatherAlertViewSet(mixins.ListModelMixin, mixins.UpdateModelMixin, viewsets.GenericViewSet):
    """Погодные предупреждения. Можно скрыть предупреждение с сайта (is_hidden)."""

    queryset = WeatherAlert.objects.order_by("-is_active", "-effective")
    serializer_class = s.WeatherAlertSerializer
    http_method_names = ["get", "patch"]


@extend_schema(parameters=[
    OpenApiParameter("language", str, description="ru / uk — блоки только для этой версии; all — для обеих"),
])
class AdBannerViewSet(viewsets.ModelViewSet):
    """Рекламные блоки. Картинку загружайте как multipart/form-data, поле image."""

    queryset = AdBanner.objects.select_related("region")
    serializer_class = s.AdBannerSerializer
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_queryset(self):
        qs = super().get_queryset()
        if value := self.request.query_params.get("language"):
            qs = qs.filter(language="" if value == "all" else value)
        return qs


class PageViewSet(viewsets.ModelViewSet):
    """Статические страницы: «О проекте», «Реклама», «Контакты», политика и т.д."""

    queryset = Page.objects.all()
    serializer_class = s.PageSerializer
    lookup_field = "slug"


class RegionViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Region.objects.all()
    serializer_class = s.RegionSerializer
    lookup_field = "slug"
    pagination_class = None


class TopicViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Topic.objects.all()
    serializer_class = s.TopicSerializer
    lookup_field = "slug"
    pagination_class = None


class PipelineViewSet(viewsets.ReadOnlyModelViewSet):
    """Запуски конвейера: история и запуск нового прохода в фоне."""

    queryset = PipelineRun.objects.all()
    serializer_class = s.PipelineRunSerializer

    @extend_schema(request=s.PipelineStartSerializer, responses={202: s.PipelineRunSerializer, 409: dict})
    @action(detail=False, methods=["post"])
    def run(self, request):
        """Запустить конвейер сейчас. Ответ сразу, ход — в GET /pipeline/{id}/."""
        params = s.PipelineStartSerializer(data=request.data)
        params.is_valid(raise_exception=True)
        try:
            run = start_pipeline(**params.validated_data)
        except AlreadyRunning as busy:
            return Response({"detail": "Конвейер уже работает", "run": s.PipelineRunSerializer(busy.run).data},
                            status=status.HTTP_409_CONFLICT)
        return Response(s.PipelineRunSerializer(run).data, status=status.HTTP_202_ACCEPTED)


class SettingsView(APIView):
    """Настройки сайта и конвейера: пороги, лимиты, Telegram, AdSense."""

    @extend_schema(responses=s.SiteSettingsSerializer)
    def get(self, request):
        return Response(s.SiteSettingsSerializer(SiteSettings.load()).data)

    @extend_schema(request=s.SiteSettingsSerializer, responses=s.SiteSettingsSerializer)
    def patch(self, request):
        serializer = s.SiteSettingsSerializer(SiteSettings.load(), data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class StatsView(APIView):
    """Сводка: заметки, расходы на ИИ, лимиты, источники, последний запуск."""

    @extend_schema(responses={200: dict})
    def get(self, request):
        day_start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)

        def costs(qs):
            agg = qs.aggregate(cost=Sum("cost_usd"), calls=Count("id"))
            return {"usd": str(agg["cost"] or 0), "calls": agg["calls"],
                    "by_purpose": {row["purpose"]: str(row["cost"]) for row in
                                   qs.values("purpose").annotate(cost=Sum("cost_usd"))}}

        budget = current_budget()
        last = PipelineRun.objects.first()
        return Response({
            "articles": {
                "by_status": dict(Article.objects.values_list("status").annotate(n=Count("id"))),
                "published_today": Article.objects.filter(published_at__gte=day_start).count(),
            },
            "ai": {
                "provider": settings.AI_PROVIDER,
                "today": costs(AICall.objects.today()),
                "month": costs(AICall.objects.this_month()),
                "budget_usd": str(budget.budget),
                "articles_today": budget.articles_today,
                "max_articles": budget.max_articles,
                "urgent_only": budget.urgent_only,
            },
            "sources": {
                "active": Source.objects.filter(is_active=True).count(),
                "broken": Source.objects.filter(is_broken=True).count(),
                "total": Source.objects.count(),
            },
            "events": {
                "upcoming": Event.objects.upcoming().count(),
                "by_status": dict(Event.objects.values_list("status").annotate(n=Count("id"))),
            },
            "directory": {
                "listings_active": Listing.objects.filter(is_active=True).count(),
                "submissions_pending": Submission.objects.filter(status=Submission.Status.PENDING).count(),
            },
            "classifieds": {
                "active": Ad.objects.active().count(),
                "by_status": dict(Ad.objects.values_list("status").annotate(n=Count("id"))),
            },
            "comments": {
                "by_status": dict(Comment.objects.values_list("status").annotate(n=Count("id"))),
                "reported": Comment.objects.filter(reports__gt=0).count(),
            },
            "guides": dict(Guide.objects.values_list("status").annotate(n=Count("id"))),
            "media": dict(MediaItem.objects.values_list("kind").annotate(n=Count("id"))),
            "weather_alerts_active": WeatherAlert.objects.filter(is_active=True, is_hidden=False).count(),
            "last_run": s.PipelineRunSerializer(last).data if last else None,
        })


class TrafficView(APIView):
    """Посещаемость (люди без ботов), страницы, источники и список гайдов — для автопилота развития сайта."""

    @extend_schema(parameters=[OpenApiParameter("days", int, description="период в днях, 1–365 (по умолчанию 28)")],
                   responses={200: dict})
    def get(self, request):
        from guides.models import Guide
        from stats.admin import build_dashboard

        try:
            days = min(max(int(request.query_params.get("days", 28)), 1), 365)
        except ValueError:
            days = 28
        board = build_dashboard(days)
        start = timezone.localdate() - timedelta(days=days - 1)
        published = Article.objects.published().filter(published_at__date__gte=start)
        per_day = dict(published.values_list("published_at__date").annotate(n=Count("id")))
        return Response({
            "days": days,
            "today": board["today"],
            "yesterday": board["yesterday"],
            "period": board["period"],
            "avg_visitors_per_day": board["avg_visitors"],
            "views_per_visitor": board["views_per_visitor"],
            "counter_since": board["js_since"],
            "daily": [{"date": d["date"], "views": d["views"], "visitors": d["visitors"], "bots": d["bots"],
                       "articles_published": per_day.get(d["date"], 0)} for d in board["series"]],
            "devices": [{"device": d["label"], "pct": d["pct"]} for d in board["devices"]],
            "top_pages": board["pages"],
            "sources": board["sources"],
            "content": {
                "articles_published_total": Article.objects.published().count(),
                "articles_published_in_period": published.count(),
                "guides": list(Guide.objects.values("slug", "title", "status", "published_at").order_by("slug")),
            },
        })


class CoversView(APIView):
    """Все обложки с описаниями — id подходит для поля cover_image заметки."""

    @extend_schema(responses={200: dict})
    def get(self, request):
        return Response({
            pool: [{"id": c.base, "is_photo": c.is_photo, "description": describe(c),
                    "url": f"{settings.SITE_URL}{static(c.base + '-640.webp')}"} for c in covers]
            for pool, covers in sorted(cover_pools().items())
        })
