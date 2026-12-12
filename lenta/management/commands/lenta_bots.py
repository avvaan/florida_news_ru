from django.core.management.base import BaseCommand

from lenta.bots import BOTS, run_bots


class Command(BaseCommand):
    help = "ИИ-авторы ленты: каждый пишет один пост в сутки (обычно запускается из run_pipeline)."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="Писать, даже если сегодня уже писал или рано")
        parser.add_argument("--bot", choices=[b.key for b in BOTS], help="Только этот бот")

    def handle(self, *args, **opts):
        n = run_bots(self.stdout.write, force=opts["force"], only=opts["bot"])
        self.stdout.write(self.style.SUCCESS(f"Опубликовано постов: {n}"))
