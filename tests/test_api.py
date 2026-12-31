from unittest import mock

import pytest
from django.contrib.auth.models import User
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from core.models import Page, SiteSettings
from news.models import Article
from pipeline.models import AICall, PipelineRun
from sources.models import Source

pytestmark = pytest.mark.django_db


@pytest.fixture
def api():
    staff = User.objects.create_user("editor", password="x", is_staff=True)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=staff).key}")
    return client


@pytest.fixture
def article():
    return Article.objects.create(title="Тест", teaser="Анонс", body="Текст", status=Article.Status.REVIEW)


def test_requires_staff_token():
    anon = APIClient()
    assert anon.get("/api/v1/articles/").status_code == 401
    user = User.objects.create_user("reader", password="x")
    anon.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=user).key}")
    assert anon.get("/api/v1/articles/").status_code == 403
    assert anon.get("/api/docs/").status_code == 403


def test_list_and_filter_articles(api, article):
    Article.objects.create(title="Другая", teaser="t", body="b", status=Article.Status.PUBLISHED,
                           published_at=timezone.now())
    data = api.get("/api/v1/articles/?status=review").json()
    assert data["count"] == 1 and data["results"][0]["title"] == "Тест"
    assert api.get("/api/v1/articles/?q=Друг").json()["count"] == 1


def test_create_article_with_sources_tags_and_cover(api):
    resp = api.post("/api/v1/articles/", {
        "title": "Ураган приближается к Тампе", "teaser": "Эвакуация зоны A", "body": "Текст.\n\nЕщё абзац.",
        "region": "tampa", "topic": "weather", "is_urgent": True, "tags": ["ураган", "Тампа"],
        "sources": [{"name": "NHC", "url": "https://www.nhc.noaa.gov/", "title": "Advisory"}],
        "cover_image": "covers/hurricane-photo-1", "status": "published",
    }, format="json")
    assert resp.status_code == 201, resp.json()
    data = resp.json()
    assert data["slug"].startswith("uragan-priblizhaetsya")
    assert sorted(data["tags"]) == ["Тампа", "ураган"] and data["sources"][0]["name"] == "NHC"
    assert data["cover_url"].endswith(".webp") and "hurricane-photo-1" in data["cover_url"]
    assert data["published_at"] is not None


def test_ukrainian_text_from_api_is_kept_until_russian_changes(api, client):
    from core import translation

    resp = api.post("/api/v1/articles/", {
        "title": "Дорога из Майами в Орландо", "teaser": "Анонс", "body": "Текст по-русски.",
        "title_uk": "Дорога з Маямі до Орландо", "teaser_uk": "Анонс укр.", "body_uk": "Текст українською.",
        "status": "published",
    }, format="json")
    assert resp.status_code == 201, resp.json()
    assert resp.json()["title_uk"] == "Дорога з Маямі до Орландо"
    article = Article.objects.get(pk=resp.json()["id"])
    assert not article.uk_outdated
    assert all(article not in objs for _, objs in translation.pending(["article"]))
    page = client.get(f"/uk{article.get_absolute_url()}").content.decode()
    assert "Текст українською." in page and "Дорога з Маямі до Орландо" in page

    # Поправили русский без украинского — перевод устарел и снова за ИИ.
    api.patch(f"/api/v1/articles/{article.pk}/", {"body": "Новый текст."}, format="json")
    article.refresh_from_db()
    assert article.uk_outdated
    # Прислали оба — снова актуален; прислали пустой украинский — снова за ИИ.
    api.patch(f"/api/v1/articles/{article.pk}/", {"body": "Ещё текст.", "body_uk": "Ще текст."}, format="json")
    article.refresh_from_db()
    assert not article.uk_outdated and article.body_uk == "Ще текст."
    api.patch(f"/api/v1/articles/{article.pk}/", {"title_uk": "", "teaser_uk": "", "body_uk": ""}, format="json")
    article.refresh_from_db()
    assert article.uk_outdated


def test_clearing_ukrainian_fields_starts_translation_at_once(api, monkeypatch, django_capture_on_commit_callbacks):
    """Очистили украинские поля опубликованной заметки — перевод запускается сразу, а не с проходом конвейера."""
    calls = []
    monkeypatch.setattr("core.translation.spawn_translation", lambda **kw: calls.append(kw) or True)
    cleared = {"title_uk": "", "teaser_uk": "", "body_uk": "", "for_you_uk": ""}

    def patch(article, data):
        with django_capture_on_commit_callbacks(execute=True):
            assert api.patch(f"/api/v1/articles/{article.pk}/", data, format="json").status_code == 200
        article.refresh_from_db()

    published = Article.objects.create(title="Ураганы Флориды", teaser="Анонс", body="Текст.", title_uk="Ураганы Флориды",
                                       teaser_uk="Анонс", body_uk="Текст.", status=Article.Status.PUBLISHED,
                                       published_at=timezone.now())
    published.uk_hash = published.source_hash()
    published.save()
    patch(published, {"teaser": "Новый анонс"})  # украинские поля не трогали — запуска нет
    patch(published, {"title_uk": "Урагани Флориди"})  # прислали перевод — ИИ не нужен
    assert calls == []
    patch(published, cleared)
    assert calls == [{}] and published.uk_outdated and published.title_uk == ""

    # Заметка не на сайте — переводчик её всё равно не возьмёт, процесс не запускаем.
    draft = Article.objects.create(title="Черновик", teaser="Анонс", body="Текст.", title_uk="Чернетка",
                                   status=Article.Status.REVIEW)
    patch(draft, cleared)
    assert calls == [{}] and draft.uk_outdated


def test_bad_cover_is_rejected(api, article):
    resp = api.patch(f"/api/v1/articles/{article.pk}/", {"cover_image": "covers/nope"}, format="json")
    assert resp.status_code == 400 and "cover_image" in resp.json()


def test_publish_reject_and_delete(api, article):
    assert api.post(f"/api/v1/articles/{article.pk}/publish/").json()["status"] == "published"
    assert api.post(f"/api/v1/articles/{article.pk}/telegram/").json()["result"] == "dry-run"
    assert api.post(f"/api/v1/articles/{article.pk}/facebook/").json()["result"] == "dry-run"
    assert api.get(f"/api/v1/articles/{article.pk}/").json()["facebook_posted_at"] is None
    assert api.post(f"/api/v1/articles/{article.pk}/reject/").json()["status"] == "rejected"
    assert api.delete(f"/api/v1/articles/{article.pk}/").status_code == 204
    assert not Article.objects.exists()


def test_settings_get_and_patch(api):
    assert api.get("/api/v1/settings/").json()["publish_without_review"] is True
    resp = api.patch("/api/v1/settings/", {"min_score_to_write": 5, "ai_budget_per_day_usd": "1.50"}, format="json")
    assert resp.status_code == 200
    conf = SiteSettings.load()
    assert conf.min_score_to_write == 5 and str(conf.ai_budget_per_day_usd) == "1.50"


def test_sources_toggle_and_check(api):
    source = Source.objects.first()
    resp = api.patch(f"/api/v1/sources/{source.pk}/", {"is_active": True, "trust_weight": 9}, format="json")
    assert resp.status_code == 200 and resp.json()["is_active"] is True
    with mock.patch("api.views.check_source", return_value=(True, "записей: 5")):
        data = api.post(f"/api/v1/sources/{source.pk}/check/?activate=1").json()
    assert data["ok"] and data["source"]["is_verified"]


def test_pages_by_slug(api):
    resp = api.patch("/api/v1/pages/contacts/", {"body": "Пишите нам."}, format="json")
    assert resp.status_code == 200 and Page.objects.get(slug="contacts").body == "Пишите нам."


def test_pipeline_run_in_background_and_conflict(api):
    class InlineThread:
        def __init__(self, target, args, daemon):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    with mock.patch("pipeline.runner.threading.Thread", InlineThread), \
            mock.patch("pipeline.services.fetch_all", return_value=[]):
        resp = api.post("/api/v1/pipeline/run/", {"fetch": True, "write": False}, format="json")
    assert resp.status_code == 202
    run = PipelineRun.objects.get(pk=resp.json()["id"])
    assert run.finished_at is not None and run.stats["source"] == "api"
    assert api.get(f"/api/v1/pipeline/{run.pk}/").json()["running"] is False

    PipelineRun.objects.create()  # незавершённый запуск
    assert api.post("/api/v1/pipeline/run/", {}, format="json").status_code == 409


def test_stats_and_covers(api, article):
    AICall.objects.create(purpose="write", model="deepseek-v4-pro", cost_usd="0.010000")
    stats = api.get("/api/v1/stats/").json()
    assert stats["articles"]["by_status"]["review"] == 1
    assert stats["ai"]["today"]["calls"] == 1 and stats["ai"]["provider"]
    covers = api.get("/api/v1/covers/").json()
    assert "weather" in covers and covers["weather"][0]["description"]


def test_schema_and_docs(api):
    assert api.get("/api/schema/").status_code == 200
    assert api.get("/api/docs/").status_code == 200


def test_privacy_owner_migration_updates_only_untouched_page():
    from django.apps import apps

    from core import seed
    page = Page.objects.get(slug="privacy")
    page.body = seed.PRIVACY_V1
    page.save()
    seed.update_privacy_owner(apps, None)
    page.refresh_from_db()
    assert "CITRUSTACK LLC" in page.body

    page.body = "Своя политика"
    page.save()
    seed.update_privacy_owner(apps, None)
    page.refresh_from_db()
    assert page.body == "Своя политика"


def test_footer_shows_owner(client):
    assert "© " in client.get("/").content.decode() and "CITRUSTACK LLC" in client.get("/").content.decode()


def test_pick_cover_for_one_article(api, article):
    with mock.patch("api.views.choose_cover", return_value="covers/florida-2") as choose:
        resp = api.post(f"/api/v1/articles/{article.pk}/pick-cover/")
    assert resp.status_code == 200 and choose.call_args.args[0].pk == article.pk

    with mock.patch("api.views.choose_cover", return_value=""):
        assert api.post(f"/api/v1/articles/{article.pk}/pick-cover/").status_code == 502

    SiteSettings.objects.update(ai_budget_per_day_usd="0.01")
    AICall.objects.create(purpose="write", model="x", cost_usd="0.020000")
    assert api.post(f"/api/v1/articles/{article.pk}/pick-cover/").status_code == 429


def test_pick_covers_in_background(api):
    published = [Article.objects.create(title=f"N{i}", teaser="t", body="b", status=Article.Status.PUBLISHED,
                                        published_at=timezone.now()) for i in range(3)]
    Article.objects.filter(pk=published[0].pk).update(cover_image="covers/florida-2")  # уже выбрана
    Article.objects.create(title="Черновик", teaser="t", body="b")
    seen = []

    class InlineThread:
        def __init__(self, target, args, daemon):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    def fake_choose(article):
        seen.append(article.pk)
        return "covers/florida-3"

    with mock.patch("pipeline.runner.threading.Thread", InlineThread), \
            mock.patch("pipeline.services.choose_cover", side_effect=fake_choose):
        resp = api.post("/api/v1/articles/pick-covers/", {}, format="json")
    assert resp.status_code == 202
    assert sorted(seen) == sorted(a.pk for a in published[1:])
    run = PipelineRun.objects.get(pk=resp.json()["id"])
    assert run.stats["task"] == "covers" and run.stats["covers_changed"] == 2 and run.finished_at

    assert api.post("/api/v1/articles/pick-covers/", {"status": "rejected"}, format="json").status_code == 400
    PipelineRun.objects.create()  # незавершённый запуск
    assert api.post("/api/v1/articles/pick-covers/", {"ids": [published[0].pk]}, format="json").status_code == 409


def test_admin_pick_cover_action(admin_client, article):
    with mock.patch("news.admin.start_covers", return_value=PipelineRun.objects.create()) as start:
        resp = admin_client.post("/admin/news/article/", {"action": "action_pick_cover",
                                                          "_selected_action": [article.pk]}, follow=True)
    assert start.call_args.args[0] == [article.pk]
    assert "журнале запуска" in resp.content.decode()


def test_about_page_schedule_migration():
    from django.apps import apps

    from core import seed
    page = Page.objects.get(slug="about")
    page.body = page.body.replace("Дважды в день, утром и вечером, мы просматриваем",
                                  "Каждые несколько часов мы просматриваем")
    page.save()
    seed.update_about_schedule(apps, None)
    page.refresh_from_db()
    assert "Дважды в день, утром и вечером" in page.body and "Каждые несколько часов" not in page.body


def test_traffic_for_staff_only(api, article):
    from stats.models import Hit

    today = timezone.localdate()
    Hit.objects.create(date=today, path="/", visitor="a", device="mobile", source="google.com")
    Hit.objects.create(date=today, path="/guides/florida-id/", visitor="a", device="mobile")
    Hit.objects.create(date=today, path="/", visitor="b", device="desktop", is_bot=True, bot_reason="curl")

    assert APIClient().get("/api/v1/traffic/").status_code in (401, 403)
    resp = api.get("/api/v1/traffic/?days=7")
    assert resp.status_code == 200
    data = resp.json()
    assert data["days"] == 7 and len(data["daily"]) == 7
    assert data["today"] == {"views": 2, "visitors": 1}
    assert data["daily"][-1]["bots"] == 1
    assert {p["path"] for p in data["top_pages"]} == {"/", "/guides/florida-id/"}
    assert "guides" in data["content"]


def test_traffic_for_admin_and_bad_days(api):
    assert api.get("/api/v1/traffic/?days=abc").json()["days"] == 28
    assert api.get("/api/v1/traffic/?days=5000").json()["days"] == 365
