"""Письмо организатору «событие опубликовано»: само после одобрения и командой API."""
from unittest import mock

import pytest
from django.core import mail
from django.test import override_settings
from rest_framework.test import APIClient

from events import notify
from events.models import Event
from pipeline import ai

from .test_events import FakeDeepSeek, moderation, post, verdict

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("sync_moderation")]


@pytest.fixture
def sync_moderation():
    with override_settings(DIRECTORY_MODERATION_SYNC=True, EMAIL_CONFIGURED=True):
        yield


@pytest.fixture(autouse=True)
def no_seeded_events():
    Event.objects.all().delete()


@pytest.fixture
def api(django_user_model):
    from rest_framework.authtoken.models import Token

    staff = django_user_model.objects.create_user("editor", password="x", is_staff=True)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.create(user=staff).key}")
    return client


def approve(client, **kw):
    with mock.patch.object(ai, "get_client", return_value=FakeDeepSeek({moderation.EventVerdict: verdict()})):
        post(client, **kw)
    return Event.objects.get()


def test_approved_submission_emails_organizer_once(client):
    event = approve(client)
    assert event.status == Event.Status.APPROVED and event.organizer_notified_at
    assert len(mail.outbox) == 1
    letter = mail.outbox[0]
    assert letter.to == ["anna@example.com"] and "опубликовано в афише TutFlorida" in letter.subject
    assert "Здравствуйте, Анна!" in letter.body and event.get_absolute_url() in letter.body
    moderation.moderate(event)  # повторная проверка уже одобренного — второго письма нет
    notify.notify_once(event)
    assert len(mail.outbox) == 1


def test_rejected_submission_gets_no_letter(client):
    rejected = verdict(decision="reject", violation="spam", reason="Реклама", public_reason="Похоже на рекламу.")
    with mock.patch.object(ai, "get_client", return_value=FakeDeepSeek({moderation.EventVerdict: rejected})):
        post(client)
    assert Event.objects.get().status == Event.Status.REJECTED and not mail.outbox


@override_settings(EMAIL_CONFIGURED=False)
def test_no_mail_configured_publishes_without_letter(client):
    with mock.patch("inbox.conf.mail_settings", side_effect=RuntimeError):
        event = approve(client)
    assert event.status == Event.Status.APPROVED and not event.organizer_notified_at and not mail.outbox


def test_api_notify_published(api, client):
    event = approve(client)
    mail.outbox.clear()
    url = f"/api/v1/events/{event.pk}/notify-published/"
    assert api.post(url, {}, format="json").status_code == 409  # уже уходило — только с force
    resp = api.post(url, {"email": "org@example.org", "force": True}, format="json")
    assert resp.status_code == 200 and resp.json()["sent_to"] == "org@example.org"
    assert mail.outbox[0].to == ["org@example.org"]
    assert api.get(f"/api/v1/events/{event.pk}/").json()["organizer_notified_at"]
    assert api.post(url, {"email": "не адрес", "force": True}, format="json").status_code == 400
    assert APIClient().post(url, {"force": True}, format="json").status_code in (401, 403)  # только сотрудникам


def test_api_notify_refuses_unpublished(api, client):
    event = approve(client)
    moderation.reject(event, "other", "снято")
    resp = api.post(f"/api/v1/events/{event.pk}/notify-published/", {"force": True}, format="json")
    assert resp.status_code == 400 and "не опубликовано" in resp.json()["detail"]


def test_api_approve_emails_organizer(api, client):
    with mock.patch.object(ai, "get_client", side_effect=ai.AIError("нет ИИ")):
        post(client)
    event = Event.objects.get()
    assert event.status == Event.Status.PENDING and not mail.outbox
    assert api.post(f"/api/v1/events/{event.pk}/approve/").json()["organizer_notified_at"]
    assert len(mail.outbox) == 1 and mail.outbox[0].to == ["anna@example.com"]
