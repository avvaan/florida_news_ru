"""Agent API «Где поесть»: /api/v1/food/restaurants/ (docs/API.md). Как у «Живой музыки»: только ключ сотрудника,
новая запись — черновик, статус и дата проверки меняются действиями publish / unpublish / archive / verify."""

from datetime import date

from django.conf import settings
from django.db.models import Q
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from livemusic.models import City

from . import models
from .models import HIDE_DAYS, OCCASION_CODES, OCCASIONS, STALE_DAYS, Restaurant

UK_HELP = "Украинский перевод. Не прислали — переведёт ИИ после публикации"


class RestaurantSerializer(serializers.ModelSerializer):
    city = serializers.SlugRelatedField(slug_field="slug", queryset=City.objects.all(), required=False, allow_null=True,
                                        help_text="slug города: miami, orlando, tampa, kissimmee…")
    occasions = serializers.ListField(child=serializers.ChoiceField(choices=OCCASION_CODES), required=False,
                                      source="occasion_codes",
                                      help_text="Поводы: " + ", ".join(OCCASION_CODES) + ". [] — не указано")
    is_fresh = serializers.SerializerMethodField(help_text=f"проверено не больше {STALE_DAYS} дней назад")
    is_visible = serializers.SerializerMethodField(help_text=f"видно на сайте: опубликовано и проверено не больше "
                                                             f"{HIDE_DAYS} дней назад")
    page_url = serializers.SerializerMethodField()

    class Meta:
        model = Restaurant
        fields = ["id", "slug", "status", "name", "cuisine", "price", "speaks_ru_uk", "description", "occasions",
                  "hours_text", "city", "address", "lat", "lng", "phone", "website", "instagram", "facebook",
                  "source_url", "last_verified_at", "verified_by", "is_fresh", "is_visible", "editor_note", "description_uk",
                  "hours_text_uk", "origin", "created_at", "updated_at", "page_url"]
        read_only_fields = ["status", "last_verified_at", "verified_by", "origin", "created_at", "updated_at"]
        extra_kwargs = {"slug": {"required": False},
                        "status": {"help_text": "Меняется действиями publish / unpublish / archive"},
                        "last_verified_at": {"help_text": "Меняется действием verify"},
                        **{f"{name}_uk": {"help_text": UK_HELP} for name in Restaurant.TRANSLATED}}

    def get_is_fresh(self, obj) -> bool:
        return obj.is_fresh

    def get_is_visible(self, obj) -> bool:
        return obj.is_visible

    def get_page_url(self, obj) -> str:
        return f"{settings.SITE_URL}{obj.get_absolute_url()}"

    def _save(self, item, validated):
        occasions = validated.pop("occasion_codes", None)
        for key, value in validated.items():
            setattr(item, key, value)
        if occasions is not None:
            for code, field, _label in OCCASIONS:
                setattr(item, field, code in occasions)
        item.save()
        sent = [validated[key] for name in Restaurant.TRANSLATED if (key := f"{name}_uk") in validated]
        if sent:
            item.uk_hash = item.source_hash() if any(sent) else ""
            item.save(update_fields=["uk_hash"])
        return item

    def create(self, validated):
        return self._save(Restaurant(origin=Restaurant.Origin.API, status=Restaurant.Status.DRAFT), validated)

    def update(self, item, validated):
        return self._save(item, validated)


class VerifySerializer(serializers.Serializer):
    date = serializers.DateField(required=False, help_text="Когда проверено (ГГГГ-ММ-ДД). По умолчанию — сегодня")
    source_url = serializers.URLField(required=False, help_text="Где проверено, если источник поменялся")

    def validate_date(self, value: date) -> date:
        if value > models.today():
            raise serializers.ValidationError("Дата проверки не может быть в будущем")
        return value


@extend_schema(parameters=[
    OpenApiParameter("status", str, description="draft / published / archived"),
    OpenApiParameter("city", str, description="slug города"),
    OpenApiParameter("occasion", str, description="код повода"),
    OpenApiParameter("due", bool, description=f"пора проверить: не проверялось больше {STALE_DAYS} дней или ни разу"),
    OpenApiParameter("q", str, description="поиск по названию, адресу, сайту"),
])
class RestaurantViewSet(viewsets.ModelViewSet):
    """Рестораны и кафе. Новые — черновики; publish, unpublish, archive и verify — отдельные действия."""

    serializer_class = RestaurantSerializer

    def get_queryset(self):
        qs = Restaurant.objects.select_related("city").order_by("name")
        params = self.request.query_params
        if value := params.get("status"):
            qs = qs.filter(status=value)
        if value := params.get("city"):
            qs = qs.filter(city__slug=value)
        if (value := params.get("occasion")) in OCCASION_CODES:
            qs = qs.for_occasion(value)
        if str(params.get("due", "")).lower() in ("1", "true", "yes"):
            qs = qs.due(STALE_DAYS)
        if value := params.get("q"):
            qs = qs.filter(Q(name__icontains=value) | Q(address__icontains=value) | Q(website__icontains=value))
        return qs

    def _status(self, item, value):
        item.status = value
        item.save(update_fields=["status", "updated_at"])
        return Response(self.get_serializer(item).data)

    @extend_schema(request=None, responses={200: RestaurantSerializer, 400: dict})
    @action(detail=True, methods=["post"])
    def publish(self, request, pk=None):
        """Опубликовать. Нужны город, описание и проверка не старше HIDE_DAYS дней (сначала verify)."""
        item = self.get_object()
        if item.city_id is None:
            return Response({"detail": "Нет города — укажите city"}, status=status.HTTP_400_BAD_REQUEST)
        if not item.description.strip():
            return Response({"detail": "Нет описания — в разделе это главное"}, status=status.HTTP_400_BAD_REQUEST)
        days = item.verified_days_ago
        if days is None or days > HIDE_DAYS:
            return Response({"detail": f"Не проверено за {HIDE_DAYS} дней — сначала POST …/verify/"},
                            status=status.HTTP_400_BAD_REQUEST)
        return self._status(item, Restaurant.Status.PUBLISHED)

    @extend_schema(request=None, responses=RestaurantSerializer)
    @action(detail=True, methods=["post"])
    def unpublish(self, request, pk=None):
        return self._status(self.get_object(), Restaurant.Status.DRAFT)

    @extend_schema(request=None, responses=RestaurantSerializer)
    @action(detail=True, methods=["post"])
    def archive(self, request, pk=None):
        return self._status(self.get_object(), Restaurant.Status.ARCHIVED)

    @extend_schema(request=VerifySerializer, responses=RestaurantSerializer)
    @action(detail=True, methods=["post"])
    def verify(self, request, pk=None):
        """Отметить, что данные проверены (по умолчанию сегодня). Статус не меняет."""
        params = VerifySerializer(data=request.data)
        params.is_valid(raise_exception=True)
        item = self.get_object()
        item.last_verified_at = params.validated_data.get("date") or models.today()
        item.verified_by = Restaurant.VerifiedBy.EDITOR
        fields = ["last_verified_at", "verified_by", "updated_at"]
        if url := params.validated_data.get("source_url"):
            item.source_url = url
            fields.append("source_url")
        item.save(update_fields=fields)
        return Response(self.get_serializer(item).data)
