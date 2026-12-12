from django.db import migrations

from directory import seed


class Migration(migrations.Migration):
    """Развёрнутые описания врачей, вторая партия (декабрь 2026): русский язык подтверждён на официальных страницах."""

    dependencies = [
        ("directory", "0029_doctor_descriptions"),
    ]

    operations = [
        migrations.RunPython(seed.import_research_wave("businesses_2026_12_vrachi_opisaniya_2.json"),
                             migrations.RunPython.noop),
    ]
