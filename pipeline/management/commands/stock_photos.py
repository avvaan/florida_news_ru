"""Стоковые фото опубликованным заметкам без фото (news/stock.py).

    python manage.py stock_photos              # заметки за 7 дней, не больше 30
    python manage.py stock_photos --days 60 --limit 200
    python manage.py stock_photos --article 1234

Новые заметки получают фото сами при публикации; команда — для старых и для тех, где тогда не нашлось.
Заметки с фото и с обложкой, выбранной вручную, не трогает.
"""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from news import stock
from news.models import Article


class Command(BaseCommand):
    help = "Подбирает стоковые фото опубликованным заметкам без фото"

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=7, help="за сколько дней (по дате публикации)")
        parser.add_argument("--limit", type=int, default=30, help="не больше стольких заметок за запуск")
        parser.add_argument("--article", type=int, help="только эта заметка (id)")

    def handle(self, days, limit, article, **options):
        if not stock.enabled():
            self.stderr.write("Подбор фото выключен: STOCK_PHOTOS_ENABLED=0 или нет модели ИИ")
            return
        self.stdout.write(stock.setup_summary())
        qs = Article.objects.filter(status=Article.Status.PUBLISHED, photo__isnull=True, cover_manual=False)
        if article:
            qs = qs.filter(pk=article)
        else:
            qs = qs.filter(published_at__gte=timezone.now() - timedelta(days=days))
        done = failed = 0
        for item in qs.select_related("topic", "story").order_by("-published_at")[:limit]:
            try:
                ok = stock.attach(item, say=self.stdout.write)
            except Exception as exc:  # noqa: BLE001 — одна заметка не останавливает остальные
                self.stdout.write(f"«{item.title[:60]}»: ошибка — {type(exc).__name__}: {str(exc)[:200]}")
                ok = False
            done += ok
            failed += not ok
        self.stdout.write(self.style.SUCCESS(f"Фото поставлено: {done}, не нашлось: {failed}"))
