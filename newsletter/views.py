import hashlib
import hmac
import logging
from datetime import timedelta

from django import forms
from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from core.i18n import current_language
from immigration.accounts import client_ip

from . import guard, mailer
from .attribution import attribute
from .models import Subscriber

log = logging.getLogger(__name__)

PER_IP_DAY = 5  # подписок с одного адреса в сутки: защита от того, кто вписывает чужие ящики
RESEND_AFTER = timedelta(minutes=10)


class SubscribeForm(forms.Form):
    email = forms.EmailField(label=_("Ваш e-mail"), max_length=254)
    website = forms.CharField(required=False)  # ловушка для ботов: поле скрыто, человек его не заполняет
    key = forms.CharField(required=False, max_length=300)  # одноразовый ключ от newsletter.js (guard.py)
    vid = forms.CharField(required=False, max_length=64)  # код браузера из статистики — только чтобы найти источник


def ip_hash(request) -> str:
    return hmac.new(settings.SECRET_KEY.encode(), f"newsletter:{client_ip(request)}".encode(),
                    hashlib.sha256).hexdigest()[:32]


@require_POST
def form_key(request):
    """Одноразовый ключ для формы: его запрашивает newsletter.js, когда читатель начал заполнять форму."""
    return JsonResponse({"key": guard.make_key()})


def subscribe(request):
    """Страница рассылки и приём формы (форма есть и в подвале заметок). Ответ один и тот же, подписан ли адрес
    уже или нет, — по форме нельзя узнать, кто из читателей подписан."""
    form = SubscribeForm(request.POST or None)
    sent = False
    if request.method == "POST" and form.is_valid():
        sent = True
        if form.cleaned_data["website"]:
            return render(request, "newsletter/subscribe.html", {"form": SubscribeForm(), "sent": sent})
        # Отказ показываем словами и оставляем адрес в форме: живой читатель просто нажмёт кнопку ещё раз
        if reason := guard.refusal(request, form.cleaned_data["key"]):
            log.warning("newsletter: подписка отклонена: %s", reason)
            return render(request, "newsletter/subscribe.html", {"form": form, "problem": "check"})
        if not guard.letters_left():
            return render(request, "newsletter/subscribe.html", {"form": form, "problem": "limit"})
        email = form.cleaned_data["email"].strip().lower()
        ip = ip_hash(request)
        recent = Subscriber.objects.filter(ip_hash=ip, created_at__gte=timezone.now() - timedelta(days=1)).count()
        sub = Subscriber.objects.filter(email=email).first()
        if sub is None and recent < PER_IP_DAY:
            try:
                origin = attribute(request, form.cleaned_data["vid"])
            except Exception:  # noqa: BLE001 — источник полезен, но подписка важнее
                log.exception("newsletter: источник подписки не определён")
                origin = {}
            sub = Subscriber.objects.create(email=email, lang=current_language(), ip_hash=ip, **origin)
        if sub and not sub.is_active and (sub.confirm_sent_at is None or
                                          sub.confirm_sent_at < timezone.now() - RESEND_AFTER):
            if sub.unsubscribed_at:  # вернулся после отписки — снова через подтверждение
                sub.unsubscribed_at, sub.confirmed_at = None, None
                sub.save(update_fields=["unsubscribed_at", "confirmed_at"])
            guard.count_letter()
            try:
                mailer.send_confirmation(sub)
            except Exception:  # noqa: BLE001 — почта временно недоступна: читатель увидит то же «проверьте ящик»
                log.exception("newsletter: письмо-подтверждение не ушло")
        form = SubscribeForm()
    return render(request, "newsletter/subscribe.html", {"form": form, "sent": sent})


def confirm(request, token):
    sub = get_object_or_404(Subscriber, token=token)
    if sub.confirmed_at is None or sub.unsubscribed_at:
        sub.confirmed_at, sub.unsubscribed_at = timezone.now(), None
        sub.save(update_fields=["confirmed_at", "unsubscribed_at"])
    return render(request, "newsletter/done.html", {"sub": sub, "action": "confirmed"})


@csrf_exempt  # «Отписаться» в почтовом клиенте (RFC 8058) шлёт POST без нашей cookie
def unsubscribe(request, token):
    sub = get_object_or_404(Subscriber, token=token)
    if request.method == "POST":
        if sub.unsubscribed_at is None:
            sub.unsubscribed_at = timezone.now()
            sub.save(update_fields=["unsubscribed_at"])
        return render(request, "newsletter/done.html", {"sub": sub, "action": "unsubscribed"})
    # GET только спрашивает: почтовые сканеры открывают ссылки из писем и не должны отписывать читателя
    return render(request, "newsletter/done.html", {"sub": sub, "action": "ask"})
