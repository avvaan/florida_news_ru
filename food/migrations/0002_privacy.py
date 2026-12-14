"""Абзац о форме «Добавить ресторан» в политике конфиденциальности (как у «Детям» и «Живой музыки»)."""

from django.db import migrations

PRIVACY_FOOD = """Если вы добавляете ресторан в раздел «Где поесть», мы храним ваше имя и e-mail, чтобы уточнить \
данные; на сайте они не публикуются. Заявку проверяет редакция и только после этого публикует. Если вы сообщаете \
об ошибке в карточке ресторана, контакт указывать не обязательно. Для защиты от спама мы храним не IP-адрес, а \
обезличенный код. Кнопка «Рядом со мной» и карта в этом разделе работают так же, как в «Живой музыке»: \
местоположение не покидает браузер, карта загружается с OpenStreetMap только по нажатию."""

PRIVACY_ANCHOR = "По вопросам, связанным с данными"


def add(apps, schema_editor):
    Page = apps.get_model("core", "Page")
    page = Page.objects.filter(slug="privacy").first()
    if page and "«Где поесть»" not in page.body:
        paragraphs = page.body.replace("\r\n", "\n").split("\n\n")
        at = next((i for i, p in enumerate(paragraphs) if p.startswith(PRIVACY_ANCHOR)), len(paragraphs))
        paragraphs.insert(at, PRIVACY_FOOD)
        page.body = "\n\n".join(paragraphs)
        page.save(update_fields=["body"])


class Migration(migrations.Migration):
    dependencies = [("food", "0001_initial"), ("core", "0020_featured_article")]

    operations = [migrations.RunPython(add, migrations.RunPython.noop)]
