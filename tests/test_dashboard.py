"""Сводка на главной админки: цифры, «требует внимания», кнопка запуска конвейера."""

from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from decimal import Decimal
from unittest import mock

import pytest
from django.utils import timezone

from comments.models import Comment
from core.dashboard import build_dashboard, next_scheduled_run
from news.models import Article, Topic
from pipeline.models import AICall, PipelineRun
from sources.models import WeatherAlert
from stats.models import Hit
from tests.helpers import make_source

pytestmark = pytest.mark.django_db


def make_article(title, status=Article.Status.PUBLISHED, **kw):
    return Article.objects.create(title=title, teaser="t", body="b", topic=Topic.objects.get(slug="weather"),
                                  status=status, published_at=timezone.now() if status == "published" else None, **kw)


def test_next_scheduled_run_follows_cron_in_utc():
    morning = datetime(2026, 12, 8, 10, 0, tzinfo=dt_timezone.utc)
    assert next_scheduled_run(morning).astimezone(dt_timezone.utc).hour == 10
    night = datetime(2026, 12, 8, 23, 0, tzinfo=dt_timezone.utc)
    nxt = next_scheduled_run(night).astimezone(dt_timezone.utc)
    assert (nxt.day, nxt.hour, nxt.minute) == (9, 10, 7)
    # Утренний проход всегда раньше утреннего письма подписчикам (7:00 по Флориде) — и зимой, и летом.
    for month in (1, 7):
        run = next_scheduled_run(datetime(2026, month, 15, 9, 0, tzinfo=dt_timezone.utc))
        assert run.hour < 7


def test_attention_lists_queues_and_problems():
    make_article("На проверку", status=Article.Status.REVIEW)
    source = make_source(is_active=True)
    source.is_broken = True
    source.consecutive_failures = 3
    source.save()

    data = build_dashboard()
    texts = {i["text"]: i for i in data["attention"]}
    assert texts["Заметки ждут проверки"]["n"] == 1
    assert texts["Источники сломаны (3 ошибки подряд)"]["n"] == 1
    # Запусков не было — конвейер «давно не проходил», это первое в списке.
    assert data["attention"][0]["level"] == "critical"
    assert data["pipeline"]["stale"]


def test_fresh_successful_run_is_not_stale_and_covers_runs_are_ignored():
    now = timezone.now()
    PipelineRun.objects.create(started_at=now - timedelta(hours=1), finished_at=now - timedelta(minutes=50),
                               stats={"items_new": 12, "written": 3})
    PipelineRun.objects.create(started_at=now - timedelta(minutes=5), finished_at=now, success=False,
                               stats={"task": "covers"})
    data = build_dashboard()
    assert not data["pipeline"]["stale"]
    assert [r["items_new"] for r in data["pipeline"]["runs"]] == [12]
    assert all("онвейер" not in i["text"] for i in data["attention"])


def test_numbers_and_top_articles():
    article = make_article("Ураган приближается")
    today = timezone.localdate()
    for visitor in "abc":
        Hit.objects.create(date=today, path=article.get_absolute_url(), visitor=visitor, device="mobile")
    Hit.objects.create(date=today, path="/", visitor="bot", device="desktop", is_bot=True)
    AICall.objects.create(purpose=AICall.Purpose.WRITE, model="m", cost_usd=Decimal("0.5"))

    data = build_dashboard()
    assert data["content"]["today"] == 1
    assert data["content"]["series"][-1]["n"] == 1
    assert data["traffic"]["today"]["visitors"] == 3
    assert data["traffic"]["bots_today"] == 1
    assert data["traffic"]["top"][0] == {"title": "Ураган приближается", "path": article.get_absolute_url(), "n": 3}
    assert data["budget"]["state"].spent_today == Decimal("0.5")


def test_admin_index_shows_dashboard(admin_client):
    make_article("Шторм", status=Article.Status.REVIEW)
    article = make_article("Опубликовано")
    Comment.objects.create(article=article, name="И", email="a@b.c", text="x", status=Comment.Status.HIDDEN)
    WeatherAlert.objects.create(external_id="x1", event="Hurricane Warning", event_ru="Предупреждение об урагане",
                                severity=WeatherAlert.Severity.EXTREME,
                                expires=timezone.now() + timedelta(hours=5))
    html = admin_client.get("/admin/").content.decode()
    assert "Сводка" in html and "Требует внимания" in html
    assert "Заметки ждут проверки" in html and "Комментарии скрыты по жалобам" in html
    assert "Предупреждение об урагане" in html
    assert "Все разделы админки" in html  # обычный список разделов остаётся
    assert "Запустить сейчас" in html


def test_run_pipeline_button_requires_post_and_superuser(admin_client, client, django_user_model):
    assert admin_client.get("/admin/dashboard/run-pipeline/").status_code == 405
    with mock.patch("pipeline.runner.start_pipeline") as start:
        start.return_value = PipelineRun.objects.create()
        resp = admin_client.post("/admin/dashboard/run-pipeline/")
    start.assert_called_once_with(fetch=True, write=True, source="admin")
    assert resp.status_code == 302 and f"/pipelinerun/{start.return_value.pk}/" in resp["Location"]

    staff = django_user_model.objects.create_user("editor", password="x", is_staff=True)
    client.force_login(staff)
    with mock.patch("pipeline.runner.start_pipeline") as start:
        client.post("/admin/dashboard/run-pipeline/")
    start.assert_not_called()
