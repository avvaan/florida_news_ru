"""Тема для вопросов священнику и подписи кнопок «Задать вопрос» на главной."""

import hashlib

from django.db import migrations

NEW = ("vera", "Вера и церковь", "Крещение, венчание, исповедь, посты, семья: вопросы священнику.",
       "Віра і церква", "Хрещення, вінчання, сповідь, пости, родина: запитання священнику.")
WHOM = {
    "vera": ("священнику", "священнику"),
    "immigraciya": ("иммиграционному адвокату", "імміграційному адвокату"),
    "strahovanie": ("специалисту по страховке", "фахівцю зі страхування"),
    "nalogi": ("бухгалтеру по налогам", "бухгалтеру з податків"),
    "nedvizhimost": ("риелтору", "рієлтору"),
    "ipoteka": ("специалисту по ипотеке", "фахівцю з іпотеки"),
}


def digest(*parts):
    return hashlib.sha1("\x00".join(parts).encode()).hexdigest()[:16]


def fill(apps, schema_editor):
    Topic = apps.get_model("experts", "Topic")
    slug, name, description, name_uk, description_uk = NEW
    Topic.objects.filter(slug="immigraciya", order=0).update(order=5)  # священник — первая кнопка
    Topic.objects.get_or_create(slug=slug, defaults={
        "name": name, "description": description, "name_uk": name_uk, "description_uk": description_uk,
        "order": 0, "uk_hash": digest(name, description)})
    for topic in Topic.objects.all():
        translated = topic.uk_hash == digest(topic.name, topic.description)  # хеш по полям до этой миграции
        topic.ask_whom, topic.ask_whom_uk = WHOM.get(topic.slug, ("", ""))
        if translated:  # перевод есть и для новой подписи: ИИ его не переделывает
            topic.uk_hash = digest(topic.name, topic.description, topic.ask_whom)
        topic.save()


class Migration(migrations.Migration):
    dependencies = [("experts", "0003_topic_ask_whom")]

    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
