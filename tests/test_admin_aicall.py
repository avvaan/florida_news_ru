"""Админка «Расходы на ИИ»: сводка за сегодня и месяц не падает на задачах, которых нет в AICall.Purpose."""
import importlib
from decimal import Decimal

import pytest

from pipeline.models import AICall

pytestmark = pytest.mark.django_db


def test_changelist_with_lenta_and_unknown_purposes(admin_client):
    AICall.objects.create(purpose="lenta_bot", model="deepseek-flash", cost_usd=Decimal("0.01"))
    AICall.objects.create(purpose="moderate_lenta", model="deepseek-flash", cost_usd=Decimal("0.002"))
    AICall.objects.create(purpose="future_task", model="x", cost_usd=Decimal("0.001"))  # забыли добавить в Purpose
    resp = admin_client.get("/admin/pipeline/aicall/")
    html = resp.content.decode()
    assert resp.status_code == 200
    assert "ИИ-авторы ленты" in html and "проверка постов ленты" in html and "future_task" in html


@pytest.mark.parametrize("module", ["lenta.bots", "lenta.moderation", "comments.moderation", "events.moderation",
                                    "classifieds.moderation"])
def test_every_purpose_constant_is_known(module):
    assert importlib.import_module(module).PURPOSE in AICall.Purpose.values
