"""Фото со стоков вместо нарисованных иллюстраций гайдов (news/stock.py → GuidePhoto).

    python manage.py guide_photos                  # до 12 картинок за запуск, по всем опубликованным гайдам
    python manage.py guide_photos --slug florida-id
    python manage.py guide_photos --limit 200      # всё сразу

Обложка и каждая картинка в тексте ([[img:N|подпись]]) ищутся отдельно, по подписи и разделу. Где подходящего
фото нет, остаётся иллюстрация; такую картинку команда снова попробует через RETRY_DAYS дней. Новые гайды
подхватываются ночным запуском из cron сами. Гайды с подписью под обложкой (cover_credit) пропускаются:
их картинки подобраны вручную.
"""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from guides.models import Guide, GuidePhoto
from news import stock

RETRY_DAYS = 30


class Command(BaseCommand):
    help = "Подбирает фото со стоков вместо иллюстраций гайдов"

    def add_arguments(self, parser):
        parser.add_argument("--slug", help="только этот гайд")
        parser.add_argument("--limit", type=int, default=12, help="не больше стольких картинок за запуск")

    def handle(self, slug, limit, **options):
        if not stock.enabled():
            self.stderr.write("Подбор фото выключен: STOCK_PHOTOS_ENABLED=0 или нет модели ИИ")
            return
        self.stdout.write(stock.setup_summary())
        guides = Guide.objects.published().order_by("-published_at")
        if slug:
            guides = Guide.objects.filter(slug=slug)
        retry_before = timezone.now() - timedelta(days=RETRY_DAYS)
        found = missed = 0
        for guide in guides:
            if guide.cover_credit:  # картинки подобраны вручную, с подписями — не заменяем
                continue
            known = {p.number: p for p in guide.photos.all()}
            for number, brief in stock.guide_briefs(guide):
                if found + missed >= limit:
                    break
                old = known.get(number)
                if old and (old.photo_id or old.checked_at > retry_before):
                    continue
                try:
                    item = stock.find_photo(brief, say=self.stdout.write)
                except Exception as exc:  # noqa: BLE001 — сбой не записываем: попробуем в следующий запуск
                    self.stdout.write(f"{guide.slug} #{number}: ошибка — {type(exc).__name__}: {str(exc)[:200]}")
                    missed += 1
                    continue
                GuidePhoto.objects.update_or_create(guide=guide, number=number,
                                                    defaults={"photo": item, "checked_at": timezone.now()})
                found += item is not None
                missed += item is None
        self.stdout.write(self.style.SUCCESS(f"Гайды: фото поставлено {found}, не нашлось {missed}"))
