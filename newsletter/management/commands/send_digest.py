"""Рассылка подписчикам (cron на mimi, см. deploy/crontab.example).

Каждое утро в 7:00 по времени Флориды — утренний выпуск тем, кто подписан на ежедневное письмо; по понедельникам
заодно недельный выпуск тем, кто подписан раз в неделю. Часовой пояс mimi — UTC, а 7 утра во Флориде — это
11:00 UTC летом и 12:00 UTC зимой, поэтому cron запускает команду в оба часа с --at-hour 7: письма уходят
в тот запуск, который пришёлся на 7 утра.

    python manage.py send_digest                    # отправить тем, кому пора
    python manage.py send_digest --at-hour 7        # то же, но только если во Флориде сейчас 7 утра
    python manage.py send_digest --dry-run          # только показать, кому ушло бы
    python manage.py send_digest --to a@b.c         # пробный утренний выпуск на один адрес
    python manage.py send_digest --to a@b.c --region miami --weekly   # пробный недельный, с блоком «Ваш город»
"""

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from news.models import Region
from newsletter.mailer import send_issue
from newsletter.models import Mailing


def florida_now():
    """Текущее время по часам Флориды (TIME_ZONE сайта)."""
    return timezone.localtime()


class Command(BaseCommand):
    help = "Утренний выпуск рассылки (и недельный — по понедельникам)"

    def add_arguments(self, parser):
        parser.add_argument("--at-hour", type=int, help="Отправлять, только если сейчас этот час по времени Флориды")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--force", action="store_true", help="Отправить, даже если заметок за сутки мало")
        parser.add_argument("--to", default="", help="Пробный выпуск на один адрес")
        parser.add_argument("--region", default="", help="Город для пробного выпуска: miami, orlando, tampa…")
        parser.add_argument("--weekly", action="store_true", help="Недельный выпуск (в расписании — сам по понедельникам)")

    def handle(self, *args, at_hour=None, dry_run=False, force=False, to="", region="", weekly=False, **options):
        now = florida_now()
        if at_hour is not None and now.hour != at_hour:
            self.stdout.write(f"Во Флориде сейчас {now:%H:%M}, выпуск выходит в {at_hour}:00 — пропускаю")
            return
        city = Region.objects.filter(slug=region, is_statewide=False).first() if region else None
        if region and not city:
            raise CommandError(f"Нет города «{region}»")
        kinds = [Mailing.Kind.WEEKLY if weekly else Mailing.Kind.DAILY]
        if not to and not weekly and now.weekday() == 0:
            kinds.append(Mailing.Kind.WEEKLY)
        for kind in kinds:
            result = send_issue(kind, dry_run=dry_run, only=to, region=city, force=force)
            for note in result.notes:
                self.stdout.write(note)
            self.stdout.write(f"{Mailing.Kind(kind).label}: отправлено {result.sent}, ошибок {result.failed}")
