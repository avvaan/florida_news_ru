"""Раздел «Эксперты»: приглашение, путь вопроса от формы до сайта, статьи с проверкой, кабинет и личные данные."""

import json
import re
from datetime import timedelta
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client, override_settings
from django.utils import timezone

from core.models import Page, SiteSettings
from experts import context_processors, moderation, service, text
from experts.cabinet import collect_stats
from experts.models import Answer, Article, ContactClick, Expert, Invitation, Question, Topic
from pipeline import ai

pytestmark = pytest.mark.django_db

QUESTION = "Страховая отказалась платить после урагана, прислали письмо с отказом. Что мне делать дальше?"
ANSWER = ("Запросите у страховой письменное объяснение отказа и копию полиса. Потом подайте жалобу в департамент "
          "финансовых услуг Флориды: https://www.myfloridacfo.com. Срок зависит от даты урагана.")
LONG = "Полис покрывает ветер, но не наводнение. " * 30


@pytest.fixture(autouse=True)
def setup_site():
    context_processors.forget()
    with override_settings(DIRECTORY_MODERATION_SYNC=True, EMAIL_CONFIGURED=True,
                           EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
        yield
    context_processors.forget()


def make(name="Ирина Полис", email="irina@example.com", topic="strahovanie", joined=True, **kw):
    user = None
    if joined:
        user = get_user_model().objects.create(username=f"r:{email}", email=email)
    expert = Expert.objects.create(name=name, email=email, headline="Страховой агент", user=user,
                                   **{"is_active": True, **kw})
    expert.topics.add(Topic.objects.get(slug=topic))
    return expert


def enter(client, expert):
    client.force_login(expert.user, backend="django.contrib.auth.backends.ModelBackend")


def verdict(**kw):
    return moderation.Verdict(**{"decision": "approve", "violation": "none", "reason": "тест",
                                 "title": "Страховая отказала после урагана: что делать?", "text": QUESTION,
                                 "topic": "strahovanie", **kw})


def ask(client, result=None, email="reader@example.com", **extra):
    """Форма вопроса + код из письма. Возвращает вопрос после проверки ИИ."""
    data = {"topic": Topic.objects.get(slug="strahovanie").pk, "text": QUESTION, "email": email, "consent": "on"}
    resp = client.post("/eksperty/zadat-vopros/", {**data, **extra})
    assert resp.status_code == 302, resp.context["form"].errors
    code = re.search(r"\d{6}", mail.outbox[-1].subject).group()
    with mock.patch.object(ai, "ask", **({"side_effect": result} if isinstance(result, Exception)
                                         else {"return_value": result or verdict()})):
        resp = client.post("/eksperty/zadat-vopros/kod/", {"code": code})
    assert resp.status_code == 302
    return Question.objects.latest("pk")


def opened(expert=None, topic="strahovanie", **kw):
    now = timezone.now()
    return Question.objects.create(**{
        "topic": Topic.objects.get(slug=topic), "expert": expert, "text": QUESTION, "public_text": QUESTION,
        "title": "Страховая отказала", "email": "reader@example.com", "status": Question.Status.OPEN,
        "opened_at": now, "notified_at": now, **kw})


def letters(to):
    return [m for m in mail.outbox if m.to == [to]]


# --- приглашение и вход -----------------------------------------------------------------------

def test_invite_works_once_and_opens_cabinet(client, admin_client):
    expert = make(joined=False, is_active=False)
    admin_client.post("/admin/experts/expert/", {"action": "action_invite", "_selected_action": [expert.pk]})
    expert.refresh_from_db()
    link = re.search(r"/eksperty/priglashenie/\S+", letters("irina@example.com")[0].body).group()
    assert expert.invited_at and expert.invite_is_valid

    assert client.get(link).status_code == 200
    expert.refresh_from_db()
    assert expert.user is None  # открытие ссылки (его делает и почтовый сканер) ничего не меняет

    resp = client.post(link)
    assert resp.status_code == 302 and resp["Location"] == "/kabinet/ekspert/profil/"
    expert.refresh_from_db()
    assert expert.user.username == "r:irina@example.com" and not expert.user.is_staff
    assert client.get("/kabinet/ekspert/").status_code == 200
    assert client.post(link).status_code == 404


def test_expired_invite_is_rejected(client):
    expert = make(joined=False)
    expert.renew_invite()
    expert.invite_expires_at = timezone.now() - timedelta(minutes=1)
    expert.save()
    assert client.post(f"/eksperty/priglashenie/{expert.invite_token}/").status_code == 404


def test_expert_logs_in_by_code_without_lenta_profile(client):
    make()
    client.post("/lenta/vhod/", {"email": "irina@example.com", "next": "/kabinet/ekspert/"})
    code = re.search(r"\d{6}", mail.outbox[-1].subject).group()
    resp = client.post("/lenta/vhod/kod/", {"code": code})
    assert resp["Location"] == "/kabinet/ekspert/"
    assert client.get("/kabinet/")["Location"] == "/kabinet/ekspert/"
    assert 'href="/kabinet/ekspert/"' in client.get("/eksperty/").content.decode()


# --- анкета по ссылке ---------------------------------------------------------------------------

def sign_up(client, invitation, **kw):
    data = {"name": "Анна  Счёт", "headline": "Бухгалтер, Тампа", "email": "Anna@example.com", "consent": "on",
            "topics": [Topic.objects.get(slug="strahovanie").pk], **kw}
    return client.post(f"/eksperty/registratsiya/{invitation.token}/", data)


def test_specialist_signs_up_by_link(client):
    SiteSettings.objects.update_or_create(pk=1, defaults={"contact_email": "editor@example.com"})
    invitation = Invitation.objects.create(note="бухгалтер")
    link = f"/eksperty/registratsiya/{invitation.token}/"
    assert "Станьте специалистом" in client.get(link).content.decode()
    resp = sign_up(client, invitation)
    assert resp["Location"] == f"{link}kod/"
    assert not Expert.objects.exists()  # до кода из письма ничего не создаём
    assert mail.outbox[-1].to == ["anna@example.com"]
    code = re.search(r"\d{6}", mail.outbox[-1].subject).group()

    assert "Код неверный" in client.post(f"{link}kod/", {"code": "000000" if code != "000000" else "111111"}
                                         ).content.decode()
    resp = client.post(f"{link}kod/", {"code": code})
    assert resp["Location"] == "/kabinet/ekspert/profil/"
    expert = Expert.objects.get()
    assert (expert.name, expert.email, expert.is_active) == ("Анна Счёт", "anna@example.com", False)
    assert expert.user.username == "r:anna@example.com" and expert.joined_at
    assert [t.slug for t in expert.topics.all()] == ["strahovanie"]
    page = client.get("/kabinet/ekspert/profil/").content.decode()
    assert "Кабинет создан" in page and "ещё не открыта для читателей" in page
    letter = letters("editor@example.com")[-1]
    assert "Анна Счёт" in letter.subject and f"/admin/experts/expert/{expert.pk}/change/" in letter.body

    invitation.refresh_from_db()
    assert invitation.expert == expert and not invitation.is_open
    assert Client().get(link).status_code == 404  # ссылка одноразовая
    assert Client().get(expert.get_absolute_url()).status_code == 404  # без проверки редакции не видно


def test_signup_link_expires_and_unknown_is_closed(client):
    old = Invitation.objects.create(expires_at=timezone.now() - timedelta(minutes=1))
    assert sign_up(client, old).status_code == 404
    assert client.get("/eksperty/registratsiya/net-takoj/").status_code == 404
    assert mail.outbox == []


def test_signup_refuses_staff_and_taken_addresses(client):
    invitation = Invitation.objects.create()
    get_user_model().objects.create_superuser("boss", "boss@example.com", "x")
    make()
    assert "создать кабинет не получится" in sign_up(client, invitation, email="boss@example.com").content.decode()
    assert "кабинет уже есть" in sign_up(client, invitation, email="irina@example.com").content.decode()
    assert sign_up(client, invitation, consent="").status_code == 400
    assert sign_up(client, invitation, topics=[]).status_code == 400
    assert mail.outbox == [] and invitation.is_open


def test_two_people_cannot_use_one_link():
    invitation, first, second = Invitation.objects.create(), Client(), Client()
    codes = []
    for client, email in ((first, "a@example.com"), (second, "b@example.com")):
        sign_up(client, invitation, email=email)
        codes.append(re.search(r"\d{6}", mail.outbox[-1].subject).group())
    url = f"/eksperty/registratsiya/{invitation.token}/kod/"
    assert first.post(url, {"code": codes[0]}).status_code == 302
    assert second.post(url, {"code": codes[1]}).status_code == 404
    assert [e.email for e in Expert.objects.all()] == ["a@example.com"]


def test_admin_creates_link(admin_client):
    page = admin_client.post("/admin/experts/invitation/add/", {"note": "бухгалтер"}, follow=True).content.decode()
    invitation = Invitation.objects.get()
    assert f"/eksperty/registratsiya/{invitation.token}/" in page and "ждёт, действует до" in page
    assert admin_client.get("/admin/experts/invitation/").status_code == 200
    expert = make(is_active=False)
    Invitation.objects.filter(pk=invitation.pk).update(expert=expert, used_at=timezone.now())
    assert "Новые специалисты ждут проверки" in admin_client.get("/admin/").content.decode()


def test_signup_can_publish_email(client):
    for n, (tick, public) in enumerate((("on", "p0@example.com"), ("", ""))):
        invitation, email = Invitation.objects.create(), f"p{n}@example.com"
        sign_up(client, invitation, email=email, show_email=tick)
        code = re.search(r"\d{6}", mail.outbox[-1].subject).group()
        client.post(f"/eksperty/registratsiya/{invitation.token}/kod/", {"code": code})
        assert Expert.objects.get(email=email).public_email == public


def test_page_shows_contacts_but_never_login_email(client):
    expert = make(phone="407 555 0101", website="https://polis.example.com/about")
    page = client.get(expert.get_absolute_url()).content.decode()
    assert 'href="tel:+14075550101"' in page and "polis.example.com" in page
    assert "irina@example.com" not in page
    expert.public_email = "office@polis.example.com"
    expert.save()
    page = client.get(expert.get_absolute_url()).content.decode()
    assert 'href="mailto:office@polis.example.com"' in page and "irina@example.com" not in page


def test_ask_form_shows_who_answers(client):
    first = make(phone="407 555 0101")
    url = "/eksperty/zadat-vopros/?tema=strahovanie"
    page = client.get(url).content.decode()
    assert "Ирина Полис" in page and "tel:+14075550101" in page and ">Отвечает<" in page
    assert "irina@example.com" not in page
    make(name="Олег Второй", email="oleg@example.com")
    make(name="Скрытый", email="hidden@example.com", is_active=False)
    page = client.get(url).content.decode()
    assert "Олег Второй" in page and ">Отвечают<" in page and "Скрытый" not in page
    assert "Олег Второй" not in client.get(f"/eksperty/zadat-vopros/?ekspert={first.slug}").content.decode()


def test_cabinet_says_what_is_missing(client):
    expert = make(phone="407 555 0101")
    enter(client, expert)
    page = client.get("/kabinet/ekspert/profil/").content.decode()
    assert "не хватает: фото, рассказ о себе, e-mail для читателей, сайт." in page
    client.post("/kabinet/ekspert/profil/", {"about": "Опыт", "phone": "407 555 0101", "website": "https://a.example.com",
                                             "public_email": "office@example.com", "accepts_questions": "on"})
    expert.refresh_from_db()
    assert expert.public_email == "office@example.com" and expert.missing == ["фото"]


def test_changing_email_in_admin_closes_old_access(admin_client):
    expert = make()
    page = admin_client.get(f"/admin/experts/expert/{expert.pk}/change/")
    data = {k: v for k, v in page.context["adminform"].form.initial.items() if v is not None and k != "topics"}
    data.update(email="new@example.com", topics=[t.pk for t in expert.topics.all()], listing="")
    resp = admin_client.post(f"/admin/experts/expert/{expert.pk}/change/", data)
    assert resp.status_code == 302
    expert.refresh_from_db()
    assert expert.email == "new@example.com" and expert.user is None


def test_cabinet_is_closed_for_others(client):
    assert client.get("/kabinet/ekspert/")["Location"].startswith("/lenta/vhod/")
    client.force_login(get_user_model().objects.create(username="r:x@example.com", email="x@example.com"))
    page = client.get("/kabinet/ekspert/")
    assert page.status_code == 403
    assert "Вы вошли под другим адресом" in page.content.decode() and "x@example.com" in page.content.decode()
    resp = client.post("/lenta/vyhod/", {"next": "/kabinet/ekspert/"}, follow=True)
    assert resp.redirect_chain[-1][0] == "/lenta/vhod/?next=/kabinet/ekspert/"


def test_stale_form_explains_itself():
    client = Client(enforce_csrf_checks=True)
    site = {"HTTP_HOST": "testserver"}
    resp = client.post("/lenta/vhod/", {"email": "a@b.com"}, HTTP_REFERER="http://testserver/lenta/vhod/?next=/kabinet/",
                       **site)
    assert resp.status_code == 403 and "Страница устарела" in resp.content.decode()
    assert 'href="http://testserver/lenta/vhod/?next=/kabinet/"' in resp.content.decode()
    resp = client.post("/lenta/vhod/", {"email": "a@b.com"}, HTTP_REFERER="https://evil.example/x", **site)
    assert "evil.example" not in resp.content.decode()


# --- вопрос --------------------------------------------------------------------------------------

def test_question_goes_to_expert_and_appears_only_with_answer(client):
    expert = make()
    question = ask(client, city="Тампа")
    assert question.status == Question.Status.OPEN and question.notified_at
    assert "Новый вопрос" in letters("irina@example.com")[0].subject
    assert "reader@example.com" not in letters("irina@example.com")[0].body
    url = question.get_absolute_url()
    assert client.get(url).status_code == 404
    assert client.get(question.get_status_url()).status_code == 200

    enter(client, expert)
    resp = client.get("/kabinet/ekspert/")
    assert question.title in resp.content.decode() and "reader@example.com" not in resp.content.decode()
    resp = client.post(f"/kabinet/ekspert/vopros/{question.pk}/", {"text": ANSWER})
    assert resp.status_code == 302
    client.logout()

    html = client.get(url).content.decode()
    assert question.title in html and "Ирина Полис" in html and "reader@example.com" not in html
    assert '<a href="https://www.myfloridacfo.com" target="_blank" rel="noopener nofollow">' in html
    assert '"@type": "QAPage"' in html
    note = letters("reader@example.com")[-1]
    assert url in note.body and question.get_status_url() in note.body


def test_wrong_code_does_not_send_question(client):
    make()
    client.post("/eksperty/zadat-vopros/", {"topic": Topic.objects.get(slug="strahovanie").pk, "text": QUESTION,
                                            "email": "a@example.com", "consent": "on"})
    code = re.search(r"\d{6}", mail.outbox[-1].subject).group()
    wrong = "000000" if code != "000000" else "111111"
    assert client.post("/eksperty/zadat-vopros/kod/", {"code": wrong}).status_code == 200
    question = Question.objects.get()
    assert question.status == Question.Status.UNCONFIRMED and not letters("irina@example.com")
    assert client.get(question.get_status_url()).status_code == 404


def test_addressed_question_is_private_to_expert_until_declined(client):
    first, second = make(), make("Олег Страхов", "oleg@example.com")
    question = ask(client, ekspert=first.slug)
    assert question.expert == first
    assert list(service.inbox(first)) == [question] and not service.inbox(second)
    enter(client, second)
    assert client.get(f"/kabinet/ekspert/vopros/{question.pk}/").status_code == 404
    assert client.post(f"/kabinet/ekspert/vopros/{question.pk}/", {"text": ANSWER}).status_code == 404

    enter(client, first)
    client.post(f"/kabinet/ekspert/vopros/{question.pk}/ne-moya-tema/")
    assert not service.inbox(first) and list(service.inbox(second)) == [question]
    assert letters("oleg@example.com")


def test_rejected_question_never_reaches_expert(client):
    make()
    question = ask(client, verdict(decision="reject", violation="spam", title="", text=""))
    assert question.status == Question.Status.REJECTED and not letters("irina@example.com")
    assert "не прошёл проверку" in letters("reader@example.com")[-1].body


def test_ai_failure_leaves_question_for_editor(client, admin_client):
    make()
    question = ask(client, ai.AIError("нет связи"))
    assert question.status == Question.Status.PENDING
    with mock.patch.object(ai, "ask", side_effect=ai.AIError("нет связи")) as call:
        for _ in range(5):
            Question.objects.update(created_at=timezone.now() - timedelta(minutes=10))
            service.tick()
        assert call.call_count == moderation.MAX_ATTEMPTS - 1
    question.refresh_from_db()
    assert question.status == Question.Status.PENDING  # сбой ИИ — не повод отказать человеку
    admin_client.post("/admin/experts/question/", {"action": "action_pass", "_selected_action": [question.pk]})
    question.refresh_from_db()
    assert question.status == Question.Status.OPEN and question.title and letters("irina@example.com")


def test_numbers_are_masked_before_ai_and_expert(client):
    make()
    dirty = QUESTION + " Мой SSN 123-45-6789, дело IOE0912345678."
    with mock.patch.object(moderation, "start", wraps=moderation.start):
        client.post("/eksperty/zadat-vopros/", {"topic": Topic.objects.get(slug="strahovanie").pk, "text": dirty,
                                                "email": "reader@example.com", "consent": "on"})
        code = re.search(r"\d{6}", mail.outbox[-1].subject).group()
        with mock.patch.object(ai, "ask", return_value=verdict(text=dirty)) as call:
            client.post("/eksperty/zadat-vopros/kod/", {"code": code})
    assert "123-45-6789" not in call.call_args.kwargs["user"] and "IOE0912345678" not in call.call_args.kwargs["user"]
    question = Question.objects.get()
    assert "123-45-6789" not in question.public_text and "IOE0912345678" not in question.public_text


def test_limits_per_email(client):
    make()
    for _ in range(3):
        opened()
    resp = client.post("/eksperty/zadat-vopros/", {"topic": Topic.objects.get(slug="strahovanie").pk,
                                                   "text": QUESTION, "email": "reader@example.com", "consent": "on"})
    assert resp.status_code == 200 and "Продолжим завтра" in resp.content.decode() and not mail.outbox


def test_form_is_closed_without_answering_experts(client):
    make(accepts_questions=False)
    assert "Сейчас вопросы не принимаем" in client.get("/eksperty/zadat-vopros/").content.decode()
    client.post("/eksperty/zadat-vopros/", {"topic": 1, "text": QUESTION, "email": "a@example.com", "consent": "on"})
    assert not Question.objects.exists()


def test_asker_withdraws_question(client):
    expert = make()
    question = opened()
    service.publish_answer(question, expert, ANSWER)
    client.post(question.get_status_url())
    question.refresh_from_db()
    assert question.status == Question.Status.HIDDEN and not question.email and not question.text
    assert client.get(question.get_absolute_url()).status_code == 404
    assert client.get(question.get_status_url()).status_code == 200


# --- ответы --------------------------------------------------------------------------------------

def test_second_save_edits_answer(client):
    expert = make()
    question = opened()
    enter(client, expert)
    url = f"/kabinet/ekspert/vopros/{question.pk}/"
    client.post(url, {"text": ANSWER})
    sent = len(letters("reader@example.com"))
    client.post(url, {"text": ANSWER + " Дополнение."})
    answer = Answer.objects.get()
    assert answer.text.endswith("Дополнение.") and answer.updated_at
    assert len(letters("reader@example.com")) == sent == 1


def test_hidden_expert_takes_answers_off_site(client):
    expert = make()
    question = opened()
    service.publish_answer(question, expert, ANSWER)
    assert client.get(question.get_absolute_url()).status_code == 200
    Expert.objects.update(is_active=False)
    assert client.get(question.get_absolute_url()).status_code == 404
    assert client.get(expert.get_absolute_url()).status_code == 404


def test_tick_reminds_escalates_and_closes():
    first, second = make(), make("Олег Страхов", "oleg@example.com")
    SiteSettings.objects.update_or_create(pk=1, defaults={"contact_email": "editor@example.com"})
    question = opened(first)
    service.tick()
    assert not mail.outbox

    Question.objects.update(opened_at=timezone.now() - timedelta(days=3, hours=1))
    service.tick()
    service.tick()
    assert len(letters("irina@example.com")) == 1 and not letters("oleg@example.com")

    Question.objects.update(reminded_at=timezone.now() - timedelta(days=2, hours=1))
    service.tick()
    service.tick()
    question.refresh_from_db()
    assert question.open_to_topic and len(letters("oleg@example.com")) == len(letters("editor@example.com")) == 1
    assert question in service.inbox(second)

    Question.objects.update(opened_at=timezone.now() - timedelta(days=22))
    service.tick()
    question.refresh_from_db()
    assert question.status == Question.Status.CLOSED and "не ответили" in letters("reader@example.com")[0].subject


def test_tick_erases_personal_data():
    expert = make()
    question = opened(ip_hash="abc")
    service.publish_answer(question, expert, ANSWER)
    Question.objects.create(topic=question.topic, text="x", email="b@example.com",
                            created_at=timezone.now() - timedelta(days=3))  # код так и не ввели
    service.tick()
    question.refresh_from_db()
    assert question.email and Question.objects.count() == 1
    Question.objects.update(published_at=timezone.now() - timedelta(days=31))
    service.tick()
    question.refresh_from_db()
    assert (question.email, question.text, question.ip_hash) == ("", "", "") and question.public_text


# --- статьи --------------------------------------------------------------------------------------

def test_article_waits_for_editor_and_revision_keeps_old_text(client, admin_client):
    expert = make()
    enter(client, expert)
    resp = client.post("/kabinet/ekspert/stati/novaya/", {"title": "Что покрывает полис", "text": "Мало",
                                                          "action": "submit"})
    assert resp.status_code == 400 and not Article.objects.exists()
    client.post("/kabinet/ekspert/stati/novaya/", {"title": "Что покрывает полис", "text": LONG, "action": "submit"})
    article = Article.objects.get()
    assert article.status == Article.Status.REVIEW
    client.logout()
    assert client.get(article.get_absolute_url()).status_code == 404

    admin_client.post("/admin/experts/article/", {"action": "action_publish", "_selected_action": [article.pk]})
    article.refresh_from_db()
    url = article.get_absolute_url()
    assert client.get(url).status_code == 200 and letters("irina@example.com")

    enter(client, expert)
    client.post(f"/kabinet/ekspert/stati/{article.pk}/", {"title": "Новый заголовок", "text": "Новый текст. " + LONG,
                                                          "action": "submit"})
    client.logout()
    assert "Новый текст" not in client.get(url).content.decode()
    admin_client.post("/admin/experts/article/", {"action": "action_publish", "_selected_action": [article.pk]})
    html = client.get(url).content.decode()
    assert "Новый текст" in html and "Новый заголовок" in html
    article.refresh_from_db()
    assert article.get_absolute_url() == url  # адрес опубликованной статьи не меняется


def test_returned_article_shows_note(client, admin_client):
    expert = make()
    article = Article.objects.create(expert=expert, title="Полис", text=LONG, editor_note="Уберите цены",
                                     status=Article.Status.REVIEW, submitted_at=timezone.now())
    admin_client.post("/admin/experts/article/", {"action": "action_return", "_selected_action": [article.pk]})
    article.refresh_from_db()
    assert article.status == Article.Status.RETURNED and "Уберите цены" in letters("irina@example.com")[0].body
    enter(client, expert)
    assert "Уберите цены" in client.get("/kabinet/ekspert/stati/").content.decode()


def test_trusted_author_publishes_at_once_and_strangers_cannot_edit(client):
    expert, other = make(is_trusted=True), make("Олег Страхов", "oleg@example.com")
    enter(client, expert)
    client.post("/kabinet/ekspert/stati/novaya/", {"title": "Полис", "text": LONG, "action": "submit"})
    article = Article.objects.get()
    assert article.status == Article.Status.PUBLISHED
    assert client.post(f"/kabinet/ekspert/stati/{article.pk}/udalit/").status_code == 404
    enter(client, other)
    assert client.get(f"/kabinet/ekspert/stati/{article.pk}/").status_code == 404


# --- текст, профиль, статистика, поиск -------------------------------------------------------------

def test_text_is_escaped_and_forgiving():
    html = "".join(str(b.text) + "".join(map(str, b.items)) for b in text.blocks(
        "Первая строка\nВторая <script>alert(1)</script>\n- раз\n- два\n[[img:1|x]]\n[x](javascript:alert(1))"))
    assert "<script>" not in html and 'href="javascript' not in html
    kinds = [b.kind for b in text.blocks("Первая\nВторая\n- раз\n- два")]
    assert kinds == ["p", "p", "ul"]


def test_profile_cannot_change_license_or_topics(client):
    expert = make(license_text="FL 1")
    enter(client, expert)
    resp = client.post("/kabinet/ekspert/profil/", {
        "about": "Помогаю с полисами", "phone": "813-555-0100", "languages": "русский", "company": "", "city": "Тампа",
        "website": "", "license_text": "Florida Bar № 1", "is_trusted": "on", "accepts_questions": "on"})
    assert resp.status_code == 302
    expert.refresh_from_db()
    assert expert.about == "Помогаю с полисами" and expert.license_text == "FL 1" and not expert.is_trusted


def test_clicks_and_views(client):
    from stats.models import Hit

    expert = make(phone="813-555-0100")
    agent = {"HTTP_USER_AGENT": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                                "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"}
    body = json.dumps({"e": str(expert.pk), "k": "phone"})
    for origin in ("http://testserver", "https://evil.example"):
        client.post("/eksperty/klik/", body, content_type="text/plain", HTTP_ORIGIN=origin, **agent)
    assert ContactClick.objects.get().count == 1
    today = timezone.localdate()
    for path, bot in ((expert.get_absolute_url(), False), (f"/uk{expert.get_absolute_url()}", False),
                      (expert.get_absolute_url(), True)):
        Hit.objects.create(date=today, path=path, visitor="x", device="mobile", is_bot=bot)
    stats = collect_stats(expert)
    assert stats["total"] == 2 and stats["phone"] == 1


def test_public_pages_and_sitemap(client):
    assert "noindex" in client.get("/eksperty/").content.decode()
    assert 'href="/eksperty/"' not in client.get("/").content.decode()  # пустой раздел в меню не зовёт
    expert = make(about="Опыт 10 лет")
    question = opened()
    service.publish_answer(question, expert, ANSWER)
    article = Article.objects.create(expert=expert, title="Полис", text=LONG, status=Article.Status.PUBLISHED,
                                     published_at=timezone.now())
    context_processors.forget()
    assert 'href="/eksperty/"' in client.get("/").content.decode()
    pages = ["/eksperty/", "/eksperty/voprosy/", "/eksperty/tema/strahovanie/", expert.get_absolute_url(),
             question.get_absolute_url(), article.get_absolute_url()]
    for url in pages:
        html = client.get(url).content.decode()
        assert "Ирина Полис" in html, url
        assert "noindex" not in html or url in ("/eksperty/voprosy/", question.get_absolute_url()), url
        assert client.get(f"/uk{url}").status_code == 200, url
    from django.core.cache import cache

    cache.clear()
    sitemap = client.get("/sitemap.xml").content.decode()
    for url in (pages[0], pages[2], pages[3], pages[4], pages[5]):
        assert f"{url}</loc>" in sitemap, url
    assert f"/uk{expert.get_absolute_url()}" not in sitemap


def test_cabinet_pages_render(client):
    expert = make()
    opened()
    enter(client, expert)
    for tab in ("", "stati/", "stati/novaya/", "profil/", "statistika/"):
        assert client.get(f"/kabinet/ekspert/{tab}").status_code == 200, tab
        assert client.get(f"/uk/kabinet/ekspert/{tab}").status_code == 200, tab


def test_admin_pages_and_dashboard(admin_client):
    expert = make()
    question = opened(escalated_at=timezone.now())
    article = Article.objects.create(expert=expert, title="Полис", text=LONG, status=Article.Status.REVIEW,
                                     submitted_at=timezone.now())
    for url in ("expert/", "expert/add/", f"expert/{expert.pk}/change/", "question/", f"question/{question.pk}/change/",
                "article/", "article/?queue=review", f"article/{article.pk}/change/", "topic/", "contactclick/"):
        assert admin_client.get(f"/admin/experts/{url}").status_code == 200, url
    html = admin_client.get("/admin/").content.decode()
    assert "Статьи специалистов ждут проверки" in html and "нет ответа после напоминания" in html


def test_expert_is_linked_from_directory_and_assistant(client):
    from directory.models import Category, Listing

    listing = Listing.objects.create(category=Category.objects.get(slug="yuristy"), name="Law Office", is_active=True)
    expert = make(topic="immigraciya", listing=listing)
    assert expert.get_absolute_url() in client.get(listing.get_absolute_url()).content.decode()
    assert "?tema=immigraciya" in client.get("/immigration/").content.decode()


def test_privacy_page_mentions_questions():
    assert "в разделе «Эксперты»" in Page.objects.get(slug="privacy").body


# --- кнопки на главной ---------------------------------------------------------------------------

def test_home_buttons_open_when_someone_answers(client):
    assert 'class="ask"' not in client.get("/").content.decode()  # некому отвечать — блока нет

    make(name="Отец Пётр", email="priest@example.com", topic="vera")
    context_processors.forget()
    html = client.get("/").content.decode()
    assert "/eksperty/zadat-vopros/?tema=vera" in html and "священнику" in html
    assert "?tema=strahovanie" not in html and "специалисту по страховке" in html  # «скоро», без ссылки
    assert html.index("священнику") < html.index("иммиграционному адвокату")
    assert html.index('class="ask"') < html.index('id="feed-h"')  # под главными новостями, над лентой
    assert 'class="ask"' not in client.get("/region/miami/").content.decode()

    make()
    context_processors.forget()
    assert "/eksperty/zadat-vopros/?tema=strahovanie" in client.get("/").content.decode()
    uk = client.get("/uk/").content.decode()
    assert "фахівцю зі страхування" in uk and "/uk/eksperty/zadat-vopros/?tema=strahovanie" in uk


def test_button_form_keeps_topic_after_error(client):
    make(name="Отец Пётр", email="priest@example.com", topic="vera")
    make()
    html = client.get("/eksperty/zadat-vopros/?tema=vera").content.decode()
    assert "Вопрос священнику" in html and '<select name="topic"' not in html
    data = {"tema": "vera", "topic": Topic.objects.get(slug="vera").pk, "email": "reader@example.com", "consent": "on"}
    html = client.post("/eksperty/zadat-vopros/", {**data, "text": "Можно?"}).content.decode()
    assert "Вопрос священнику" in html and '<select name="topic"' not in html
    assert client.post("/eksperty/zadat-vopros/", {**data, "text": "Можно ли крестить ребёнка в пост?"}).status_code == 302
    assert Question.objects.get().topic.slug == "vera"


def test_form_for_soon_topic_offers_open_topics(client):
    make()
    html = client.get("/eksperty/zadat-vopros/?tema=nalogi").content.decode()
    assert "Вопрос бухгалтеру" not in html and '<select name="topic"' in html
