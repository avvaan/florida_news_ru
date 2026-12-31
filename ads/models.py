from functools import lru_cache

from django.db import models
from django.db.models import Q
from django.utils import timezone

from core.i18n import for_language, language_field


@lru_cache(maxsize=128)
def image_dimensions(name: str) -> tuple[int, int] | None:
    """Размер картинки баннера в пикселях (по имени файла; файл читаем один раз на процесс)."""
    from django.core.files.images import get_image_dimensions
    from django.core.files.storage import default_storage

    try:
        with default_storage.open(name) as f:
            width, height = get_image_dimensions(f)
    except Exception:  # файла нет на диске — баннер покажется без размеров, как раньше
        return None
    return (width, height) if width and height else None


class AdBannerQuerySet(models.QuerySet):
    def running(self, slot, region=None):
        """Что показывать сейчас на странице: место (одно или несколько), даты, город и язык текущей страницы."""
        now = timezone.now()
        slots = [slot] if isinstance(slot, str) else list(slot)
        qs = self.filter(for_language(), slot__in=slots, is_active=True).filter(
            Q(starts_at__isnull=True) | Q(starts_at__lte=now),
            Q(ends_at__isnull=True) | Q(ends_at__gte=now),
        )
        if region is not None:
            qs = qs.filter(Q(region__isnull=True) | Q(region=region))
        return qs.order_by("-priority", "?")


class AdBanner(models.Model):
    """Прямая реклама местного бизнеса."""

    class Slot(models.TextChoices):
        TOP = "top", "Под шапкой (широкий)"
        SIDEBAR = "sidebar", "Боковая колонка"
        INFEED = "infeed", "В ленте / под заметкой"

    advertiser = models.CharField("рекламодатель", max_length=120)
    slot = models.CharField("место", max_length=20, choices=Slot.choices)
    # Папка promo/, не ads/: блокировщики режут картинки по адресу /media/ads/ (правило EasyList).
    image = models.ImageField("картинка", upload_to="promo/", blank=True)
    headline = models.CharField(
        "текст", max_length=140, blank=True, help_text="Показывается, если нет картинки, и как alt"
    )
    url = models.URLField("ссылка")
    region = models.ForeignKey(
        "news.Region", verbose_name="город", null=True, blank=True, on_delete=models.SET_NULL,
        help_text="Пусто — показывать везде",
    )
    language = language_field("«Только украинская» — только на страницах /uk/…, «только русская» — без них.")
    starts_at = models.DateTimeField("показывать с", null=True, blank=True)
    ends_at = models.DateTimeField("показывать до", null=True, blank=True)
    is_active = models.BooleanField("включено", default=True)
    priority = models.PositiveSmallIntegerField("приоритет", default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = AdBannerQuerySet.as_manager()

    class Meta:
        ordering = ["-is_active", "-priority", "-created_at"]
        verbose_name = "рекламный блок"
        verbose_name_plural = "рекламные блоки"

    def __str__(self):
        return f"{self.advertiser} — {self.get_slot_display()}"

    @property
    def image_size(self) -> tuple[int, int] | None:
        """(ширина, высота) картинки для атрибутов width/height: браузер заранее оставляет под баннер место,
        и страница не прыгает, когда он загрузится (CLS — один из показателей Core Web Vitals)."""
        return image_dimensions(self.image.name) if self.image else None
