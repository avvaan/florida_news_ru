from django.core.management.base import BaseCommand

from directory.models import Category, Listing
from outreach import finder, mailer


class Command(BaseCommand):
    help = "Найти e-mail на сайтах бизнесов из справочника (главная и страница контактов)."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--again", action="store_true", help="Проверить и те сайты, где уже искали и не нашли")

    def handle(self, *args, **opts):
        qs = mailer.needs_lookup()
        if opts["again"]:
            qs = (Listing.objects.filter(is_active=True, category__kind=Category.Kind.BUSINESS, email="")
                  .exclude(url="").order_by("pk"))
        batch = list(qs[: opts["limit"]])
        found = finder.fill_emails(batch)
        self.stdout.write(self.style.SUCCESS(f"Проверено сайтов: {len(batch)}, найдено e-mail: {found}"))
