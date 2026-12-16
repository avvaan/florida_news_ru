from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.models import SiteSettings
from news.models import Region
from newsletter import digest, mailer, resend
from newsletter.models import Subscriber


class Command(BaseCommand):
    help = ("Утренний дайджест подписчикам. По расписанию запускается дважды (11:00 и 12:00 UTC) с --at-hour 7: "
            "выпуск уходит в тот запуск, который пришёлся на 7 утра по времени Флориды, зимой и летом.")

    def add_arguments(self, parser):
        parser.add_argument("--at-hour", type=int, help="Отправлять, только если сейчас этот час по времени сайта")
        parser.add_argument("--dry-run", action="store_true", help="Ничего не отправлять, только показать итог")
        parser.add_argument("--force", action="store_true", help="Отправить, даже если заметок за сутки мало")
        parser.add_argument("--to", help="Проверочное письмо на один адрес (в базу не попадает)")
        parser.add_argument("--region", help="Город для проверочного письма: miami, orlando, tampa, jacksonville")

    def handle(self, *args, **opts):
        now = timezone.localtime()
        if opts["at_hour"] is not None and now.hour != opts["at_hour"]:
            self.stdout.write(f"Сейчас {now:%H:%M} по времени сайта, выпуск выходит в {opts['at_hour']}:00 — пропускаю")
            return
        if opts["to"]:
            return self.send_test(opts["to"], opts["region"])
        outcome = mailer.send_digest(dry_run=opts["dry_run"], force=opts["force"], say=self.stdout.write)
        if outcome.failed:
            raise CommandError(f"Не все письма приняты: {outcome}")

    def send_test(self, email: str, region_slug: str | None):
        if reason := resend.not_ready_reason():
            raise CommandError(f"Письма не отправляются: {reason}")
        region = Region.objects.filter(slug=region_slug, is_statewide=False).first() if region_slug else None
        if region_slug and not region:
            raise CommandError(f"Нет города «{region_slug}»")
        conf = SiteSettings.load()
        issue = digest.build(region, digest.collect())
        html, text = mailer.render_digest(issue, conf)
        # Подписчик не сохраняется: ссылки «настройки» и «отписаться» в проверочном письме никуда не ведут.
        sample = Subscriber(email=email, region=region)
        _, outcome = mailer.deliver([mailer.message_for(sample, f"[Проверка] {issue.subject}", html, text, conf)])
        self.stdout.write(f"Проверочное письмо на {email}: {outcome}")
        if outcome.failed:
            raise CommandError(outcome.note)
