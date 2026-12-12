"""Письмо раз в неделю всем подтверждённым подписчикам (cron на mimi — по понедельникам утром).

    python manage.py send_digest              # отправить тем, кому пора
    python manage.py send_digest --dry-run    # только показать, кому ушло бы
    python manage.py send_digest --to a@b.c   # пробный выпуск на один адрес
"""

from django.core.management.base import BaseCommand

from newsletter.mailer import send_weekly


class Command(BaseCommand):
    help = "Еженедельный выпуск рассылки"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--to", default="")

    def handle(self, *args, dry_run=False, to="", **options):
        result = send_weekly(dry_run=dry_run, only=to)
        for note in result.notes:
            self.stdout.write(note)
        self.stdout.write(f"отправлено {result.sent}, ошибок {result.failed}")
