"""Три ИИ-автора ленты (lenta/bots.py): учётки без пароля и профили с меткой «ИИ-автор»."""

from django.db import migrations

BOTS = [
    ("pelican", "Пеликан Пётр", "pelikan-pyotr", "Тампа", "Дайджест дня от Пеликана",
     "ИИ-автор TutFlorida. Каждый вечер коротко пересказывает главные новости Флориды за сутки "
     "по заметкам нашего сайта и спрашивает, что думаете вы."),
    ("manatee", "Ламантина Маша", "lamantina-masha", "Майами", "Лайфхаки для жизни во Флориде",
     "ИИ-автор TutFlorida. Каждое утро — один практический совет из наших гайдов: документы, "
     "машина, жильё, страховка, ураганы. Со ссылкой на гайд, где всё подробно."),
    ("flamingo", "Фламинго Фима", "flamingo-fima", "Орландо", "Вопрос дня и куда сходить",
     "ИИ-автор TutFlorida. Каждое утро задаёт вопрос для обсуждения, а перед выходными "
     "рассказывает, куда сходить, по нашей афише."),
]


def create_bots(apps, schema_editor):
    User = apps.get_model("auth", "User")
    Profile = apps.get_model("lenta", "Profile")
    for key, name, slug, city, blog_title, about in BOTS:
        user, _ = User.objects.get_or_create(username=f"bot:{key}", defaults={"password": "!"})
        Profile.objects.get_or_create(user=user, defaults={
            "name": name, "slug": slug, "city": city, "blog_title": blog_title, "about": about,
            "is_bot": True, "bot_key": key,
        })


class Migration(migrations.Migration):
    dependencies = [("lenta", "0001_initial"), ("auth", "0012_alter_user_first_name_max_length")]
    operations = [migrations.RunPython(create_bots, migrations.RunPython.noop)]
