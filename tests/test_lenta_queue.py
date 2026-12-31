"""Очередь блогов: записи, написанные заранее, выходят по одной в сутки с 19:00 по Флориде; очередь в API и админке."""

import io
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from lenta import queue
from lenta.models import Post, Profile, QueuedPost, Status, lenta_teaser
from news.models import Region

pytestmark = pytest.mark.django_db

FLORIDA = ZoneInfo("America/New_York")
URL = "/api/v1/lenta/queue/"


def at(day, hour, minute=0, month=12):
    """Время по Флориде в декабре 2026 (или в другом месяце — для летнего времени)."""
    return datetime(2026, month, day, hour, minute, tzinfo=FLORIDA)


def blog(slug="egor", name="Егор", **kw) -> Profile:
    user = get_user_model().objects.create(username=f"u:{slug}")
    return Profile.objects.create(user=user, name=name, slug=slug, **kw)


def fill(profile, *texts, **kw) -> list[QueuedPost]:
    return [QueuedPost.objects.create(profile=profile, text=text, **kw) for text in texts]


def texts() -> list[str]:
    return list(Post.objects.order_by("created_at", "pk").values_list("text", flat=True))


@pytest.fixture
def egor():
    return blog(blog_title="Дневник программиста", blog_only=True)


@pytest.fixture
def api():
    staff = get_user_model().objects.create_user("editor", password="x", is_staff=True)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=staff).key}")
    return client


# --- Расписание --------------------------------------------------------------------

def test_position_is_assigned_per_blog(egor):
    other = blog("nina", "Нина")
    first, second = fill(egor, "Первая", "Вторая")
    assert (first.position, second.position) == (1, 2)
    assert fill(other, "Чужая")[0].position == 1
    assert QueuedPost.objects.create(profile=egor, text="Десятая", position=10).position == 10
    assert fill(egor, "После десятой")[0].position == 11
    assert str(first) == "Первая" and str(QueuedPost(title="Заголовок", text="Текст")) == "Заголовок"


def test_one_entry_per_day_in_position_order(egor):
    QueuedPost.objects.create(profile=egor, text="Третья", position=3)
    QueuedPost.objects.create(profile=egor, text="Первая", position=1)
    QueuedPost.objects.create(profile=egor, text="Вторая", position=2)

    assert [p.text for p in queue.publish_due(now=at(1, 19))] == ["Первая"]
    assert queue.publish_due(now=at(1, 20)) == [] and queue.publish_due(now=at(1, 23, 59)) == []  # тот же вечер
    assert queue.publish_due(now=at(2, 0, 30)) == [] and queue.publish_due(now=at(2, 18, 59)) == []  # ещё не вечер
    assert [p.text for p in queue.publish_due(now=at(2, 19))] == ["Вторая"]
    assert [p.text for p in queue.publish_due(now=at(3, 22))] == ["Третья"]
    assert queue.publish_due(now=at(4, 19)) == []  # очередь кончилась
    assert texts() == ["Первая", "Вторая", "Третья"]
    assert not QueuedPost.objects.filter(published_at__isnull=True).exists()


@pytest.mark.parametrize("month", [1, 7])  # зимнее и летнее время: 19:00 — по часам Флориды, а не по UTC
def test_hour_gate_follows_florida_clock(egor, month):
    fill(egor, "Запись")
    assert queue.publish_due(now=at(15, 18, 59, month=month)) == []
    assert len(queue.publish_due(now=at(15, 19, 0, month=month))) == 1


def test_missed_run_is_caught_up_the_same_evening_only(egor):
    fill(egor, "Понедельник", "Вторник")
    assert len(queue.publish_due(now=at(1, 23, 5))) == 1  # в 19:00–22:00 cron не сработал
    # Вечер 2-го пропущен целиком — записи не копятся: 3-го выходит одна, а не две.
    assert [p.text for p in queue.publish_due(now=at(3, 19))] == ["Вторник"]
    assert queue.publish_due(now=at(3, 20)) == []


def test_force_ignores_hour_and_day_limit(egor):
    fill(egor, "Первая", "Вторая", "Третья")
    assert [p.text for p in queue.publish_due(now=at(1, 9), force=True)] == ["Первая"]
    assert [p.text for p in queue.publish_due(now=at(1, 9, 5), force=True)] == ["Вторая"]
    assert queue.publish_due(now=at(1, 19)) == []  # сегодня уже выходило — без force третья ждёт завтра


def test_two_blogs_each_get_one_and_only_limits_to_one(egor):
    nina = blog("nina", "Нина")
    fill(egor, "Егор: первая", "Егор: вторая")
    fill(nina, "Нина: первая", "Нина: вторая")

    posts = queue.publish_due(now=at(1, 19), only="nina")
    assert [p.text for p in posts] == ["Нина: первая"] and posts[0].author == nina.user
    assert [p.text for p in queue.publish_due(now=at(1, 19, 5))] == ["Егор: первая"]  # у Нины сегодня уже вышла
    assert sorted(p.text for p in queue.publish_due(now=at(2, 19))) == ["Егор: вторая", "Нина: вторая"]
    assert queue.publish_due(now=at(3, 19), only="net-takogo") == []


def test_banned_blog_is_skipped(egor):
    fill(egor, "Запись")
    Profile.objects.filter(pk=egor.pk).update(is_banned=True)
    assert queue.publish_due(now=at(1, 19)) == [] and queue.publish_due(now=at(1, 19), force=True) == []
    assert not Post.objects.exists()


def test_published_post_is_a_normal_approved_post(egor, client):
    tampa = Region.objects.get(slug="tampa")
    entry, later = fill(egor, "Переехали в Тампу. Первым делом — права и страховка.", "Завтрашняя запись",
                        title="1 декабря, вторник", region=tampa)
    assert lenta_teaser()["blogs"] == 0  # баннер ленты закэширован без блога
    now = at(1, 19, 0)
    lines = []

    post, = queue.publish_due(now=now, say=lines.append)

    assert post.status == Status.APPROVED and post.is_published and post.author == egor.user
    assert (post.title, post.text, post.region) == ("1 декабря, вторник", entry.text, tampa)
    assert (post.violation, post.reason) == ("none", "Запись из очереди блога")
    assert post.created_at == now and post.moderated_at == now
    entry.refresh_from_db()
    assert entry.post == post and entry.published_at == now and entry.is_published and post.queued_from == entry
    assert lines == [f"Очередь блогов: «Дневник программиста» — запись #{post.pk} «1 декабря, вторник», осталось 1"]
    egor.refresh_from_db()
    assert egor.rating == 5  # рейтинг пересчитан
    assert lenta_teaser()["blogs"] == 1  # кэш баннера сброшен
    html = client.get("/blogi/egor/").content.decode()
    assert "Первым делом — права и страховка" in html and later.text not in html
    assert client.get(post.get_absolute_url()).status_code == 200


def test_publish_entry_out_of_turn(egor):
    first, second, third = fill(egor, "Первая", "Вторая", "Третья")
    post = queue.publish_entry(third, now=at(1, 0, 30))  # кнопка в админке: именно эта запись, в любое время
    assert post.text == "Третья" and third.post == post and third.is_published
    with pytest.raises(ValueError, match="уже опубликована"):
        queue.publish_entry(QueuedPost.objects.get(pk=third.pk), now=at(1, 1))
    assert queue.publish_due(now=at(1, 19)) == []  # сегодня из очереди уже выходило
    assert [p.text for p in queue.publish_due(now=at(2, 19))] == ["Первая"]
    assert Post.objects.count() == 2


def test_deleted_post_does_not_return_entry_to_queue(egor):
    entry, = fill(egor, "Запись")
    queue.publish_due(now=at(1, 19))[0].delete()
    entry.refresh_from_db()
    assert entry.post is None and entry.is_published
    assert queue.publish_due(now=at(2, 19)) == []


# --- Команда для cron ----------------------------------------------------------------

def run_command(*args) -> str:
    out = io.StringIO()
    call_command("lenta_queue", *args, stdout=out, stderr=out)
    return out.getvalue()


def test_command_is_silent_when_nothing_to_publish(egor, monkeypatch):
    assert run_command() == "" and run_command("--force") == ""  # очередь пуста
    fill(egor, "Запись")
    monkeypatch.setattr(queue, "PUBLISH_HOUR", 24)  # «ещё не вечер» при любом времени запуска тестов
    assert run_command() == "" and not Post.objects.exists()


def test_command_prints_one_line_per_post(egor, monkeypatch):
    nina = blog("nina", "Нина")
    fill(egor, "Первая", "Вторая")
    fill(nina, "Запись Нины")
    monkeypatch.setattr(queue, "PUBLISH_HOUR", 24)

    out = run_command("--force", "--blog", "egor")
    assert out.count("\n") == 1 and "«Дневник программиста»" in out and "«Первая», осталось 1" in out
    out = run_command("--force")
    assert out.count("\n") == 2 and "«Вторая», осталось 0" in out and "«Запись Нины», осталось 0" in out
    assert run_command("--force") == ""
    with pytest.raises(Exception, match="Нет блога"):
        run_command("--blog", "net-takogo")


# --- API ---------------------------------------------------------------------------

def test_api_is_closed_to_anonymous_and_members(egor):
    assert APIClient().get(URL).status_code in (401, 403)
    assert APIClient().post(URL, {"blog": "egor", "text": "Запись"}, format="json").status_code in (401, 403)
    member = APIClient()
    member.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=egor.user).key}")
    assert member.get(URL).status_code == 403
    assert member.post(f"{URL}publish/", {"force": True}, format="json").status_code == 403
    assert not QueuedPost.objects.exists()


def test_api_create_one_and_many(api, egor):
    resp = api.post(URL, {"blog": "egor", "title": "1 декабря", "text": "Первая", "region": "tampa"}, format="json")
    assert resp.status_code == 201, resp.json()
    data = resp.json()
    assert data.keys() == {"id", "blog", "blog_name", "title", "text", "region", "position", "created_at",
                           "published_at", "post", "post_url"}
    assert (data["blog"], data["blog_name"], data["region"], data["position"]) == (
        "egor", "Дневник программиста", "tampa", 1)
    assert data["published_at"] is None and data["post"] is None and data["post_url"] is None

    resp = api.post(URL, [{"blog": "egor", "text": "Вторая"}, {"blog": "egor", "title": "3 декабря", "text": "Третья"},
                          {"blog": "egor", "text": "Четвёртая"}], format="json")
    assert resp.status_code == 201, resp.json()
    assert [(e["text"], e["position"]) for e in resp.json()] == [("Вторая", 2), ("Третья", 3), ("Четвёртая", 4)]
    assert [p.text for p in queue.publish_due(now=at(1, 19))] == ["Первая"]
    assert [p.text for p in queue.publish_due(now=at(2, 19))] == ["Вторая"]


def test_api_rejects_bad_entries_and_whole_batch(api, egor):
    resp = api.post(URL, {"blog": "net-takogo", "text": "Запись"}, format="json")
    assert resp.status_code == 400 and "Нет блога с адресом «net-takogo»" in resp.json()["blog"][0]
    assert api.post(URL, {"text": "Без блога"}, format="json").status_code == 400
    for text in ("", "   ", "я" * 5001):
        resp = api.post(URL, {"blog": "egor", "text": text}, format="json")
        assert resp.status_code == 400 and "text" in resp.json(), text
    assert api.post(URL, {"blog": "egor", "title": "Без текста"}, format="json").status_code == 400
    assert api.post(URL, [], format="json").status_code == 400

    resp = api.post(URL, [{"blog": "egor", "text": "Хорошая"}, {"blog": "net-takogo", "text": "Плохая"}], format="json")
    assert resp.status_code == 400 and "Нет блога" in resp.json()["1"]["blog"][0]  # ошибки — по номеру в массиве
    assert not QueuedPost.objects.exists()  # пачка — целиком или никак


def test_api_list_filters(api, egor):
    nina = blog("nina", "Нина")
    fill(egor, "Первая", "Вторая")
    fill(nina, "Запись Нины")
    post, = queue.publish_due(now=at(1, 19), only="egor")

    data = api.get(URL).json()
    assert data["count"] == 3 and [e["text"] for e in data["results"]] == ["Первая", "Вторая", "Запись Нины"]
    assert [e["text"] for e in api.get(f"{URL}?blog=nina").json()["results"]] == ["Запись Нины"]
    assert [e["text"] for e in api.get(f"{URL}?published=0").json()["results"]] == ["Вторая", "Запись Нины"]
    published, = api.get(f"{URL}?blog=egor&published=1").json()["results"]
    assert published["post"] == post.pk and published["post_url"].endswith(f"/lenta/post/{post.pk}/")
    assert published["published_at"] and published["blog_name"] == "Дневник программиста"


def test_api_edit_only_while_unpublished(api, egor):
    first, second = fill(egor, "Первая", "Вторая с опечаткой")
    queue.publish_due(now=at(1, 19))

    resp = api.patch(f"{URL}{second.pk}/", {"text": "Вторая", "title": "2 декабря"}, format="json")
    assert resp.status_code == 200 and (resp.json()["text"], resp.json()["title"]) == ("Вторая", "2 декабря")
    resp = api.put(f"{URL}{second.pk}/", {"blog": "egor", "text": "Вторая, начисто", "position": 7}, format="json")
    assert resp.status_code == 200 and resp.json()["position"] == 7

    for resp in (api.patch(f"{URL}{first.pk}/", {"text": "Переписать"}, format="json"),
                 api.put(f"{URL}{first.pk}/", {"blog": "egor", "text": "Переписать"}, format="json"),
                 api.delete(f"{URL}{first.pk}/")):
        assert resp.status_code == 400 and "уже вышла" in resp.json()["detail"]
    assert api.get(f"{URL}{first.pk}/").json()["text"] == "Первая" and Post.objects.get().text == "Первая"

    assert api.delete(f"{URL}{second.pk}/").status_code == 204
    assert list(QueuedPost.objects.values_list("pk", flat=True)) == [first.pk]


def test_api_publish_action(api, egor, monkeypatch):
    nina = blog("nina", "Нина")
    fill(egor, "Первая", "Вторая", title="Дневник")
    fill(nina, "Запись Нины")
    monkeypatch.setattr(queue, "PUBLISH_HOUR", 24)  # «ещё не вечер» при любом времени запуска тестов

    resp = api.post(f"{URL}publish/", {}, format="json")
    assert resp.status_code == 200 and resp.json() == {"published": [], "left": {"egor": 2, "nina": 1}}

    resp = api.post(f"{URL}publish/", {"blog": "egor", "force": True}, format="json")
    post = Post.objects.get()
    assert resp.status_code == 200 and resp.json()["left"] == {"egor": 1}
    published, = resp.json()["published"]
    assert published.keys() == {"id", "blog", "title", "url"}
    assert (published["id"], published["blog"], published["title"]) == (post.pk, "egor", "Дневник")
    assert published["url"].endswith(post.get_absolute_url()) and post.text == "Первая"

    data = api.post(f"{URL}publish/", {"force": True}, format="json").json()
    assert sorted(p["blog"] for p in data["published"]) == ["egor", "nina"] and data["left"] == {"egor": 0, "nina": 0}
    assert api.post(f"{URL}publish/", {"force": True}, format="json").json()["published"] == []
    resp = api.post(f"{URL}publish/", {"blog": "net-takogo"}, format="json")
    assert resp.status_code == 400 and "Нет блога" in resp.json()["blog"][0]
    assert Post.objects.count() == 3


def test_api_schema_has_queue(api):
    schema = api.get("/api/schema/")
    assert schema.status_code == 200
    text = schema.content.decode()
    assert "/api/v1/lenta/queue/" in text and "/api/v1/lenta/queue/publish/" in text


# --- Админка -----------------------------------------------------------------------

def test_admin_lists_and_edits_queue(admin_client, egor):
    first, second = fill(egor, "Первая", "Вторая с опечаткой")
    queue.publish_entry(first, now=at(1, 19))

    html = admin_client.get("/admin/lenta/queuedpost/").content.decode()
    assert "в очереди" in html and "вышла 01.12.2026 19:00" in html and first.post.get_absolute_url() in html
    assert "Опубликовать сейчас (вне очереди)" in html
    html = admin_client.get("/admin/lenta/queuedpost/?state=waiting").content.decode()
    assert "Вторая с опечаткой" in html and "вышла 01.12.2026" not in html
    assert admin_client.get("/admin/lenta/queuedpost/add/").status_code == 200
    new = {"profile": egor.pk, "title": "3 декабря", "text": "Третья", "region": "", "position": "",
           "created_at_0": "2026-12-01", "created_at_1": "10:00:00"}
    assert admin_client.post("/admin/lenta/queuedpost/add/", new).status_code == 302
    assert QueuedPost.objects.get(text="Третья").position == 3  # порядок не указан — в конец очереди

    form = {"profile": egor.pk, "title": "", "text": "Вторая", "region": "", "position": 2,
            "created_at_0": "2026-12-01", "created_at_1": "10:00:00"}
    assert admin_client.post(f"/admin/lenta/queuedpost/{second.pk}/change/", form).status_code == 302
    second.refresh_from_db()
    assert second.text == "Вторая"
    # Вышедшая запись — только для чтения: правка из формы не применяется.
    assert admin_client.get(f"/admin/lenta/queuedpost/{first.pk}/change/").status_code == 200
    admin_client.post(f"/admin/lenta/queuedpost/{first.pk}/change/", {**form, "text": "Переписать", "position": 1})
    first.refresh_from_db()
    assert first.text == "Первая"


def test_admin_action_publishes_selected_in_order(admin_client, egor):
    first, second, third = fill(egor, "Первая", "Вторая", "Третья")
    queue.publish_entry(first, now=at(1, 19))

    resp = admin_client.post("/admin/lenta/queuedpost/", {
        "action": "action_publish_queued", "_selected_action": [third.pk, second.pk, first.pk]}, follow=True)
    assert "Опубликовано: 2" in resp.content.decode()
    assert list(Post.objects.order_by("pk").values_list("text", flat=True)) == ["Первая", "Вторая", "Третья"]
    resp = admin_client.post("/admin/lenta/queuedpost/", {
        "action": "action_publish_queued", "_selected_action": [first.pk]}, follow=True)
    assert "Опубликовано: 0" in resp.content.decode() and Post.objects.count() == 3
