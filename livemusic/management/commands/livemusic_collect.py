from django.core.management.base import BaseCommand

from livemusic.collector import MAX_CHECKS_PER_RUN, run, spent_today


class Command(BaseCommand):
    help = ("Бот «Живой музыки» (раз в день утром): сверяет расписания с сайтами заведений и ищет новые места "
            "через Perplexity. Совпавшее — «сверено с сайтом», остальное — в очередь «Проверки бота» в админке; "
            "новые места — черновики.")

    def add_arguments(self, parser):
        parser.add_argument("--no-check", action="store_true", help="Не сверять известные заведения")
        parser.add_argument("--no-search", action="store_true", help="Не искать новые места")
        parser.add_argument("--limit", type=int, default=MAX_CHECKS_PER_RUN, help="Сколько заведений сверить за проход")

    def handle(self, *args, no_check=False, no_search=False, limit=MAX_CHECKS_PER_RUN, **options):
        report = run(check=not no_check, search=not no_search, limit=limit, say=self.stdout.write)
        for venue in report.changed:
            self.stdout.write(f"~ {venue.name}: на сайте другое расписание — в очереди редакции")
        for venue in report.no_info:
            self.stdout.write(f"? {venue.name}: расписания музыки на странице не нашли")
        for venue in report.failed:
            self.stdout.write(f"! {venue.name}: страница не прочиталась")
        for venue in report.manual:
            self.stdout.write(f"· {venue.name}: только соцсети — сверить вручную")
        for venue in report.created:
            self.stdout.write(f"+ {venue.name} ({venue.city}) — новый черновик")
        for note in report.notes:
            self.stdout.write(f"  {note}")
        self.stdout.write(self.style.SUCCESS(f"{report.summary()}; потрачено сегодня: ${spent_today():.4f}"))
