"""Agent API «Что посмотреть» (docs/API.md): /api/v1/cinema/films/, /cinema/cinemas/, /cinema/showings/,
/cinema/collect/ (ручной запуск бота).

Как у «Живой музыки» и «Где поесть»: только ключ сотрудника; новая запись — черновик, статус меняется действиями
publish / unpublish / archive. У фильма ещё review — «проверено редакцией» (после этого бот карточку не переписывает)
и re_enrich — собрать описание и факты заново при следующем проходе бота.
"""

from django.conf import settings
from django.db.models import Q
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from livemusic.models import City

from . import models, runs
from .models import MIN_FACTS, SHOWING_DAYS, Cinema, Film, Genre, Origin, Rating, Showing, Status

UK_HELP = "Украинский перевод. Не прислали — переведёт ИИ после публикации"


def _send_uk(obj, validated, names):
    sent = [validated[key] for name in names if (key := f"{name}_uk") in validated]
    if sent:
        obj.uk_hash = obj.source_hash() if any(sent) else ""
        obj.save(update_fields=["uk_hash"])


class FactSerializer(serializers.Serializer):
    text = serializers.CharField(max_length=500)
    source = serializers.URLField(max_length=500, help_text="Страница, где написан факт. Без источника факт не "
                                                            "принимается")


class FilmSerializer(serializers.ModelSerializer):
    genres = serializers.ListField(child=serializers.ChoiceField(choices=Genre.values), required=False,
                                   help_text="Коды жанров, первый — основной: " + ", ".join(Genre.values))
    rating = serializers.ChoiceField(choices=["", *Rating.values], required=False, allow_blank=True)
    facts = FactSerializer(many=True, required=False, help_text=f"Интересные факты; для публикации — не меньше "
                                                                f"{MIN_FACTS}, у каждого источник")
    now_showing = serializers.SerializerMethodField(help_text=f"идёт хотя бы в одном опубликованном кинотеатре "
                                                              f"(видели в репертуаре за {SHOWING_DAYS} дней)")
    page_url = serializers.SerializerMethodField()

    class Meta:
        model = Film
        fields = ["id", "slug", "status", "reviewed", "title", "original_title", "year", "runtime_min", "rating",
                  "genres", "director", "cast", "countries", "language", "description", "facts", "trailer_url",
                  "poster_url", "editor_note", "title_uk", "description_uk", "facts_text_uk", "origin", "enriched_at",
                  "created_at", "updated_at", "now_showing", "page_url"]
        read_only_fields = ["status", "reviewed", "origin", "enriched_at", "created_at", "updated_at"]
        extra_kwargs = {"slug": {"required": False},
                        "status": {"help_text": "Меняется действиями publish / unpublish / archive"},
                        "facts_text_uk": {"help_text": "Факты по-украински, по одному на строку, в том же порядке"},
                        **{f"{name}_uk": {"help_text": UK_HELP} for name in ("title", "description")}}

    def get_now_showing(self, obj) -> bool:
        return Film.objects.now_showing().filter(pk=obj.pk).exists()

    def get_page_url(self, obj) -> str:
        return f"{settings.SITE_URL}{obj.get_absolute_url()}"

    def _save(self, film, validated):
        for key, value in validated.items():
            setattr(film, key, value)
        film.save()
        _send_uk(film, validated, Film.TRANSLATED)
        return film

    def create(self, validated):
        return self._save(Film(origin=Origin.ADMIN, status=Status.DRAFT), validated)

    def update(self, film, validated):
        return self._save(film, validated)


class CinemaSerializer(serializers.ModelSerializer):
    city = serializers.SlugRelatedField(slug_field="slug", queryset=City.objects.all(), required=False, allow_null=True,
                                        help_text="slug города: miami, orlando, tampa, kissimmee…")
    page_url = serializers.SerializerMethodField()

    class Meta:
        model = Cinema
        fields = ["id", "slug", "status", "name", "chain", "description", "shows_ru_uk", "city", "address", "lat",
                  "lng", "phone", "website", "showtimes_url", "last_checked_at", "checked_on_site", "editor_note",
                  "description_uk", "origin", "created_at", "updated_at", "page_url"]
        read_only_fields = ["status", "last_checked_at", "checked_on_site", "origin", "created_at", "updated_at"]
        extra_kwargs = {"slug": {"required": False},
                        "status": {"help_text": "Меняется действиями publish / unpublish / archive"},
                        "showtimes_url": {"help_text": "Страница сеансов на сайте кинотеатра: её раз в три дня читает "
                                                       "бот"},
                        "description_uk": {"help_text": UK_HELP}}

    def get_page_url(self, obj) -> str:
        return f"{settings.SITE_URL}{obj.get_absolute_url()}"

    def _save(self, cinema, validated):
        for key, value in validated.items():
            setattr(cinema, key, value)
        cinema.save()
        _send_uk(cinema, validated, Cinema.TRANSLATED)
        return cinema

    def create(self, validated):
        return self._save(Cinema(origin=Origin.ADMIN, status=Status.DRAFT), validated)

    def update(self, cinema, validated):
        return self._save(cinema, validated)


class ShowingSerializer(serializers.ModelSerializer):
    cinema = serializers.SlugRelatedField(slug_field="slug", queryset=Cinema.objects.all())
    film = serializers.SlugRelatedField(slug_field="slug", queryset=Film.objects.all())

    class Meta:
        model = Showing
        fields = ["id", "cinema", "film", "first_seen", "last_seen", "times_text", "formats", "language_note",
                  "method", "source_url"]
        read_only_fields = ["method"]
        extra_kwargs = {"first_seen": {"required": False}, "last_seen": {
            "required": False, "help_text": f"Последний день, когда фильм видели в репертуаре (по умолчанию сегодня). "
                                            f"На сайте показ виден {SHOWING_DAYS} дней после этой даты"}}
        validators = []  # пара (cinema, film) уникальна: повторный POST обновляет показ

    def create(self, validated):
        showing, _created = Showing.objects.update_or_create(
            cinema=validated.pop("cinema"), film=validated.pop("film"),
            defaults={"method": Showing.Method.EDITOR, "last_seen": models.today(), **validated})
        return showing

    def update(self, showing, validated):
        validated["method"] = Showing.Method.EDITOR
        return super().update(showing, validated)


def _truthy(value) -> bool:
    return str(value or "").lower() in ("1", "true", "yes")


class StatusActions:
    def _status(self, obj, value):
        obj.status = value
        obj.save(update_fields=["status", "updated_at"])
        return Response(self.get_serializer(obj).data)

    def _check_publish(self, obj):
        return None

    @extend_schema(request=None, responses={200: dict, 400: dict})
    @action(detail=True, methods=["post"])
    def publish(self, request, pk=None):
        obj = self.get_object()
        if problem := self._check_publish(obj):
            return Response({"detail": problem}, status=status.HTTP_400_BAD_REQUEST)
        return self._status(obj, Status.PUBLISHED)

    @extend_schema(request=None, responses=dict)
    @action(detail=True, methods=["post"])
    def unpublish(self, request, pk=None):
        return self._status(self.get_object(), Status.DRAFT)

    @extend_schema(request=None, responses=dict)
    @action(detail=True, methods=["post"])
    def archive(self, request, pk=None):
        return self._status(self.get_object(), Status.ARCHIVED)


@extend_schema(parameters=[
    OpenApiParameter("status", str, description="draft / published / archived"),
    OpenApiParameter("now_showing", bool, description="только идущие в опубликованных кинотеатрах"),
    OpenApiParameter("reviewed", bool, description="проверено редакцией (true/false)"),
    OpenApiParameter("q", str, description="поиск по названию, оригинальному названию, режиссёру"),
])
class FilmViewSet(StatusActions, viewsets.ModelViewSet):
    """Фильмы. Бот заводит их сам по репертуару и собирает описание и факты; здесь их можно поправить и проверить."""

    serializer_class = FilmSerializer

    def get_queryset(self):
        params = self.request.query_params
        qs = Film.objects.now_showing() if _truthy(params.get("now_showing")) else Film.objects.all()
        qs = qs.order_by("title")
        if value := params.get("status"):
            qs = qs.filter(status=value)
        if (value := params.get("reviewed")) not in (None, ""):
            qs = qs.filter(reviewed=_truthy(value))
        if value := params.get("q"):
            qs = qs.filter(Q(title__icontains=value) | Q(original_title__icontains=value)
                           | Q(director__icontains=value))
        return qs

    def _check_publish(self, film):
        if len((film.description or "").strip()) < 100:
            return "Нет описания (нужно хотя бы 100 знаков)"
        if len(film.facts or []) < MIN_FACTS:
            return f"Нужно не меньше {MIN_FACTS} фактов с источниками"
        return None

    @extend_schema(request=None, responses=FilmSerializer)
    @action(detail=True, methods=["post"])
    def review(self, request, pk=None):
        """Отметить «проверено редакцией»: бот больше не переписывает описание и факты."""
        film = self.get_object()
        film.reviewed = True
        film.save(update_fields=["reviewed", "updated_at"])
        return Response(self.get_serializer(film).data)

    @extend_schema(request=None, responses=FilmSerializer)
    @action(detail=True, methods=["post"])
    def re_enrich(self, request, pk=None):
        """Собрать описание и факты заново при следующем проходе бота (снимает «проверено редакцией»)."""
        film = self.get_object()
        film.enriched_at, film.enrich_attempts, film.reviewed, film.media_checked_at = None, 0, False, None
        film.save(update_fields=["enriched_at", "enrich_attempts", "reviewed", "media_checked_at", "updated_at"])
        return Response(self.get_serializer(film).data)


@extend_schema(parameters=[
    OpenApiParameter("status", str, description="draft / published / archived"),
    OpenApiParameter("city", str, description="slug города"),
    OpenApiParameter("q", str, description="поиск по названию, сети, адресу, сайту"),
])
class CinemaViewSet(StatusActions, viewsets.ModelViewSet):
    """Кинотеатры. Новые — черновики; публикует редакция."""

    serializer_class = CinemaSerializer

    def get_queryset(self):
        params = self.request.query_params
        qs = Cinema.objects.select_related("city").order_by("name")
        if value := params.get("status"):
            qs = qs.filter(status=value)
        if value := params.get("city"):
            qs = qs.filter(city__slug=value)
        if value := params.get("q"):
            qs = qs.filter(Q(name__icontains=value) | Q(chain__icontains=value) | Q(address__icontains=value)
                           | Q(website__icontains=value))
        return qs

    def _check_publish(self, cinema):
        return "Нет города — укажите city" if cinema.city_id is None else None


@extend_schema(parameters=[
    OpenApiParameter("cinema", str, description="slug кинотеатра"),
    OpenApiParameter("film", str, description="slug фильма"),
    OpenApiParameter("current", bool, description=f"только текущие (видели за {SHOWING_DAYS} дней)"),
])
class ShowingViewSet(viewsets.ModelViewSet):
    """Репертуар: фильм в кинотеатре. Обычно его ведёт бот; POST той же пары обновляет показ (method=editor)."""

    serializer_class = ShowingSerializer

    def get_queryset(self):
        params = self.request.query_params
        qs = Showing.objects.select_related("cinema", "film").order_by("-last_seen", "cinema__name")
        if _truthy(params.get("current")):
            qs = qs.current()
        if value := params.get("cinema"):
            qs = qs.filter(cinema__slug=value)
        if value := params.get("film"):
            qs = qs.filter(film__slug=value)
        return qs


# --- Ручной запуск бота ----------------------------------------------------------------------------

class CollectSerializer(serializers.Serializer):
    cinemas = serializers.ListField(child=serializers.SlugField(), required=False, max_length=40,
                                    help_text="slug кинотеатров: сверить только их (даже если сегодня уже сверяли). "
                                              "Пусто — весь утренний проход")
    search = serializers.BooleanField(default=True, help_text="Искать новые кинотеатры (только для полного прохода)")
    enrich = serializers.BooleanField(default=True, help_text="Собрать описания и факты новых фильмов")
    discover = serializers.ListField(child=serializers.SlugField(), required=False, max_length=60,
                                     help_text="Сначала найти кинотеатры в этих городах (slug) или частях штата "
                                               "(yug, tsentr, zapad, sever); найденные — черновики, сразу сверяются")
    recheck_media = serializers.BooleanField(default=False, help_text="Заново искать постеры всем фильмам в прокате "
                                                                      "без постера (иначе — раз в неделю)")
    mode = serializers.ChoiceField(choices=["all", "major"], default="all",
                                   help_text="С discover: all — все кинотеатры, major — только крупные")


class CollectView(APIView):
    """Бот «Что посмотреть» вручную: POST — запустить (202; пока идёт прошлый проход — 409), GET — состояние."""

    @extend_schema(responses={200: dict})
    def get(self, request):
        return Response(runs.status())

    @extend_schema(request=CollectSerializer, responses={202: dict, 409: dict})
    def post(self, request):
        ser = CollectSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        ids = None
        if slugs := ser.validated_data.get("cinemas"):
            found = dict(Cinema.objects.exclude(status=Status.ARCHIVED).filter(slug__in=slugs)
                         .values_list("slug", "pk"))
            if missing := [s for s in slugs if s not in found]:
                return Response({"cinemas": [f"Нет такого кинотеатра (или он в архиве): {', '.join(missing)}"]},
                                status=status.HTTP_400_BAD_REQUEST)
            ids = list(found.values())
        discover = ser.validated_data.get("discover") or None
        if discover:
            from .collector import resolve_cities

            try:
                resolve_cities(discover)
            except ValueError as exc:
                return Response({"discover": [str(exc)]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            info = runs.start(cinemas=ids, search=ser.validated_data["search"], discover=discover,
                              mode=ser.validated_data["mode"], recheck_media=ser.validated_data["recheck_media"],
                              enrich=ser.validated_data["enrich"], by=f"api:{request.user.get_username()}")
        except runs.AlreadyRunning as busy:
            return Response({"detail": "Бот уже работает — дождитесь конца", "running": busy.info},
                            status=status.HTTP_409_CONFLICT)
        return Response({"detail": "Бот запущен; итог — GET этого же адреса", "running": info},
                        status=status.HTTP_202_ACCEPTED)
