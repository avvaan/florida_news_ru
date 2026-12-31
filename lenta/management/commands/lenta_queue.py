from django.core.management.base import BaseCommand, CommandError

from lenta.models import Profile
from lenta.queue import PUBLISH_HOUR, publish_due


class Command(BaseCommand):
    help = (f"Очередь блогов: у каждого блога с очередью выходит следующая запись — одна в сутки, с {PUBLISH_HOUR}:00 "
            "по Флориде. Запускается из cron раз в час; когда публиковать нечего, ничего не печатает.")

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true",
                            help="Опубликовать сейчас: не ждать вечера и не смотреть, выходила ли запись сегодня")
        parser.add_argument("--blog", metavar="slug", help="Только этот блог (адрес блога, например egor)")

    def handle(self, *args, **opts):
        if opts["blog"] and not Profile.objects.filter(slug=opts["blog"]).exists():
            raise CommandError(f"Нет блога с адресом «{opts['blog']}»")
        publish_due(force=opts["force"], only=opts["blog"], say=self.stdout.write)
