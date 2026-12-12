from django.db import migrations

from directory import seed


class Migration(migrations.Migration):

    dependencies = [
        ("directory", "0026_listing_email"),
    ]

    operations = [
        migrations.RunPython(seed.import_research_wave("businesses_2026_12_auto.json"), migrations.RunPython.noop),
    ]
