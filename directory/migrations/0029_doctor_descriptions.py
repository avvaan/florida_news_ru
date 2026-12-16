from django.db import migrations

from directory import seed


class Migration(migrations.Migration):
    """Развёрнутые описания врачей, которых уже ищут в Google (первая партия, декабрь 2026)."""

    dependencies = [
        ("directory", "0028_auto_repair_fix"),
    ]

    operations = [
        migrations.RunPython(seed.import_research_wave("businesses_2026_12_vrachi_opisaniya.json"),
                             migrations.RunPython.noop),
    ]
