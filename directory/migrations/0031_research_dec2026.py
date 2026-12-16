from django.db import migrations

from directory import seed


class Migration(migrations.Migration):

    dependencies = [
        ("directory", "0030_doctor_descriptions_2"),
    ]

    operations = [
        migrations.RunPython(seed.import_research_dec2026, migrations.RunPython.noop),
    ]
