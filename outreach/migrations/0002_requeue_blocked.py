"""16.12.2026 Zoho закрыл отправку с ящика, и четыре бизнеса записались как «адрес не принят». Возвращаем в очередь."""

from django.db import migrations


def requeue(apps, schema_editor):
    apps.get_model("outreach", "OutreachEmail").objects.filter(status="failed", error__contains="5.4.6").delete()


class Migration(migrations.Migration):
    dependencies = [("outreach", "0001_initial")]
    operations = [migrations.RunPython(requeue, migrations.RunPython.noop)]
