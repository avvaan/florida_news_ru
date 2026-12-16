from django.core.management.base import BaseCommand

from outreach import mailer


class Command(BaseCommand):
    help = ("Рассылка-приглашение бизнесам из справочника: до «писем в день» из настроек, каждому один раз. "
            "Сама ищет e-mail на сайтах бизнесов, если очереди не хватает. Ставится в расписание раз в день.")

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Показать, кому ушли бы письма, без отправки")
        parser.add_argument("--force", action="store_true", help="Отправить, даже если рассылка выключена")

    def handle(self, *args, **opts):
        result = mailer.run(dry_run=opts["dry_run"], force=opts["force"], pause=mailer.PAUSE)
        for note in result.notes:
            self.stdout.write(note)
        self.stdout.write(self.style.SUCCESS(
            f"Отправлено: {result.sent}, адрес не принят: {result.failed}; "
            f"проверено сайтов: {result.looked_up}, найдено e-mail: {result.emails_found}"))
