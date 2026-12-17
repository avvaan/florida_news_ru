import hashlib
import hmac
import logging
from datetime import timedelta

from django import forms
from django.conf import settings
from django.contrib.admin.views.decorators import staff_member_required
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from core.i18n import current_language
from immigration.accounts import client_ip
from news.models import Article, Region

from . import digest, guard, mailer
from .attribution import attribute
from .models import Mailing, Subscriber

log = logging.getLogger(__name__)

PER_IP_DAY = 5  # подписок с одного адреса в сутки: защита от того, кто вписывает чужие ящики
RESEND_AFTER = timedelta(minutes=10)


def cities():
    """Города для выбора в форме: «весь штат» — это пустой выбор, отдельной строкой его не показываем."""
    return Region.objects.filter(is_statewide=False)


class SubscribeForm(forms.Form):
    email = forms.EmailField(label=_("Ваш e-mail"), max_length=254)
    # Город необязателен: без него читатель получает выпуск по всей Флориде и может выбрать город позже.
    region = forms.ModelChoiceField(label=_("Ваш город"), queryset=Region.objects.none(), required=False)
    website = forms.CharField(required=False)  # ловушка для ботов: поле скрыто, человек его не заполняет
    key = forms.CharField(required=False, max_length=300)  # одноразовый ключ от newsletter.js (guard.py)
    vid = forms.CharField(required=False, max_length=64)  # код браузера из статистики — только чтобы найти источник


    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["region"].queryset = cities()


class ManageForm(forms.ModelForm):
    class Meta:
        model = Subscriber
        fields = ["region", "frequency", "urgent_alerts"]
        labels = {"region": _("Ваш город"), "frequency": _("Как часто присылать"),
                  "urgent_alerts": _("Присылать срочные письма: ураган, эвакуация")}
        widgets = {"frequency": forms.RadioSelect}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["region"].queryset = cities()
        self.fields["region"].empty_label = _("Вся Флорида")
        self.fields["region"].label_from_instance = lambda region: region.tr.name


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
            sub = Subscriber.objects.create(email=email, lang=current_language(), ip_hash=ip,
                                            region=form.cleaned_data["region"], **origin)
        if sub and not sub.is_active and (sub.confirm_sent_at is None or
                                          sub.confirm_sent_at < timezone.now() - RESEND_AFTER):
            if sub.unsubscribed_at:  # вернулся после отписки — снова через подтверждение, на то, что обещает форма
                sub.unsubscribed_at, sub.confirmed_at = None, None
                sub.frequency, sub.urgent_alerts = Subscriber.Frequency.DAILY, True
            # Город обновляем только у неподтверждённой подписки: у действующей его меняет сам читатель по
            # ссылке из письма, иначе чужой рукой через форму можно было бы переключить ему город.
            sub.region = form.cleaned_data["region"] or sub.region
            sub.save(update_fields=["unsubscribed_at", "confirmed_at", "region", "frequency", "urgent_alerts"])
            guard.count_letter()
            try:
                mailer.send_confirmation(sub)
            except Exception:  # noqa: BLE001 — почта временно недоступна: читатель увидит то же «проверьте ящик»
                log.exception("newsletter: письмо-подтверждение не ушло")
        form = SubscribeForm()
    return render(request, "newsletter/subscribe.html", {"form": form, "sent": sent})


def confirm(request, token):
    sub = get_object_or_404(Subscriber.objects.select_related("region"), token=token)
    if sub.confirmed_at is None or sub.unsubscribed_at:
        first_time = sub.confirmed_at is None
        sub.confirmed_at, sub.unsubscribed_at = timezone.now(), None
        sub.save(update_fields=["confirmed_at", "unsubscribed_at"])
        if first_time:
            try:
                mailer.send_welcome(sub)
            except Exception:  # noqa: BLE001 — подписка уже действует, приветствие не обязательно
                log.exception("newsletter: приветствие не ушло")
    return render(request, "newsletter/done.html", {"sub": sub, "action": "confirmed"})


def manage(request, token):
    """Настройки подписки по личной ссылке из письма: город, частота, срочные письма."""
    sub = get_object_or_404(Subscriber.objects.select_related("region"), token=token)
    form = ManageForm(request.POST or None, instance=sub)
    saved = False
    if request.method == "POST" and sub.is_active and form.is_valid():
        form.save()
        saved = True
    return render(request, "newsletter/manage.html", {"sub": sub, "form": form, "saved": saved})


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


@staff_member_required
def preview(request):
    """Редактору: как выглядит письмо. ?kind=daily|weekly|alert|welcome, ?region=miami, ?lang=uk, ?format=txt,
    ?notice=1 — со строкой для тех, кто подписывался на письмо раз в неделю."""
    kind = request.GET.get("kind", Mailing.Kind.DAILY)
    lang = "uk" if request.GET.get("lang") == "uk" else "ru"
    region = cities().filter(slug=request.GET.get("region")).first()
    if kind == Mailing.Kind.ALERT:
        articles = Article.objects.published().select_related("region", "topic").prefetch_related("sources")
        article = (articles.filter(pk=request.GET["article"]).first() if request.GET.get("article", "").isdigit()
                   else articles.filter(is_urgent=True).first() or articles.first())
        if not article:
            raise Http404("Нет опубликованных заметок")
        _subject, text, html = mailer.render_alert(article, lang)
    elif kind == "welcome":
        _subject, text = mailer.render_welcome(Subscriber(email=request.user.email or "reader@example.com",
                                                          lang=lang, region=region))
        html = ""
    else:
        kind = Mailing.Kind.WEEKLY if kind == Mailing.Kind.WEEKLY else Mailing.Kind.DAILY
        _subject, text, html = mailer.render_issue(digest.build(region, digest.collect(kind), lang), lang)
        notice = mailer.render_notice(lang) if request.GET.get("notice") else ("", "")
        sample = Subscriber(email="reader@example.com")
        text, html = mailer.personal(text, sample, notice), mailer.personal(html, sample, notice)
    if request.GET.get("format") == "txt" or not html:
        return HttpResponse(text, content_type="text/plain; charset=utf-8")
    return HttpResponse(html)
