import logging
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import get_user_model, login, logout
from django.core.cache import cache
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from core import honeypot
from core.i18n import current_language
from experts.models import Expert
from inbox.conf import email_ready

from . import accounts, assistant
from .forms import AskForm, CodeForm, LoginForm, RegionForm
from .models import AssistantSettings, Question, Reader

log = logging.getLogger(__name__)

SESSION_EMAIL = "imm_login_email"
SESSION_CONSENT = "imm_login_consent"
SESSION_CHAT_EMAIL = "imm_chat_email"  # e-mail гостя: спрашиваем один раз за сессию
SESSION_CHAT_IDS = "imm_chat_ids"  # его вопросы: историю гостя показываем только по сессии, не по e-mail
HISTORY = 20
CONTEXT_TURNS = 3  # сколько прошлых реплик уходит в модель, чтобы можно было переспрашивать
CONTEXT_WINDOW = timedelta(hours=3)
IP_DAILY_FACTOR = 3  # с одного IP за день — не больше 3 дневных лимитов (смена e-mail не обходит лимит)


def _reader(user):
    return getattr(user, "reader", None) if user.is_authenticated else None


def _asker(request):
    """Кто спрашивает: вошедший (сотрудник или читатель со входом по коду) или гость по e-mail из сессии."""
    if request.user.is_authenticated:
        return request.user
    email = request.session.get(SESSION_CHAT_EMAIL)
    if not email:
        return None
    return get_user_model().objects.filter(username=f"{accounts.READER_PREFIX}{email}"[:150]).first()


def _conversation(request, asker):
    if request.user.is_authenticated:
        return Question.objects.filter(user=request.user)
    return Question.objects.filter(pk__in=request.session.get(SESSION_CHAT_IDS, []), user=asker)


def _ip_exceeded(request, conf) -> bool:
    if request.user.is_staff:
        return False
    key = f"imm:ip:{accounts.ip_hash(request)}:{timezone.localdate().isoformat()}"
    cache.add(key, 0, 86400)
    return cache.incr(key) > conf.daily_questions * IP_DAILY_FACTOR


@never_cache
def page(request):
    conf = AssistantSettings.load()
    user = request.user
    open_to_guests = conf.enabled and not user.is_authenticated
    allowed = assistant.can_use(user) or open_to_guests
    need_email = open_to_guests and not request.session.get(SESSION_CHAT_EMAIL)
    form = AskForm(request.POST or None, max_chars=conf.max_question_chars, need_email=need_email)
    if request.method == "POST":
        if not allowed:
            raise Http404
        if form.is_valid():
            if honeypot.tripped(form):  # ловушка для ботов
                return redirect("immigration:page")
            if need_email:
                email = form.cleaned_data["email"]
                asker = accounts.reader_for(email, request, consent=True)
                if form.cleaned_data.get("region"):
                    Reader.objects.filter(user=asker).update(region=form.cleaned_data["region"])
                request.session[SESSION_CHAT_EMAIL] = email
            else:
                asker = _asker(request)
            if asker is None:  # сессия устарела — спросим e-mail заново
                request.session.pop(SESSION_CHAT_EMAIL, None)
                return redirect("immigration:page")
            if _ip_exceeded(request, conf):
                messages.warning(request, assistant.text(current_language(), "limit_day", n=conf.daily_questions))
                return redirect(reverse("immigration:page") + "#chat")
            recent = _conversation(request, asker).filter(created_at__gte=timezone.now() - CONTEXT_WINDOW) \
                .exclude(kind__in=[Question.Kind.LIMIT, Question.Kind.ERROR]).order_by("-created_at")[:CONTEXT_TURNS]
            context = [{"q": q.question, "a": q.answer} for q in reversed(list(recent))]
            result = assistant.answer(asker, form.cleaned_data["question"], current_language(), history=context)
            if result.question is None:  # лимит: сообщение, вопрос не сохраняем
                messages.warning(request, result.answer)
                return redirect(reverse("immigration:page") + "#chat")
            if not user.is_authenticated:
                ids = request.session.get(SESSION_CHAT_IDS, [])
                request.session[SESSION_CHAT_IDS] = (ids + [result.question.pk])[-HISTORY:]
            return redirect(reverse("immigration:page") + f"#q-{result.question.pk}")
    asker = _asker(request)
    reader = _reader(asker) if asker else None
    history = list(_conversation(request, asker).order_by("-created_at")[:HISTORY])[::-1] if asker else []
    return render(request, "immigration/page.html", {
        "conf": conf, "allowed": allowed, "form": form, "history": history, "reader": reader,
        "need_email": need_email, "chat_email": request.session.get(SESSION_CHAT_EMAIL, ""),
        "closed_beta": not user.is_staff and not conf.enabled,
        "left_today": (max(conf.daily_questions - assistant.asked_today(asker), 0)
                       if allowed and asker and not user.is_staff else None),
        "lawyers_url": assistant.lawyers_page_url(), "eoir_url": assistant.EOIR_HELP_URL,
        "ask_lawyer": Expert.objects.answering().filter(topics__slug="immigraciya").exists(),
    })


@require_POST
def forget_email(request):
    """«Сменить e-mail»: гость начинает разговор заново."""
    request.session.pop(SESSION_CHAT_EMAIL, None)
    request.session.pop(SESSION_CHAT_IDS, None)
    return redirect("immigration:page")


@never_cache
def login_start(request):
    if not email_ready():
        messages.error(request, _("Вход для читателей пока не настроен. Загляните позже."))
        return redirect("immigration:page")
    form = LoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        email = accounts.normalize(form.cleaned_data["email"])
        if honeypot.tripped(form):  # ловушка для ботов
            return redirect("immigration:login-code")
        if accounts.is_staff_email(email):
            # Сотрудники входят через админку. Отвечаем так же, как всем, — чтобы по форме нельзя было узнать,
            # какой адрес принадлежит сотруднику; письмо не отправляем.
            request.session[SESSION_EMAIL] = email
            return redirect("immigration:login-code")
        if accounts.too_many_codes(email, request):
            form.add_error(None, _("Слишком много запросов кода. Попробуйте через 15 минут."))
        else:
            try:
                accounts.send_code(email, request)
            except Exception:  # noqa: BLE001 — сбой почты не должен давать 500
                log.exception("Код входа не отправлен")
                form.add_error(None, _("Не получилось отправить письмо. Попробуйте позже."))
            else:
                request.session[SESSION_EMAIL] = email
                request.session[SESSION_CONSENT] = True
                return redirect("immigration:login-code")
    return render(request, "immigration/login.html", {"form": form})


@never_cache
def login_code(request):
    email = request.session.get(SESSION_EMAIL)
    if not email:
        return redirect("immigration:login")
    form = CodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if accounts.check_code(email, form.cleaned_data["code"]):
            user = accounts.reader_for(email, request, consent=bool(request.session.get(SESSION_CONSENT)))
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            request.session.pop(SESSION_EMAIL, None)
            request.session.pop(SESSION_CONSENT, None)
            return redirect("immigration:page")
        form.add_error("code", _("Код неверный или устарел. Запросите новый."))
    return render(request, "immigration/code.html", {"form": form, "email": email})


@require_POST
def logout_view(request):
    logout(request)
    return redirect("immigration:page")


@require_POST
def set_region(request):
    reader = _reader(request.user)
    form = RegionForm(request.POST)
    if isinstance(reader, Reader) and form.is_valid():
        reader.region = form.cleaned_data["region"]
        reader.save(update_fields=["region"])
    return redirect("immigration:page")


@require_POST
def feedback(request, pk):
    asker = _asker(request)
    if asker is None:
        raise Http404
    question = get_object_or_404(_conversation(request, asker), pk=pk)
    value = request.POST.get("value")
    if value in ("1", "-1"):
        question.feedback = int(value)
        question.save(update_fields=["feedback"])
    return redirect(reverse("immigration:page") + f"#q-{pk}")


@never_cache
def delete_account(request):
    """Читатель сам удаляет аккаунт: вместе с ним удаляются вопросы, ответы и согласие."""
    if not request.user.is_authenticated or request.user.is_staff:
        return redirect("immigration:page")
    if request.method == "POST" and request.POST.get("confirm") == "yes":
        user = request.user
        logout(request)
        user.delete()
        messages.success(request, _("Аккаунт и вся история вопросов удалены."))
        return redirect("immigration:page")
    return render(request, "immigration/delete.html")


@never_cache
@require_POST
def delete_history(request):
    asker = _asker(request)
    if asker is not None:
        _conversation(request, asker).delete()
        request.session.pop(SESSION_CHAT_IDS, None)
        messages.success(request, _("История вопросов удалена."))
    return redirect("immigration:page")
