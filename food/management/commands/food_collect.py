from decimal import Decimal

from django.core.management.base import BaseCommand

from food.collector import run, spent_by


class Command(BaseCommand):
    help = ("Собрать рестораны для «Где поесть»: поиск по городам Флориды и поводам, сверка с сайтом каждого ресторана; "
            "подтверждённые на своём сайте публикуются сразу с пометкой «Сверено с сайтом ресторана».")

    def add_arguments(self, parser):
        parser.add_argument("--cities", nargs="*", help="slug городов (по умолчанию — все)")
        parser.add_argument("--budget", type=Decimal, default=Decimal("6"), help="Потолок расходов на запуск, $")
        parser.add_argument("--workers", type=int, default=6, help="Сколько сайтов проверять параллельно")
        parser.add_argument("--limit", type=int, help="Не больше стольких кандидатов на сверку")

    def handle(self, *args, cities=None, budget=Decimal("6"), workers=6, limit=None, **options):
        report = run(cities=cities, budget=budget, workers=workers, limit=limit, say=self.stdout.write)
        reasons = {}
        for _name, reason in report.rejected:
            key = reason.split(":")[0]
            reasons[key] = reasons.get(key, 0) + 1
        for item in report.published[:400]:
            self.stdout.write(f"+ {item.name} ({item.city}) — {item.get_cuisine_display() or 'кухня не указана'}")
        self.stdout.write("отклонено по причинам: " + ", ".join(f"{k}: {v}" for k, v in sorted(reasons.items(), key=lambda kv: -kv[1])))
        for note in report.notes[:20]:
            self.stdout.write(f"  {note}")
        self.stdout.write(self.style.SUCCESS(f"{report.summary()}; потрачено сегодня на сбор: ${spent_by():.4f}"))
