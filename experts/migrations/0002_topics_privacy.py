"""Темы раздела (с украинским переводом) и абзац о вопросах специалистам в политике конфиденциальности."""

import hashlib

from django.db import migrations

from core import seed

TOPICS = [
    ("immigraciya", "Иммиграция", "Визы, статус, грин-карта, убежище, гражданство: вопросы иммиграционному адвокату.",
     "Імміграція", "Візи, статус, грін-карта, притулок, громадянство: запитання імміграційному адвокату."),
    ("yuridicheskie-voprosy", "Юридические вопросы",
     "Аварии, споры с хозяином жилья, работа, семья, договоры: вопросы адвокатам во Флориде.",
     "Юридичні питання", "Аварії, суперечки з господарем житла, робота, сім’я, договори: запитання адвокатам у Флориді."),
    ("strahovanie", "Страхование", "Медицинская страховка, автомобиль, дом, жизнь: что покрывает полис и как выбрать.",
     "Страхування", "Медична страховка, автомобіль, дім, життя: що покриває поліс і як обрати."),
    ("nalogi", "Налоги и бухгалтерия", "Декларации, IRS, LLC, самозанятость и отчётность: вопросы бухгалтеру.",
     "Податки й бухгалтерія", "Декларації, IRS, LLC, самозайнятість і звітність: запитання бухгалтеру."),
    ("nedvizhimost", "Недвижимость", "Покупка, продажа и аренда жилья во Флориде: вопросы риелтору.",
     "Нерухомість", "Купівля, продаж і оренда житла у Флориді: запитання рієлтору."),
    ("ipoteka", "Ипотека и кредиты", "Ипотека, кредитная история, первый взнос, рефинансирование.",
     "Іпотека й кредити", "Іпотека, кредитна історія, перший внесок, рефінансування."),
]


def add_topics(apps, schema_editor):
    Topic = apps.get_model("experts", "Topic")
    for n, (slug, name, description, name_uk, description_uk) in enumerate(TOPICS):
        # тот же хеш, что Translatable.source_hash(): перевод уже есть, ИИ его не переделывает
        uk_hash = hashlib.sha1(f"{name}\x00{description}".encode()).hexdigest()[:16]
        Topic.objects.get_or_create(slug=slug, defaults={
            "name": name, "description": description, "name_uk": name_uk, "description_uk": description_uk,
            "uk_hash": uk_hash, "order": n * 10})


def add_privacy(apps, schema_editor):
    Page = apps.get_model("core", "Page")
    page = Page.objects.filter(slug="privacy").first()
    if not page or "в разделе «Эксперты»" in page.body:
        return
    body = next(body for slug, _, _, body in seed.PAGES if slug == "privacy")
    paragraph = next(p for p in body.split("\n\n") if p.startswith("Если вы задаёте вопрос специалисту"))
    parts = page.body.replace("\r\n", "\n").split("\n\n")
    at = next((i for i, p in enumerate(parts) if p.startswith("По вопросам, связанным с данными")), len(parts))
    parts.insert(at, paragraph)
    page.body = "\n\n".join(parts)
    page.save(update_fields=["body"])


class Migration(migrations.Migration):
    dependencies = [("experts", "0001_initial"), ("immigration", "0002_privacy")]

    operations = [migrations.RunPython(add_topics, migrations.RunPython.noop),
                  migrations.RunPython(add_privacy, migrations.RunPython.noop)]
