"""Agent API очереди блогов: /api/v1/lenta/queue/ (docs/API.md). Только ключ сотрудника.

Записи блога, написанные заранее: добавить одну или пачку, вычитать и поправить, пока запись не вышла,
и опубликовать следующую, не дожидаясь вечера (действие publish). Публикует очередь lenta/queue.py.
"""

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from news.models import Region

from . import queue
from .models import Profile, QueuedPost

PUBLISHED_ERROR = ("Запись уже вышла в блог — в очереди её нельзя изменить или удалить. "
                   "Сам пост правится в админке: «Лента и блоги» → «Посты»")


def blog_field(**kwargs):
    return serializers.SlugRelatedField(
        slug_field="slug", queryset=Profile.objects.all(), **kwargs,
        error_messages={"does_not_exist": "Нет блога с адресом «{value}» (адрес — последняя часть /blogi/<адрес>/)"})


def site_url(post) -> str | None:
    return f"{settings.SITE_URL}{post.get_absolute_url()}" if post else None


class QueuedPostSerializer(serializers.ModelSerializer):
    blog = blog_field(source="profile", help_text="адрес (slug) блога: /blogi/<адрес>/")
    blog_name = serializers.SerializerMethodField(help_text="название блога")
    region = serializers.SlugRelatedField(slug_field="slug", queryset=Region.objects.all(), required=False,
                                          allow_null=True, help_text="slug региона: GET /api/v1/regions/")
    post = serializers.PrimaryKeyRelatedField(read_only=True, help_text="id поста, когда запись вышла")
    post_url = serializers.SerializerMethodField(help_text="страница поста на сайте, когда запись вышла")

    class Meta:
        model = QueuedPost
        fields = ["id", "blog", "blog_name", "title", "text", "region", "position", "created_at", "published_at",
                  "post", "post_url"]
        read_only_fields = ["created_at", "published_at"]
        extra_kwargs = {"position": {"required": False, "help_text": "Порядок выхода внутри блога, по возрастанию. "
                                                                     "Не указан или 0 — в конец очереди"}}

    def get_blog_name(self, obj) -> str:
        return str(obj.profile.title)

    def get_post_url(self, obj) -> str | None:
        return site_url(obj.post)


class QueuePublishSerializer(serializers.Serializer):
    blog = blog_field(required=False, allow_null=True, help_text="Только этот блог (slug). Без него — все блоги")
    force = serializers.BooleanField(required=False, default=False,
                                     help_text="Не ждать вечера и не смотреть, выходила ли запись сегодня")


class QueuePublishedSerializer(serializers.Serializer):
    id = serializers.IntegerField(help_text="id поста")
    blog = serializers.CharField(help_text="адрес (slug) блога")
    title = serializers.CharField(allow_blank=True)
    url = serializers.CharField(help_text="страница поста на сайте")


class QueuePublishResultSerializer(serializers.Serializer):
    published = QueuePublishedSerializer(many=True)
    left = serializers.DictField(child=serializers.IntegerField(),
                                 help_text="Сколько записей ещё ждёт в очереди: адрес блога → число")


@extend_schema_view(
    list=extend_schema(parameters=[
        OpenApiParameter("blog", str, description="адрес (slug) блога"),
        OpenApiParameter("published", bool, description="1 — уже вышли, 0 — ещё в очереди"),
    ]),
    create=extend_schema(description="Добавить в очередь. Тело — объект (одна запись) или массив объектов (пачка): "
                                     "записи встают в очередь в порядке массива, в ответе — массив. Пачка "
                                     "добавляется целиком или не добавляется вовсе."),
)
class QueuedPostViewSet(viewsets.ModelViewSet):
    """Очередь блогов: записи, написанные заранее, выходят в блог по одной в сутки (с 19:00 по Флориде).

    Править и удалять можно только записи, которые ещё не вышли.
    """

    serializer_class = QueuedPostSerializer

    def get_queryset(self):
        qs = QueuedPost.objects.select_related("profile", "region", "post")
        params = self.request.query_params
        if value := params.get("blog"):
            qs = qs.filter(profile__slug=value)
        if (value := params.get("published")) is not None:
            qs = qs.filter(published_at__isnull=str(value).lower() not in ("1", "true", "yes"))
        return qs

    def get_serializer(self, *args, **kwargs):
        if self.action == "create" and isinstance(kwargs.get("data"), list):
            kwargs.update(many=True, allow_empty=False)
        return super().get_serializer(*args, **kwargs)

    def get_object(self):
        entry = super().get_object()
        if self.action in ("update", "partial_update", "destroy") and entry.is_published:
            raise serializers.ValidationError({"detail": PUBLISHED_ERROR})
        return entry

    @transaction.atomic
    def perform_create(self, serializer):
        serializer.save()

    @extend_schema(request=QueuePublishSerializer, responses=QueuePublishResultSerializer)
    @action(detail=False, methods=["post"])
    def publish(self, request):
        """Опубликовать следующую запись каждого блога (или одного — blog), как это делает cron.

        Без force — только с 19:00 по Флориде и если сегодня из очереди блога ещё ничего не выходило;
        force=true публикует сразу. За вызов — не больше одной записи на блог.
        """
        params = QueuePublishSerializer(data=request.data)
        params.is_valid(raise_exception=True)
        blog = params.validated_data.get("blog")
        posts = queue.publish_due(force=params.validated_data["force"], only=blog.slug if blog else None)
        slugs = dict(Profile.objects.filter(user__in=[p.author_id for p in posts]).values_list("user_id", "slug"))
        left = (QueuedPost.objects.values("profile__slug").order_by("profile__slug")
                .annotate(n=Count("pk", filter=Q(published_at__isnull=True))))
        if blog:
            left = left.filter(profile=blog)
        return Response({
            "published": [{"id": p.pk, "blog": slugs[p.author_id], "title": p.title, "url": site_url(p)}
                          for p in posts],
            "left": {**({blog.slug: 0} if blog else {}), **{row["profile__slug"]: row["n"] for row in left}},
        })
