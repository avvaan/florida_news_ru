"""Единственное действие на запись для ИИ-агентов: предложить событие в афишу.

Агент для сайта такой же неизвестный отправитель, как посетитель формы, и доверия ему не больше: та же форма
(events.forms.EventForm — те же проверки дат, длины описания, согласие организатора), тот же лимит заявок с адреса
(moderation.MAX_PER_IP_PER_DAY), та же фоновая модерация ИИ (moderation.start_moderation). Сверху — свой лимит на
всех агентов за сутки и на адрес по заголовку Cloudflare (его не подделать, в отличие от X-Forwarded-For, по
которому считает форма). Заявка помечается «от ИИ-агента» (Event.from_agent) и видна в админке фильтром.
"""

from __future__ import annotations

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from .data import site_url

AGENT_EVENTS_PER_DAY = 10  # на всех агентов вместе: всплеск заявок не забьёт модерацию (40 проверок в сутки)
AGENT_EVENTS_PER_IP_PER_DAY = 3

FIELDS = ("title", "description", "starts_on", "starts_at", "ends_on", "venue", "address", "city", "price", "url",
          "organizer", "contact_name", "contact_email")


def submit_event(request, args: dict) -> dict:
    from directory.views import ip_hash as form_ip_hash
    from events import moderation
    from events.forms import EventForm
    from events.models import Event

    from .limits import ip_hash
    from .models import AgentRequest

    if args.get("organizer_confirmed") is not True:
        return {"status": "invalid", "errors": {"organizer_confirmed": [
            "Set to true only if the person you act for represents the organiser and confirmed the details."]}}
    data = {name: str(args.get(name) or "").strip() for name in FIELDS}
    data["agree"] = "on"
    form = EventForm(data, {})
    if not form.is_valid():
        return {"status": "invalid", "errors": {k: [str(m) for m in v] for k, v in form.errors.items()}}

    day_ago = timezone.now() - timedelta(hours=24)
    key = form_ip_hash(request)
    by_agent_ip = AgentRequest.objects.filter(tool="submit_event", status=AgentRequest.Status.OK,
                                              ip_hash=ip_hash(request), created_at__gte=day_ago).count()
    if (Event.objects.since(24).filter(ip_hash=key).count() >= moderation.MAX_PER_IP_PER_DAY
            or by_agent_ip >= AGENT_EVENTS_PER_IP_PER_DAY):
        return {"status": "limited", "message": "Too many event submissions from this address in 24 hours. "
                                                 "Try tomorrow or use the form on the site."}
    if Event.objects.since(24).filter(from_agent=True).count() >= AGENT_EVENTS_PER_DAY:
        return {"status": "limited", "message": "The daily limit for submissions from AI agents is reached. "
                                                 "Please use the form on the site."}

    event = form.save(commit=False)
    event.ip_hash = key
    event.from_agent = True
    event.slug = event.make_unique_slug()
    event.save()
    moderation.start_moderation(event)
    return {
        "status": "received",
        "message": "The event was received and goes through the same automatic moderation as the site form. It "
                   "appears in the listings only if approved; the organiser's contact is never published.",
        "check_status_url": site_url(reverse("events:submission", args=[event.token])),
        "form_url": site_url(reverse("events:submit")),
    }
