"""E-mail бизнесов из файла редакции: [{"name": "<название записи>", "email": "..."}].

Почта на сайте не показывается (нужна рассылке-приглашению), а репозиторий открытый — поэтому файл
не лежит в git, а загружается на сервере: `manage.py import_listing_emails - < emails.json`.
Уже заполненный e-mail не трогаем без --force.
"""

import json
import sys

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand
from django.core.validators import validate_email

from directory.models import Listing


class Command(BaseCommand):
    help = "Дописывает e-mail записям справочника по точному названию (файл JSON или - для stdin)"

    def add_arguments(self, parser):
        parser.add_argument("path", help="JSON-файл или - (stdin)")
        parser.add_argument("--force", action="store_true", help="перезаписать уже заполненный e-mail")

    def handle(self, path, force=False, **options):
        rows = json.load(sys.stdin if path == "-" else open(path, encoding="utf-8"))
        set_count = kept = missing = bad = 0
        for row in rows:
            email = (row.get("email") or "").strip().lower()
            try:
                validate_email(email)
            except ValidationError:
                bad += 1
                continue
            items = Listing.objects.filter(name=row.get("name", ""))
            if not items.exists():
                missing += 1
                continue
            if not force:
                kept += items.exclude(email="").count()
                items = items.filter(email="")
            set_count += items.update(email=email)
        self.stdout.write(f"e-mail записан: {set_count}, уже был: {kept}, записи не найдены: {missing}, "
                          f"неверный адрес: {bad}")
