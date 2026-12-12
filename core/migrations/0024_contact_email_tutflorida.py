"""Почта редакции на новом домене: info@tutflorida.com (ящик в Zoho, MX настроены). Старый адрес в подвале
выглядел как ошибка после переезда с florida-ru.com. Меняем только если в настройках всё ещё старый адрес."""

from django.db import migrations, models

OLD, NEW = "info@florida-ru.com", "info@tutflorida.com"


def forward(apps, schema_editor):
    apps.get_model("core", "SiteSettings").objects.filter(contact_email=OLD).update(contact_email=NEW)


def backward(apps, schema_editor):
    apps.get_model("core", "SiteSettings").objects.filter(contact_email=NEW).update(contact_email=OLD)


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0023_ask_settings"),
    ]

    operations = [
        migrations.AlterField(
            model_name="sitesettings",
            name="contact_email",
            field=models.EmailField(blank=True, default=NEW, max_length=254, verbose_name="e-mail редакции"),
        ),
        migrations.RunPython(forward, backward),
    ]
