from django.db import migrations

from directory import seed


class Migration(migrations.Migration):

    dependencies = [
        ("directory", "0027_auto_repair_florida"),
    ]

    operations = [
        migrations.RunPython(seed.import_research_wave("businesses_2026_12_auto_fix.json"), migrations.RunPython.noop),
    ]
