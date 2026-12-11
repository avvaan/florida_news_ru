"""Agent API раздела «Живая музыка»: /api/v1/livemusic/venues/ (описание — docs/API.md).

Через него помощник владельца раз в неделю обновляет расписания и даты проверки. Как и остальные ресурсы,
только для ключа сотрудника (DEFAULT_PERMISSION_CLASSES = IsAdminUser). Новая запись — черновик; статус
и дата проверки меняются только действиями publish / unpublish / archive / verify.
"""

from datetime import date

from django.conf import settings
from django.db.models import Q
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from . import models
from .models import DAY_CODES, DAYS, HIDE_DAYS, STALE_DAYS, City, Venue

UK_HELP = "Украинский перевод. Не прислали — переведёт ИИ после публикации"


class VenueSerializer(serializers.ModelSerializer):
    city = serializers.SlugRelatedField(slug_field="slug", queryset=City.objects.all(), required=False,
                                        allow_null=True, help_text="slug города: orlando, kissimmee, winter-park…")
    days = serializers.ListField(child=serializers.ChoiceField(choices=DAY_CODES), required=False, source="day_codes",
                                 help_text="Дни музыки: mon, tue, wed, thu, fri, sat, sun. [] — неизвестно")
    is_fresh = serializers.SerializerMethodField(help_text=f"проверено не больше {STALE_DAYS} дней назад")
    is_visible = serializers.SerializerMethodField(help_text="видно на сайте: опубликовано и проверено "
                                                             f"не больше {HIDE_DAYS} дней назад")
    page_url = serializers.SerializerMethodField()

    class Meta:
        model = Venue
        fields = ["id", "slug", "status", "name", "kind", "genre", "ru_uk_music", "description", "days", "starts_at",
                  "schedule_text", "cover_text", "city", "address", "lat", "lng", "phone", "website", "instagram",
                  "facebook", "source_url", "last_verified_at", "verified_by", "is_fresh", "is_visible", "editor_note",
                  "schedule_text_uk", "description_uk", "cover_text_uk", "origin", "created_at", "updated_at",
                  "page_url"]
        read_only_fields = ["status", "last_verified_at", "verified_by", "origin", "created_at", "updated_at"]
        extra_kwargs = {
            "slug": {"required": False},
            "status": {"help_text": "Меняется действиями publish / unpublish / archive"},
            "last_verified_at": {"help_text": "Меняется действием verify"},
            **{f"{name}_uk": {"help_text": UK_HELP} for name in Venue.TRANSLATED},
        }

    def get_is_fresh(self, obj) -> bool:
        return obj.is_fresh

    def get_is_visible(self, obj) -> bool:
        return obj.is_visible

    def get_page_url(self, obj) -> str:
        return f"{settings.SITE_URL}{obj.get_absolute_url()}"

    def _save(self, venue, validated):
        days = validated.pop("day_codes", None)
        for key, value in validated.items():
            setattr(venue, key, value)
        if days is not None:
            for code, field, _short, _label in DAYS:
                setattr(venue, field, code in days)
        venue.save()
        sent = [validated[key] for name in Venue.TRANSLATED if (key := f"{name}_uk") in validated]
        if sent:  # свой перевод — ИИ его не перепишет, пока не поправят русский текст; пустой — снова за ИИ
            venue.uk_hash = venue.source_hash() if any(sent) else ""
            venue.save(update_fields=["uk_hash"])
        return venue

    def create(self, validated):
        return self._save(Venue(origin=Venue.Origin.API, status=Venue.Status.DRAFT), validated)

    def update(self, venue, validated):
        return self._save(venue, validated)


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
    OpenApiParameter("due", bool, description=f"пора проверить: не проверялось больше {STALE_DAYS} дней или ни разу"),
    OpenApiParameter("q", str, description="поиск по названию, адресу, сайту, Instagram"),
])
class VenueViewSet(viewsets.ModelViewSet):
    """Заведения с живой музыкой. Новые — черновики; publish, unpublish, archive и verify — отдельные действия."""

    serializer_class = VenueSerializer

    def get_queryset(self):
        qs = Venue.objects.select_related("city").order_by("name")
        params = self.request.query_params
        if value := params.get("status"):
            qs = qs.filter(status=value)
        if value := params.get("city"):
            qs = qs.filter(city__slug=value)
        if str(params.get("due", "")).lower() in ("1", "true", "yes"):
            qs = qs.due(STALE_DAYS)
        if value := params.get("q"):
            qs = qs.filter(Q(name__icontains=value) | Q(address__icontains=value) | Q(website__icontains=value) |
                           Q(instagram__icontains=value))
        return qs

    def _status(self, venue: Venue, value: str) -> Response:
        venue.status = value
        venue.save(update_fields=["status", "updated_at"])
        return Response(self.get_serializer(venue).data)

    @extend_schema(request=None, responses={200: VenueSerializer, 400: dict})
    @action(detail=True, methods=["post"])
    def publish(self, request, pk=None):
        """Опубликовать. Нужны город и проверка расписания не старше HIDE_DAYS дней (сначала verify)."""
        venue = self.get_object()
        if venue.city_id is None:
            return Response({"detail": "Нет города — укажите city"}, status=status.HTTP_400_BAD_REQUEST)
        days = venue.verified_days_ago
        if days is None or days > HIDE_DAYS:
            return Response({"detail": f"Расписание не проверено за {HIDE_DAYS} дней — сначала POST …/verify/"},
                            status=status.HTTP_400_BAD_REQUEST)
        return self._status(venue, Venue.Status.PUBLISHED)

    @extend_schema(request=None, responses=VenueSerializer)
    @action(detail=True, methods=["post"])
    def unpublish(self, request, pk=None):
        """Снять с сайта (станет черновиком)."""
        return self._status(self.get_object(), Venue.Status.DRAFT)

    @extend_schema(request=None, responses=VenueSerializer)
    @action(detail=True, methods=["post"])
    def archive(self, request, pk=None):
        """В архив: заведение закрылось или музыки больше нет."""
        return self._status(self.get_object(), Venue.Status.ARCHIVED)

    @extend_schema(request=VerifySerializer, responses=VenueSerializer)
    @action(detail=True, methods=["post"])
    def verify(self, request, pk=None):
        """Отметить, что расписание проверено (по умолчанию сегодня). Статус не меняет."""
        params = VerifySerializer(data=request.data)
        params.is_valid(raise_exception=True)
        venue = self.get_object()
        venue.last_verified_at = params.validated_data.get("date") or models.today()
        venue.verified_by = Venue.VerifiedBy.EDITOR
        fields = ["last_verified_at", "verified_by", "updated_at"]
        if url := params.validated_data.get("source_url"):
            venue.source_url = url
            fields.append("source_url")
        venue.save(update_fields=fields)
        return Response(self.get_serializer(venue).data)
