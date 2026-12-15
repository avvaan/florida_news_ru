"""Политика конфиденциальности: карта в разделе «Живая музыка» грузится с OpenStreetMap только по кнопке."""

from django.db import migrations

OLD = "отсортировать список: координаты на сервер не отправляются и нигде не сохраняются."
NEW = (OLD + " Карта на странице раздела загружается с OpenStreetMap, только если вы нажали «Показать на карте»; "
       "точка «Вы здесь» на ней тоже рисуется только в вашем браузере.")


def add_map(apps, schema_editor):
    Page = apps.get_model("core", "Page")
    page = Page.objects.filter(slug="privacy").first()
    if page and OLD in page.body and "«Показать на карте»; точка" not in page.body:
        page.body = page.body.replace(OLD, NEW)
        page.save(update_fields=["body"])


class Migration(migrations.Migration):
    dependencies = [("livemusic", "0004_all_florida"), ("core", "0020_featured_article")]

    operations = [migrations.RunPython(add_map, migrations.RunPython.noop)]
