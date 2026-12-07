"""Таблица общего кэша django_cache (settings.CACHES): лимиты и счётчики, одинаковые для всех процессов сайта.

То же, что команда createcachetable; повторный запуск ничего не меняет — таблица уже есть.
"""
from django.conf import settings
from django.core.management import call_command
from django.db import migrations


def create_cache_table(apps, schema_editor):
    call_command("createcachetable", database=schema_editor.connection.alias, verbosity=0)


def drop_cache_table(apps, schema_editor):
    for conf in settings.CACHES.values():
        if conf["BACKEND"].endswith("DatabaseCache"):
            schema_editor.execute(f"DROP TABLE IF EXISTS {schema_editor.quote_name(conf['LOCATION'])}")


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0020_featured_article"),
    ]

    operations = [
        migrations.RunPython(create_cache_table, drop_cache_table),
    ]
