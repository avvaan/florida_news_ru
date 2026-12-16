from django.db import migrations

from core import seed


class Migration(migrations.Migration):

    dependencies = [
        ("newsletter", "0001_initial"),
        ("core", "0014_newsletter"),
        ("comments", "0002_privacy_comments"),
    ]

    operations = [migrations.RunPython(seed.update_privacy_newsletter, migrations.RunPython.noop)]
