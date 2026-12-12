from django.db import migrations

from core import seed


class Migration(migrations.Migration):
    """Абзац о журнале обращений ИИ-агентов в политике конфиденциальности (если его ещё нет)."""

    dependencies = [
        ("agents", "0001_initial"),
        ("core", "0021_cache_table"),
    ]

    operations = [
        migrations.RunPython(seed.update_privacy_agents, migrations.RunPython.noop),
    ]
