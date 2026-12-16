"""Подписка на рассылку: форма, подтверждение, настройки, отписка и вебхук Resend."""

import json
import logging

from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from directory.views import ip_hash
from news.models import Article, Region

from . import digest as digest_module
from . import mailer, resend
from .forms import ManageForm, SubscribeForm
from .models import Subscriber

log = logging.getLogger(__name__)

MAX_PER_IP_PER_HOUR = 5


def start_subscription(email: str, region, key: str) -> str:
    """Заводит или обновляет заявку и отправляет письмо. Возвращает текст ошибки или пустую строку.

    Ответ читателю одинаков для нового и уже подписанного адреса: так по форме нельзя узнать,
    подписан ли чужой e-mail.
    """
    subscriber = Subscriber.objects.filter(email=email).first()
    recently = bool(subscriber and subscriber.confirm_sent_at
                    and subscriber.confirm_sent_at > timezone.now() - mailer.CONFIRM_INTERVAL)
    if subscriber and subscriber.status == Subscriber.Status.ACTIVE:
        if not recently:
            mailer.send_welcome(subscriber, already=True)
        return ""
    if subscriber is None:
        if Subscriber.objects.since(1).filter(ip_hash=key).count() >= MAX_PER_IP_PER_HOUR:
            return "С вашего адреса уже много заявок на подписку. Попробуйте через час."
        subscriber = Subscriber(email=email, ip_hash=key)
    subscriber.region = region
    subscriber.status = Subscriber.Status.PENDING
    subscriber.save()
    if recently:
        return ""
    outcome = mailer.send_confirmation(subscriber)
    if outcome.failed:
        return "Не получилось отправить письмо с подтверждением. Проверьте адрес или попробуйте позже."
    return ""


@never_cache
def subscribe(request):
    if not resend.ready():
        raise Http404
    initial = {"region": Region.objects.filter(slug=request.GET.get("region")).first()}
    form = SubscribeForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        if form.is_bot:  # бот заполнил скрытое поле — делаем вид, что всё хорошо, и ничего не сохраняем
            return redirect("newsletter:sent")
        error = start_subscription(form.cleaned_data["email"], form.cleaned_data["region"], ip_hash(request))
        if not error:
            return redirect("newsletter:sent")
        form.add_error(None, error)
    return render(request, "newsletter/subscribe.html", {"form": form},
                  status=400 if request.method == "POST" else 200)


def sent(request):
    return render(request, "newsletter/sent.html")


@never_cache
def confirm(request, token):
    subscriber = get_object_or_404(Subscriber.objects.select_related("region"), token=token)
    just_confirmed = subscriber.status == Subscriber.Status.PENDING
    if just_confirmed:
        subscriber.status = Subscriber.Status.ACTIVE
        subscriber.confirmed_at = timezone.now()
        subscriber.unsubscribed_at = None
        subscriber.note = ""
        subscriber.save(update_fields=["status", "confirmed_at", "unsubscribed_at", "note"])
        mailer.send_welcome(subscriber)
    return render(request, "newsletter/confirmed.html", {"subscriber": subscriber, "just_confirmed": just_confirmed})


@never_cache
def manage(request, token):
    subscriber = get_object_or_404(Subscriber.objects.select_related("region"), token=token)
    form = ManageForm(request.POST or None, instance=subscriber)
    saved = False
    if request.method == "POST" and form.is_valid():
        form.save()
        saved = True
    return render(request, "newsletter/manage.html", {"subscriber": subscriber, "form": form, "saved": saved})


@csrf_exempt  # кнопка «Отписаться» в почтовых сервисах шлёт POST без cookie (RFC 8058)
@never_cache
def unsubscribe(request, token):
    subscriber = get_object_or_404(Subscriber, token=token)
    if request.method == "POST" and subscriber.status in (Subscriber.Status.ACTIVE, Subscriber.Status.PENDING):
        subscriber.stop(Subscriber.Status.UNSUBSCRIBED)
    # По GET только спрашиваем: ссылки из писем открывают и почтовые сканеры, отписывать ими нельзя.
    return render(request, "newsletter/unsubscribe.html", {
        "subscriber": subscriber,
        "done": subscriber.status == Subscriber.Status.UNSUBSCRIBED,
    })


@csrf_exempt
@require_POST
def resend_webhook(request):
    """Resend сообщает об отказах доставки и жалобах на спам — таким адресам больше не пишем."""
    if not resend.verify_webhook(request.headers, request.body, settings.RESEND_WEBHOOK_SECRET):
        return HttpResponse(status=403)
    try:
        event = json.loads(request.body)
        kind, data = event.get("type", ""), event.get("data") or {}
    except (ValueError, AttributeError):
        return HttpResponse(status=400)
    recipients = data.get("to") or []
    recipients = [recipients] if isinstance(recipients, str) else recipients
    emails = [str(e).strip().lower() for e in recipients]
    bounce = data.get("bounce") if isinstance(data.get("bounce"), dict) else {}
    if kind == "email.complained":
        status, note = Subscriber.Status.COMPLAINED, "жалоба на спам"
    elif kind == "email.bounced" and str(bounce.get("type", "")).lower() not in ("transient", "temporary"):
        status, note = Subscriber.Status.BOUNCED, str(bounce.get("message") or bounce.get("subType") or "отказ доставки")
    else:
        return HttpResponse(status=204)
    for subscriber in Subscriber.objects.filter(email__in=emails).exclude(status=Subscriber.Status.COMPLAINED):
        subscriber.stop(status, note)
        log.info("Рассылка: %s — %s", subscriber.email, note)
    return HttpResponse(status=204)


@staff_member_required
def preview(request):
    """Редактору: как выглядит письмо. ?kind=digest|alert|welcome|confirm, ?region=miami, ?format=txt."""
    kind = request.GET.get("kind", "digest")
    region = Region.objects.filter(slug=request.GET.get("region"), is_statewide=False).first()
    sample = Subscriber(email=request.user.email or "reader@example.com", region=region)
    if kind == "alert":
        articles = Article.objects.published().select_related("region", "topic").prefetch_related("sources")
        article = (articles.filter(pk=request.GET["article"]).first() if request.GET.get("article", "").isdigit()
                   else articles.filter(is_urgent=True).first() or articles.first())
        if not article:
            raise Http404("Нет опубликованных заметок")
        html, text = mailer.render_alert(article)
    elif kind in ("welcome", "confirm"):
        conf = mailer.SiteSettings.load()
        html, text = mailer.render(kind, {
            **mailer.base_context(conf, kind, "subscribe"), "subscriber": sample,
            "confirm_url": mailer.absolute(sample.get_confirm_url()), "already": False,
        })
    else:
        html, text = mailer.render_digest(digest_module.build(region, digest_module.collect()))
    if request.GET.get("format") == "txt":
        return HttpResponse(text, content_type="text/plain; charset=utf-8")
    return HttpResponse(html)
