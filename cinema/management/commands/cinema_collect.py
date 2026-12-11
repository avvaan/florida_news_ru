from django.core.management.base import BaseCommand

from cinema.collector import MAX_CINEMAS_PER_RUN, run, spent_today


class Command(BaseCommand):
    help = ("«Что посмотреть»: сверить репертуар кинотеатров, собрать описания и факты о новых фильмах, "
            "найти новые кинотеатры. Запускать раз в день утром.")

    def add_arguments(self, parser):
        parser.add_argument("--no-check", action="store_true", help="Не сверять репертуар")
        parser.add_argument("--no-enrich", action="store_true", help="Не собирать описания фильмов")
        parser.add_argument("--no-search", action="store_true", help="Не искать новые кинотеатры")
        parser.add_argument("--limit", type=int, default=MAX_CINEMAS_PER_RUN, help="Сколько кинотеатров за проход")

    def handle(self, *args, no_check=False, no_enrich=False, no_search=False, limit=MAX_CINEMAS_PER_RUN, **options):
        report = run(check=not no_check, enrich=not no_enrich, search=not no_search, limit=limit,
                     say=self.stdout.write)
        for cinema in report.from_search:
            self.stdout.write(f"~ {cinema.name}: репертуар по данным поиска (с сайта не прочитали)")
        for cinema in report.failed:
            self.stdout.write(f"! {cinema.name}: репертуар не нашли")
        for film in report.new_films:
            self.stdout.write(f"+ фильм: {film.original_title}")
        for film in report.enriched:
            mark = "опубликован" if film in report.published else film.get_status_display()
            self.stdout.write(f"  описание: {film.title} — {mark}")
        for cinema in report.new_cinemas:
            self.stdout.write(f"+ кинотеатр: {cinema.name} ({cinema.city}) — черновик")
        for note in report.notes:
            self.stdout.write(f"  {note}")
        self.stdout.write(self.style.SUCCESS(f"{report.summary()}; потрачено сегодня: ${spent_today():.4f}"))
