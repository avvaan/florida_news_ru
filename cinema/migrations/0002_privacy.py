"""Абзац о форме «Добавить кинотеатр» в политике конфиденциальности (как у «Живой музыки» и «Где поесть»)."""

from django.db import migrations

PRIVACY_CINEMA = """Если вы добавляете кинотеатр в раздел «Что посмотреть», мы храним ваше имя и e-mail, чтобы \
уточнить данные; на сайте они не публикуются. Заявку проверяет редакция и только после этого публикует. Если вы \
сообщаете об ошибке в карточке фильма или кинотеатра, контакт указывать не обязательно. Для защиты от спама мы \
храним не IP-адрес, а обезличенный код. Кнопка «Рядом со мной» и карта в этом разделе работают так же, как в \
«Живой музыке»: местоположение не покидает браузер, карта загружается с OpenStreetMap только по нажатию."""

PRIVACY_ANCHOR = "По вопросам, связанным с данными"


def add(apps, schema_editor):
    Page = apps.get_model("core", "Page")
    page = Page.objects.filter(slug="privacy").first()
    if page and "«Что посмотреть»" not in page.body:
        paragraphs = page.body.replace("\r\n", "\n").split("\n\n")
        at = next((i for i, p in enumerate(paragraphs) if p.startswith(PRIVACY_ANCHOR)), len(paragraphs))
        paragraphs.insert(at, PRIVACY_CINEMA)
        page.body = "\n\n".join(paragraphs)
        page.save(update_fields=["body"])


class Migration(migrations.Migration):
    dependencies = [("cinema", "0001_initial"), ("core", "0020_featured_article")]

    operations = [migrations.RunPython(add, migrations.RunPython.noop)]
