from django.core.management.base import BaseCommand, CommandError

from cinema import runs
from cinema.collector import MAX_CINEMAS_PER_RUN, resolve_cities, run, spent_today


class Command(BaseCommand):
    help = ("«Что посмотреть»: сверить репертуар кинотеатров, собрать описания и факты о новых фильмах, "
            "найти новые кинотеатры. Cron запускает раз в день утром; вручную — кнопкой в админке "
            "(«Кинотеатры» → «Сверить все сейчас»), действием для выбранных или POST /api/v1/cinema/collect/.")

    def add_arguments(self, parser):
        parser.add_argument("--no-check", action="store_true", help="Не сверять репертуар")
        parser.add_argument("--no-enrich", action="store_true", help="Не собирать описания фильмов")
        parser.add_argument("--no-search", action="store_true", help="Не искать новые кинотеатры")
        parser.add_argument("--limit", type=int, default=MAX_CINEMAS_PER_RUN, help="Сколько кинотеатров за проход")
        parser.add_argument("--cinema", type=int, nargs="+", default=[],
                            help="id кинотеатров: сверить только их, даже если сегодня уже сверяли")
        parser.add_argument("--discover", nargs="+", default=[],
                            help="Искать кинотеатры в этих городах (slug) или частях штата (yug, tsentr, zapad, sever)")
        parser.add_argument("--mode", choices=["all", "major"], default="all",
                            help="С --discover: все кинотеатры или только крупные")
        parser.add_argument("--recheck-media", action="store_true",
                            help="Заново искать постеры всем фильмам в прокате без постера")
        parser.add_argument("--by", default="cron", help="Кто запустил (для журнала)")
        parser.add_argument("--locked", action="store_true", help="Замок уже взят запустившим (runs.start)")

    def handle(self, *args, no_check=False, no_enrich=False, no_search=False, limit=MAX_CINEMAS_PER_RUN,
               cinema=(), discover=(), mode="all", recheck_media=False, by="cron", locked=False, **options):
        started = runs.now_iso()

        try:
            cities = resolve_cities(discover) if discover else None
        except ValueError as exc:
            if locked:
                runs.release()
            raise CommandError(str(exc)) from exc
        if not locked and not runs.acquire({"started_at": started, "by": by, "cinemas": list(cinema),
                                            "search": not no_search and not cinema}):
            busy = runs.running() or {}
            self.stdout.write(f"Бот уже работает (запуск {busy.get('started_at', '?')}, {busy.get('by', '?')}) — "
                              "этот проход пропущен.")
            return
        lines = []

        def say(line):
            lines.append(line)
            self.stdout.write(line)

        try:
            report = run(check=not no_check, enrich=not no_enrich, search=not no_search and not cinema,
                         limit=limit, say=say, only=list(cinema) or None, discover_cities=cities,
                         discover_mode=mode, recheck_media=recheck_media)
            for c in report.from_search:
                say(f"~ {c.name}: репертуар по данным поиска (с сайта не прочитали)")
            for c in report.failed:
                say(f"! {c.name}: репертуар не нашли")
            for film in report.new_films:
                say(f"+ фильм: {film.original_title}")
            for film in report.enriched:
                mark = "опубликован" if film in report.published else film.get_status_display()
                say(f"  описание: {film.title} — {mark}")
            for film in report.posters:
                say(f"  постер: {film.title}")
            for film in report.trailers_dropped:
                say(f"  трейлер не найден на YouTube, ссылка убрана: {film.title}")
            for c in report.new_cinemas:
                say(f"+ кинотеатр: {c.name} ({c.city}) — черновик")
            for note in report.notes:
                say(f"  {note}")
            summary = f"{report.summary()}; потрачено сегодня: ${spent_today():.4f}"
            runs.save_last({"started_at": started, "finished_at": runs.now_iso(), "by": by,
                            "cinemas": list(cinema), "success": True, "summary": summary, "log": lines[-200:]})
            self.stdout.write(self.style.SUCCESS(summary))
        except Exception as exc:
            runs.save_last({"started_at": started, "finished_at": runs.now_iso(), "by": by, "cinemas": list(cinema),
                            "success": False, "summary": f"сбой: {exc}"[:500], "log": lines[-200:]})
            raise
        finally:
            runs.release()
