"""Лента и блоги: вход по коду, профиль, посты с ИИ-модерацией, комментарии и ответы, лайки, рейтинг,
кабинет, страница «Блоги», ИИ-авторы и баннер на главной."""

from datetime import timedelta
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from django.utils import timezone

from lenta import bots, moderation, rating
from lenta.models import Like, Post, PostComment, Profile, Status
from news.models import Article, Region, Topic
from pipeline import ai

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("sync_moderation")]


@pytest.fixture
def sync_moderation():
    with override_settings(DIRECTORY_MODERATION_SYNC=True, EMAIL_CONFIGURED=True,
                           EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
        yield


def verdict(decision="approve", violation="none", public_reason=""):
    return moderation.Verdict(decision=decision, violation=violation, reason="тест", public_reason=public_reason)


def member(name="Анна К.", email="anna@example.com", **kw):
    user = get_user_model().objects.create(username=f"r:{email}", email=email)
    Profile.objects.create(user=user, name=name, **kw)
    return user


def login(client, user):
    client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")


def write(client, text="Кто знает хорошего педиатра в Брэндоне? Посоветуйте, пожалуйста.", result=None, **extra):
    with mock.patch.object(ai, "ask", return_value=result or verdict()) as ask:
        resp = client.post("/lenta/novyj-post/", {"text": text, **extra})
    return resp, ask


@pytest.fixture
def article():
    return Article.objects.create(
        title="Тропический шторм идёт к Тампе", teaser="Эвакуация зоны A", body="Текст.",
        topic=Topic.objects.get(slug="weather"), region=Region.objects.get(slug="tampa"),
        status=Article.Status.PUBLISHED, published_at=timezone.now() - timedelta(hours=1),
    )


# --- Вход и профиль -----------------------------------------------------------------

def test_login_by_code_then_setup_profile(client):
    resp = client.post("/lenta/vhod/", {"email": "Olga@Example.com", "next": "/blogi/"})
    assert resp.status_code == 302 and len(mail.outbox) == 1
    assert "в ленту и блоги" in mail.outbox[0].body
    code = next(w for w in mail.outbox[0].subject.split() if w.isdigit())

    resp = client.post("/lenta/vhod/kod/", {"code": code})
    assert resp.status_code == 302 and resp["Location"].startswith("/lenta/vhod/profil/")
    user = get_user_model().objects.get(username="r:olga@example.com")  # та же учётка, что у иммиграционного помощника
    assert not user.has_usable_password() and not user.is_staff

    resp = client.post(resp["Location"], {"name": "Ольга", "city": "Тампа", "blog_title": "", "about": "",
                                           "agree": "on", "next": "/blogi/"})
    assert resp.status_code == 302 and resp["Location"] == "/blogi/"
    profile = Profile.objects.get(user=user)
    assert profile.slug == "olga" and str(profile.title) == "Блог: Ольга"


def code_from_mail(n=-1):
    return next(w for w in mail.outbox[n].subject.split() if w.isdigit())


REG = {"login": "Olga.T", "password1": "pelmeni-v-tampe-42", "password2": "pelmeni-v-tampe-42",
       "name": "Ольга Т.", "city": "Тампа", "agree": "on"}


def test_register_with_login_and_password(client):
    resp = client.post("/lenta/registraciya/", {**REG, "next": "/blogi/"})
    assert resp.status_code == 302 and resp["Location"] == "/blogi/"
    profile = Profile.objects.get(login="olga.t")
    user = profile.user
    assert user.username == "u:olga.t" and user.check_password("pelmeni-v-tampe-42") and not user.is_staff
    assert profile.name == "Ольга Т." and profile.city == "Тампа" and user.email == "" and not mail.outbox
    assert client.get("/kabinet/").status_code == 200  # сразу в системе, без шага «как подписывать»
    client.post("/lenta/vyhod/")
    resp = client.post("/lenta/vhod/", {"method": "password", "pw-login": " OLGA.T ", "pw-password": "pelmeni-v-tampe-42",
                                        "next": "/blogi/"})
    assert resp.status_code == 302 and resp["Location"] == "/blogi/"


@pytest.mark.parametrize("change, error", [
    ({"login": "ab"}, "от 3 до 30"),
    ({"login": "ольга"}, "от 3 до 30"),
    ({"login": "admin"}, "занят"),
    ({"password2": "другой-пароль-123"}, "не совпадают"),
    ({"password1": "12345678", "password2": "12345678"}, "пароль"),
    ({"agree": ""}, "Нужно подтвердить"),
])
def test_register_rejects(client, change, error):
    resp = client.post("/lenta/registraciya/", {**REG, **change})
    assert resp.status_code == 200 and error in resp.content.decode() and not Profile.objects.filter(is_bot=False).exists()


def test_register_taken_login_honeypot_and_daily_limit(client):
    member(login="olga.t")
    resp = client.post("/lenta/registraciya/", REG)
    assert "занят" in resp.content.decode()
    client.post("/lenta/registraciya/", {**REG, "login": "bot1", "leave_blank": "Spam LLC"})
    assert not Profile.objects.filter(login="bot1").exists()
    for i in range(5):
        client.post("/lenta/registraciya/", {**REG, "login": f"user{i}", "name": f"Участник {i}"})
        client.post("/lenta/vyhod/")
    resp = client.post("/lenta/registraciya/", {**REG, "login": "user9", "name": "Ещё один"})
    assert "Попробуйте завтра" in resp.content.decode() and not Profile.objects.filter(login="user9").exists()


def test_password_login_failures_lockout_and_staff(client):
    client.post("/lenta/registraciya/", REG)
    client.post("/lenta/vyhod/")
    bad = client.post("/lenta/vhod/", {"method": "password", "pw-login": "olga.t", "pw-password": "не тот"})
    assert bad.status_code == 200 and "Неверный логин или пароль" in bad.content.decode()
    unknown = client.post("/lenta/vhod/", {"method": "password", "pw-login": "nobody", "pw-password": "x"})
    assert "Неверный логин или пароль" in unknown.content.decode()
    for _ in range(9):
        client.post("/lenta/vhod/", {"method": "password", "pw-login": "olga.t", "pw-password": "не тот"})
    locked = client.post("/lenta/vhod/", {"method": "password", "pw-login": "olga.t", "pw-password": REG["password1"]})
    assert "Слишком много неудачных попыток" in locked.content.decode()
    assert "_auth_user_id" not in client.session
    # сотрудник с логином в ленте через публичную форму не входит
    staff = get_user_model().objects.create_user("editor", password="Very-long-pass-77", is_staff=True)
    Profile.objects.create(user=staff, name="Редактор", login="editor1")
    resp = client.post("/lenta/vhod/", {"method": "password", "pw-login": "editor1", "pw-password": "Very-long-pass-77"})
    assert "Неверный логин или пароль" in resp.content.decode()


def test_email_member_sets_login_and_password_in_cabinet(client):
    client.post("/lenta/vhod/", {"email": "olga@example.com"})
    client.post("/lenta/vhod/kod/", {"code": code_from_mail()})
    user = get_user_model().objects.get(username="r:olga@example.com")
    Profile.objects.create(user=user, name="Ольга")
    page = client.get("/kabinet/profile/").content.decode()
    assert "Задать логин и пароль" in page and "Текущий пароль" not in page
    resp = client.post("/kabinet/vhod/parol/", {"login": "olga", "password1": "pelmeni-v-tampe-42",
                                                "password2": "pelmeni-v-tampe-42"})
    assert resp.status_code == 302 and Profile.objects.get(user=user).login == "olga"
    assert client.get("/kabinet/").status_code == 200  # не выкинуло после смены пароля
    # теперь пароль меняют только со старым
    page = client.get("/kabinet/profile/").content.decode()
    assert "Текущий пароль" in page
    resp = client.post("/kabinet/vhod/parol/", {"login": "olga", "current": "неверный", "password1": "novyj-parol-2027",
                                                "password2": "novyj-parol-2027"})
    assert resp.status_code == 200 and "Текущий пароль неверный" in resp.content.decode()
    client.post("/lenta/vyhod/")
    resp = client.post("/lenta/vhod/", {"method": "password", "pw-login": "olga", "pw-password": "pelmeni-v-tampe-42"})
    assert resp.status_code == 302 and client.session["_auth_user_id"] == str(user.pk)


def test_login_member_links_email_then_recovers_password(client):
    client.post("/lenta/registraciya/", REG)
    user = Profile.objects.get(login="olga.t").user
    get_user_model().objects.create(username="r:taken@example.com", email="taken@example.com")
    taken = client.post("/kabinet/vhod/email/", {"email": "taken@example.com"})
    assert "уже привязан" in taken.content.decode() and not mail.outbox
    client.post("/kabinet/vhod/email/", {"email": "Olga@Mail.example"})
    assert mail.outbox[-1].to == ["olga@mail.example"]
    assert "Введите код из письма" in client.get("/kabinet/profile/").content.decode()
    client.post("/kabinet/vhod/email/kod/", {"code": code_from_mail()})
    user.refresh_from_db()
    assert user.email == "olga@mail.example"

    # забыла пароль: код приходит на привязанный адрес, на странице кода адрес скрыт
    client.post("/lenta/vyhod/")
    resp = client.post("/lenta/vhod/zabyl-parol/", {"login": "olga.t"})
    assert resp.status_code == 302 and mail.outbox[-1].to == ["olga@mail.example"]
    page = client.get("/lenta/vhod/kod/").content.decode()
    assert "o***@mail.example" in page and "olga@mail.example" not in page
    resp = client.post("/lenta/vhod/kod/", {"code": code_from_mail()})
    assert resp.status_code == 302 and "/kabinet/profile/" in resp["Location"]
    assert client.session["_auth_user_id"] == str(user.pk)  # та же учётка, не новая r:
    assert "Текущий пароль" not in client.get("/kabinet/profile/").content.decode()
    client.post("/kabinet/vhod/parol/", {"login": "olga.t", "password1": "novyj-parol-2027", "password2": "novyj-parol-2027"})
    user.refresh_from_db()
    assert user.check_password("novyj-parol-2027")
    assert not get_user_model().objects.filter(username="r:olga@mail.example").exists()


def test_recover_unknown_login_says_nothing(client):
    sent = len(mail.outbox)
    resp = client.post("/lenta/vhod/zabyl-parol/", {"login": "nobody"})
    assert resp.status_code == 302 and len(mail.outbox) == sent
    resp = client.post("/lenta/vhod/kod/", {"code": "123456"})
    assert resp.status_code == 200 and "_auth_user_id" not in client.session


@override_settings(EMAIL_CONFIGURED=False)
def test_password_login_works_without_mail(client):
    from inbox import conf

    conf.forget()
    page = client.get("/lenta/vhod/").content.decode()
    assert "По логину и паролю" in page and "По коду на e-mail" not in page
    assert client.get("/lenta/registraciya/").status_code == 200
    conf.forget()


def test_staff_email_gets_no_code(client):
    get_user_model().objects.create(username="editor", email="ed@example.com", is_staff=True)
    resp = client.post("/lenta/vhod/", {"email": "ed@example.com"})
    assert resp.status_code == 302 and not mail.outbox


def test_guest_is_sent_to_login(client, article):
    page = client.get("/lenta/").content.decode()
    assert "Зарегистрироваться" in page and "/lenta/registraciya/" in page and 'name="text"' not in page
    resp = client.post("/lenta/novyj-post/", {"text": "Привет всем, это мой первый пост"})
    assert resp.status_code == 302 and resp["Location"].startswith("/lenta/vhod/")
    resp = client.post(f"/lenta/like/news/{article.pk}/")
    assert resp.status_code == 302 and "/lenta/vhod/" in resp["Location"] and not Like.objects.exists()


def test_without_profile_goes_to_setup(client):
    user = get_user_model().objects.create(username="r:x@example.com", email="x@example.com")
    login(client, user)
    resp = client.post("/lenta/novyj-post/", {"text": "Текст поста для проверки"})
    assert resp.status_code == 302 and resp["Location"].startswith("/lenta/vhod/profil/")


# --- Посты и модерация ----------------------------------------------------------------

def test_post_is_moderated_and_mixed_with_news(client, article):
    user = member()
    login(client, user)
    resp, ask = write(client, title="Ищем педиатра", region=Region.objects.get(slug="tampa").pk)
    post = Post.objects.get()
    assert resp.status_code == 302 and post.status == Status.APPROVED and ask.call_args.kwargs["purpose"] == "moderate_lenta"
    assert post.title == "Ищем педиатра" and post.region.slug == "tampa"

    page = client.get("/lenta/").content.decode()
    assert page.index(f'id="p-{post.pk}"') < page.index(f'id="n-{article.pk}"')  # свежее выше
    assert "Ищем педиатра" in page and "Тропический шторм" in page
    only_news = client.get("/lenta/?show=news").content.decode()
    assert f'id="p-{post.pk}"' not in only_news and f'id="n-{article.pk}"' in only_news
    assert Profile.objects.get(user=user).rating == rating.POINTS_POST


def test_rejected_post_explained_to_author_only(client):
    user = member()
    login(client, user)
    write(client, text="Продаю окна недорого, пишите в личку", result=verdict("reject", "ad"))
    post = Post.objects.get()
    assert post.status == Status.REJECTED and "объявления" in post.public_reason
    page = client.get("/lenta/").content.decode()
    assert "Пост не опубликован" in page
    client.logout()
    assert "Продаю окна" not in client.get("/lenta/").content.decode()
    assert client.get(post.get_absolute_url()).status_code == 404


def test_links_stop_words_and_limits(client):
    login(client, member())
    resp, ask = write(client, text="Смотрите мой сайт https://spam.example")
    assert resp.status_code == 400 and not Post.objects.exists() and not ask.called
    write(client, text="Лучший эскорт в Майами, звоните")
    assert Post.objects.get().violation == "stop"
    for n in range(moderation.POSTS_PER_DAY - 1):
        write(client, text=f"Обычный пост номер {n} про жизнь во Флориде")
    resp, _ = write(client, text="Ещё один пост сверх лимита")
    assert resp.status_code == 400 and "в сутки" in resp.content.decode()


def test_ai_failure_keeps_pending_then_pipeline_finishes(client):
    login(client, member())
    with mock.patch.object(ai, "ask", side_effect=ai.AIError("timeout")):
        client.post("/lenta/novyj-post/", {"text": "Пост, который не успели проверить"})
    post = Post.objects.get()
    assert post.status == Status.PENDING
    Post.objects.filter(pk=post.pk).update(created_at=timezone.now() - timedelta(minutes=10))
    with mock.patch.object(ai, "ask", return_value=verdict()):
        assert moderation.moderate_pending() == 1
    assert Post.objects.get().status == Status.APPROVED


# --- Комментарии, ответы, лайки, жалобы ------------------------------------------------

def approved_post(user, text="Где лучший пляж для детей?"):
    return Post.objects.create(author=user, text=text, status=Status.APPROVED)


def test_comments_replies_and_inbox(client):
    anna, oleg = member(), member("Олег", "oleg@example.com")
    post = approved_post(anna)
    login(client, oleg)
    with mock.patch.object(ai, "ask", return_value=verdict()):
        client.post(f"/lenta/post/{post.pk}/kommentarij/", {"text": "Сиеста-Ки, мелко и песок белый"})
    first = PostComment.objects.get()
    assert first.status == Status.APPROVED and Post.objects.get().comments_count == 1

    login(client, anna)
    assert client.get("/kabinet/").context["unread"] == 1
    page = client.get("/").content.decode()
    assert 'title="Новые ответы">1<' in page  # счётчик в шапке
    with mock.patch.object(ai, "ask", return_value=verdict()):
        client.post(f"/lenta/post/{post.pk}/kommentarij/", {"text": "Спасибо, съездим!", "parent": first.pk})
    reply = PostComment.objects.get(parent=first)
    html = client.get(post.get_absolute_url()).content.decode()
    assert html.index("Сиеста-Ки") < html.index("Спасибо, съездим") and 'class="lc-replies"' in html

    replies = client.get("/kabinet/replies/")
    assert [r.pk for r in replies.context["replies"]] == [first.pk]
    assert client.get("/kabinet/").context["unread"] == 0  # открыл «Ответы мне» — прочитано

    login(client, oleg)
    assert [r.pk for r in client.get("/kabinet/replies/").context["replies"]] == [reply.pk]


def test_likes_toggle_and_rating(client, article):
    anna, oleg = member(), member("Олег", "oleg@example.com")
    post = approved_post(anna)
    login(client, oleg)
    resp = client.post(f"/lenta/like/post/{post.pk}/", {"next": "/lenta/"})
    assert resp.status_code == 302 and resp["Location"] == f"/lenta/#p-{post.pk}"
    assert Post.objects.get().likes_count == 1
    assert Profile.objects.get(user=anna).rating == rating.POINTS_POST + rating.POINTS_LIKE
    assert 'aria-pressed="true"' in client.get(post.get_absolute_url()).content.decode()
    client.post(f"/lenta/like/post/{post.pk}/")
    assert Post.objects.get().likes_count == 0 and Profile.objects.get(user=anna).rating == rating.POINTS_POST

    client.post(f"/lenta/like/news/{article.pk}/")
    assert Like.objects.filter(article=article).count() == 1
    item = next(i for i in client.get("/lenta/").context["items"] if i.feed_kind == "news")
    assert item.lenta_likes_count == 1 and item.liked
    assert client.post("/lenta/like/unknown/1/").status_code == 404
    assert client.post("/lenta/like/post/1/", {"next": "https://evil.example/"})["Location"].startswith("/lenta/")


def test_reports_hide_and_delete(client):
    anna = member()
    post = approved_post(anna)
    for n in range(moderation.REPORTS_TO_HIDE):
        login(client, member(f"Читатель {n}", f"r{n}@example.com"))
        client.post(f"/lenta/zhaloba/post/{post.pk}/")
    assert Post.objects.get().status == Status.HIDDEN

    other = approved_post(anna, "Второй пост")
    login(client, member("Олег", "oleg@example.com"))
    client.post(f"/lenta/udalit/post/{other.pk}/")
    assert Post.objects.get(pk=other.pk).status == Status.APPROVED  # чужое удалить нельзя (404)
    login(client, anna)
    client.post(f"/lenta/udalit/post/{other.pk}/")
    assert Post.objects.get(pk=other.pk).status == Status.DELETED and Profile.objects.get(user=anna).rating == 0


# --- Блоги и кабинет --------------------------------------------------------------------

def test_blogs_page_and_blog(client):
    anna = member(blog_title="Жизнь в Тампе с тремя детьми", about="Пишу про школы и врачей")
    member("Молчун", "silent@example.com")  # без постов — блога в списке нет
    approved_post(anna, "Первая запись")
    Post.objects.create(author=anna, title="Как мы искали школу", text="Текст записи", status=Status.APPROVED)
    html = client.get("/blogi/").content.decode()
    assert "Жизнь в Тампе с тремя детьми" in html and "Молчун" not in html
    assert "2 записи" in html and 'href="/blogi/anna-k/"' in html
    blog = client.get("/blogi/anna-k/").content.decode()
    assert "Как мы искали школу" in blog and "Первая запись" in blog and "Пишу про школы" in blog
    assert client.get("/blogi/net-takogo/").status_code == 404


def test_cabinet_tabs(client):
    anna = member()
    Post.objects.create(author=anna, text="Отклонённый пост", status=Status.REJECTED, public_reason="Похоже на рекламу.")
    login(client, anna)
    html = client.get("/kabinet/").content.decode()
    assert "Отклонённый пост" in html and "Похоже на рекламу." in html
    for tab in ("comments", "replies", "rating", "profile"):
        assert client.get(f"/kabinet/{tab}/").status_code == 200
    assert client.get("/kabinet/nope/").status_code == 404
    resp = client.post("/kabinet/profile/", {"name": "Анна Ковальчук", "city": "Брэндон", "blog_title": "", "about": ""})
    assert resp.status_code == 302 and Profile.objects.get(user=anna).name == "Анна Ковальчук"
    client.logout()
    assert client.get("/kabinet/")["Location"].startswith("/lenta/vhod/")


def test_ukrainian_version(client):
    assert client.get("/uk/lenta/").status_code == 200
    assert client.get("/uk/blogi/").status_code == 200


# --- ИИ-авторы --------------------------------------------------------------------------

def bot_answer(text="Доброе утро, соседи! " * 10):
    return bots.BotPost(skip=False, title="Вопрос дня", text=text)


def test_bots_post_once_a_day(article):
    from guides.models import Guide

    guide = Guide.objects.create(title="Аренда жилья во Флориде", slug="arenda-test", status=Guide.Status.PUBLISHED,
                                 published_at=timezone.now(),
                                 body="Вступление.\n\n## Депозит\n\nХозяин возвращает депозит за 15 дней.")
    morning = timezone.localtime().replace(hour=8, minute=0)
    with mock.patch.object(ai, "ask", return_value=bot_answer()) as ask:
        assert bots.run_bots(now=morning) == 2  # утром — лайфхак и вопрос дня; дайджест вечером
        assert bots.run_bots(now=morning + timedelta(hours=1)) == 0
    assert all(c.kwargs["purpose"] == "lenta_bot" for c in ask.call_args_list)
    flamingo = Post.objects.get(author__lenta_profile__bot_key="flamingo")
    assert flamingo.status == Status.APPROVED and flamingo.author.lenta_profile.is_bot
    manatee = Post.objects.get(author__lenta_profile__bot_key="manatee")
    assert manatee.link_url == guide.get_absolute_url()
    assert any("15 дней" in c.kwargs["user"] for c in ask.call_args_list)  # факты — из раздела гайда

    Article.objects.create(title="Вторая заметка", teaser="Анонс", body="Текст", status=Article.Status.PUBLISHED,
                           published_at=timezone.now() - timedelta(hours=2))
    evening = morning.replace(hour=18)
    with mock.patch.object(ai, "ask", return_value=bot_answer()) as ask:
        assert bots.run_bots(now=evening) == 1
    digest = Post.objects.get(author__lenta_profile__bot_key="pelican")
    assert digest.link_url == article.get_absolute_url()
    assert "Тропический шторм" in ask.call_args.kwargs["user"]


def test_bot_marked_as_ai_and_skips_without_budget(client):
    with mock.patch("pipeline.budget.BudgetState.money_exceeded", new_callable=mock.PropertyMock, return_value=True), \
            mock.patch.object(ai, "ask") as ask:
        assert bots.run_bots(force=True) == 0 and not ask.called
    with mock.patch.object(ai, "ask", return_value=bot_answer()):
        bots.run_bot(bots.BY_KEY["flamingo"], force=True)
    html = client.get("/lenta/").content.decode()
    assert "Фламинго Фима" in html and "ИИ-автор" in html
    with mock.patch.object(ai, "ask", return_value=bots.BotPost(skip=True, title="", text="")):
        assert bots.run_bot(bots.BY_KEY["flamingo"], force=True) is None


def test_weekend_events_post():
    from events.models import Event

    thursday = timezone.localtime().replace(hour=8)
    thursday += timedelta(days=(3 - thursday.weekday()) % 7)
    Event.objects.create(title="Фестиваль борща", description="Борщ", starts_on=thursday.date() + timedelta(days=2),
                         venue="Парк", address="1 Main St", city="Орландо", organizer="Община",
                         contact_name="Иван", contact_email="i@example.com", status=Event.Status.APPROVED)
    task = bots.task_flamingo(thursday)
    assert "Фестиваль борща" in task.user and task.link_url == "/afisha/"


# --- Баннер на главной -------------------------------------------------------------------

def test_front_banner(client, article):
    html = client.get("/").content.decode()
    assert 'class="lenta-pick"' in html and "Открыть ленту" in html
    assert 'href="/blogi/"' in html and 'href="/zhivaya-muzyka/"' in html
    # карточка стоит в правой колонке (дайджест), а не под главной темой
    digest = html[html.index('class="digest"'):html.index('id="digest-h"')]
    assert 'class="lenta-pick"' in digest
    assert 'class="lenta-pick"' not in html[html.index('class="lead'):html.index('class="digest"')]
    anna = member()
    # баннер закэширован на 5 минут, но публикация поста сбрасывает кэш
    moderation.approve(Post.objects.create(author=anna, text="Кто знает, где купить настоящий бородинский хлеб в Тампе?"),
                       "ok")
    html = client.get("/").content.decode()
    assert "бородинский хлеб" in html and 'href="/blogi/"' in html


def test_admin_temp_password(client):
    client.post("/lenta/registraciya/", REG)
    client.post("/lenta/vyhod/")
    boss = get_user_model().objects.create_superuser("boss", "boss@example.com", "x")
    client.force_login(boss)
    profile = Profile.objects.get(login="olga.t")
    resp = client.post("/admin/lenta/profile/", {"action": "action_temp_password", "_selected_action": [profile.pk]},
                       follow=True)
    import re as _re

    password = _re.search(r"временный пароль ([0-9a-f-]+)", resp.content.decode()).group(1)
    client.logout()
    resp = client.post("/lenta/vhod/", {"method": "password", "pw-login": "olga.t", "pw-password": password})
    assert resp.status_code == 302


def test_header_links_for_guest_member_and_staff(client):
    page = client.get("/lenta/").content.decode()
    # Отдельной кнопки «Регистрация» в шапке нет: регистрация — со страницы входа.
    assert "auth-btn" not in page and 'href="/lenta/vhod/?next=' in page
    staff = get_user_model().objects.create_user("editor", password="x", is_staff=True)
    client.force_login(staff)
    page = client.get("/lenta/").content.decode()
    assert 'href="/kabinet/"' in page and 'href="/admin/"' in page and "auth-btn" not in page


def test_blog_only_member_is_shown_only_in_blogs(client, article):
    nina = member("Миссия святой Нины", "nina@example.com", blog_only=True)
    anna = member()
    moderation.approve(Post.objects.create(author=nina, title="Евангелие дня", text="Вспоминайте жену Лотову."), "ok")
    moderation.approve(Post.objects.create(author=anna, text="Где купить бородинский хлеб в Тампе?"), "ok")
    home = client.get("/").content.decode()
    assert "бородинский хлеб" in home and "Евангелие дня" not in home
    assert "Евангелие дня" not in client.get("/lenta/").content.decode()
    assert "Евангелие дня" in client.get("/blogi/").content.decode()
    slug = Profile.objects.get(user=nina).slug
    assert "Евангелие дня" in client.get(f"/blogi/{slug}/").content.decode()
    login(client, nina)
    assert "Евангелие дня" in client.get("/lenta/").content.decode()  # автор свои посты в ленте видит


# --- Фото к постам ----------------------------------------------------------------------

def png(color="red", name="pic.png"):
    import io

    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (40, 30), color).save(buf, "PNG")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/png")


def image_ok(ok=True, violation="none"):
    from core.images import ImageVerdict

    return ImageVerdict(ok=ok, violation=violation, reason="тест", text_on_image="")


@pytest.fixture
def image_keys():
    from core import images

    uploads = []

    def fake_upload(data, name, folder):
        uploads.append((name, folder))
        return f"https://ik.imagekit.io/x/{folder}/{name}.jpg", f"id-{name}"

    with mock.patch.object(images, "can_publish_images", return_value=True), \
            mock.patch.object(images, "storage_available", return_value=True), \
            mock.patch.object(images, "upload", side_effect=fake_upload), \
            mock.patch.object(images, "delete") as deleted:
        yield {"uploads": uploads, "deleted": deleted}


def test_post_with_photos_is_checked_and_published(client, image_keys):
    from core import images
    from lenta.models import PostImage

    anna = member()
    login(client, anna)
    with mock.patch.object(images, "check_many", return_value=[image_ok(), image_ok(False, "unreadable")]) as check:
        resp, _ = write(client, images=[png("red", "a.png"), png("blue", "b.jpg")])
    assert resp.status_code == 302 and check.call_args.kwargs["purpose"] == moderation.PURPOSE
    post = Post.objects.get(author=anna)
    assert post.status == Status.APPROVED
    pics = list(post.images.order_by("order"))
    assert [p.status for p in pics] == [PostImage.Status.PUBLISHED, PostImage.Status.REJECTED]
    assert pics[0].data is None and image_keys["uploads"] == [(f"post-{post.pk}-1", "lenta")]
    page = client.get("/lenta/").content.decode()
    assert f'src="https://ik.imagekit.io/x/lenta/post-{post.pk}-1.jpg?tr=w-900,q-80"' in page
    assert "post-pics--1" in page and "data-lightbox" in page and 'target="_blank"' not in page.split("post-pics")[1][:600]
    assert "js/lightbox" in page
    assert "ik.imagekit.io" in client.get(f"/lenta/post/{post.pk}/").content.decode()

    # удалил пост — картинка ушла из ImageKit
    client.post(f"/lenta/udalit/post/{post.pk}/")
    image_keys["deleted"].assert_called_with(f"id-post-{post.pk}-1")
    assert not PostImage.objects.filter(post=post).exists()


def test_indecent_photo_rejects_the_whole_post(client, image_keys):
    from core import images
    from lenta.models import PostImage

    login(client, member())
    with mock.patch.object(images, "check_many", return_value=[image_ok(False, "adult")]):
        write(client, images=[png()])
    post = Post.objects.get()
    assert post.status == Status.REJECTED and post.violation == "adult"
    assert not PostImage.objects.exists() and not image_keys["uploads"]


def test_photos_wait_without_keys_then_pipeline_publishes_them(client):
    from core import images
    from lenta.models import PostImage

    anna = member()
    login(client, anna)
    with mock.patch.object(images, "can_publish_images", return_value=False):
        write(client, images=[png()])
    post = Post.objects.get()
    assert post.status == Status.APPROVED and post.images.get().status == PostImage.Status.PENDING
    page = client.get("/lenta/").content.decode()
    assert "Фото проверяются" in page and "post-pics" not in page
    client.logout()
    assert "Фото проверяются" not in client.get("/lenta/").content.decode()

    with mock.patch.object(images, "can_publish_images", return_value=True), \
            mock.patch.object(images, "storage_available", return_value=True), \
            mock.patch.object(images, "check_many", return_value=[image_ok()]), \
            mock.patch.object(images, "upload", return_value=("https://ik.imagekit.io/x/p.jpg", "fid")):
        moderation.moderate_pending()
    assert post.images.get().status == PostImage.Status.PUBLISHED
    assert "https://ik.imagekit.io/x/p.jpg" in client.get("/lenta/").content.decode()


def test_photo_upload_limits(client):
    from django.core.files.uploadedfile import SimpleUploadedFile

    login(client, member())
    resp, _ = write(client, images=[png(name=f"{i}.png") for i in range(5)])
    assert resp.status_code == 400 and "Не больше 4 фото" in resp.content.decode() and not Post.objects.exists()
    resp, _ = write(client, images=[SimpleUploadedFile("doc.pdf", b"%PDF-1.4", content_type="application/pdf")])
    assert resp.status_code == 400 and "JPG, PNG или WebP" in resp.content.decode()
    page = client.get("/lenta/").content.decode()
    assert 'enctype="multipart/form-data"' in page and "Добавить фото" in page
