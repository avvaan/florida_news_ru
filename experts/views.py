"""Публичные страницы раздела, форма вопроса и приглашение специалиста. Кабинет — в cabinet.py."""

from __future__ import annotations

import json
import logging
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import login
from django.core.paginator import Paginator
from django.db.models import Count, F, Prefetch, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from core import honeypot
from core.i18n import current_language
from immigration import accounts
from inbox.conf import email_ready
from lenta.forms import CodeForm

from . import codes, moderation
from .forms import AskForm
from .models import Answer, Article, ContactClick, Expert, Question, Topic

log = logging.getLogger(__name__)

SESSION_QUESTION = "experts_question"  # вопрос, для которого ждём код из письма
PER_IP_DAY = 5
PER_EMAIL_DAY = 3
PER_PAGE = 20


def visible_answers() -> Prefetch:
    return Prefetch("answers", queryset=Answer.objects.visible().select_related("expert"), to_attr="shown_answers")


def published_questions():
    return Question.objects.published().select_related("topic").prefetch_related(visible_answers()) \
        .order_by("-published_at")


def expert_cards(qs):
    return qs.annotate(
        n_answers=Count("answers", distinct=True, filter=Q(answers__is_hidden=False,
                                                          answers__question__status=Question.Status.ANSWERED)),
        n_articles=Count("articles", distinct=True, filter=Q(articles__status=Article.Status.PUBLISHED)),
    ).prefetch_related("topics")


# --- страницы -------------------------------------------------------------------------------

def index(request):
    experts = list(expert_cards(Expert.objects.active()))
    topics = list(Topic.objects.filter(experts__is_active=True).distinct())
    return render(request, "experts/index.html", {
        "experts": experts, "topics": topics, "questions": list(published_questions()[:8]),
        "articles": list(Article.objects.published().select_related("expert")[:6]),
        "can_ask": any(e.can_be_asked for e in experts),
    })


def topic(request, slug):
    item = get_object_or_404(Topic, slug=slug)
    experts = list(expert_cards(Expert.objects.active().filter(topics=item)))
    page_obj = Paginator(published_questions().filter(topic=item), PER_PAGE).get_page(request.GET.get("page") or 1)
    if not experts and not page_obj.paginator.count:
        raise Http404
    return render(request, "experts/topic.html", {
        "item": item, "experts": experts, "page_obj": page_obj, "questions": page_obj.object_list,
        "can_ask": any(e.can_be_asked for e in experts),
    })


def questions(request):
    page_obj = Paginator(published_questions(), PER_PAGE).get_page(request.GET.get("page") or 1)
    return render(request, "experts/questions.html", {
        "page_obj": page_obj, "questions": page_obj.object_list, "can_ask": Expert.objects.answering().exists()})


def expert(request, slug):
    item = get_object_or_404(Expert.objects.select_related("listing__category"), slug=slug)
    mine = request.user.is_authenticated and (request.user.is_staff or item.user_id == request.user.pk)
    if not item.is_active and not mine:
        raise Http404
    answered = published_questions().filter(answers__expert=item, answers__is_hidden=False).distinct()
    page_obj = Paginator(answered, PER_PAGE).get_page(request.GET.get("page") or 1)
    listing = item.listing if item.listing and item.listing.is_active else None
    return render(request, "experts/expert.html", {
        "item": item, "topics": item.topics.all(), "listing": listing, "is_preview": not item.is_active,
        "articles": item.articles.filter(status=Article.Status.PUBLISHED), "page_obj": page_obj,
        "questions": page_obj.object_list,
    })


def article(request, slug, pk, item_slug):
    item = get_object_or_404(Article.objects.select_related("expert"), pk=pk)
    mine = request.user.is_authenticated and (request.user.is_staff or item.expert.user_id == request.user.pk)
    live = item.status == Article.Status.PUBLISHED and item.expert.is_active
    if not live and not mine:
        raise Http404
    if request.path != item.get_absolute_url():
        return redirect(item.get_absolute_url(), permanent=live)
    show_new = bool(mine and item.has_revision and "novoe" in request.GET)
    return render(request, "experts/article.html", {
        "item": item, "expert": item.expert, "is_preview": not live or show_new,
        "title": item.edit_title if show_new else item.title, "text": item.edit_text if show_new else item.text,
        "others": Article.objects.published().filter(expert=item.expert).exclude(pk=item.pk)[:4],
    })


def question(request, pk, slug):
    item = get_object_or_404(published_questions(), pk=pk)
    if request.path != item.get_absolute_url():
        return redirect(item.get_absolute_url(), permanent=True)
    related = published_questions().filter(topic=item.topic).exclude(pk=item.pk)[:5]
    return render(request, "experts/question.html", {
        "item": item, "answers": item.shown_answers, "related": related,
        "can_ask": Expert.objects.answering().filter(topics=item.topic).exists(),
        "is_thin": sum(len(a.text) for a in item.shown_answers) < 250,
    })


# --- вопрос посетителя ------------------------------------------------------------------------

def _too_many(request, email: str) -> bool:
    day = Question.objects.filter(created_at__gte=timezone.now() - timedelta(hours=24))
    return day.filter(ip_hash=accounts.ip_hash(request)).count() >= PER_IP_DAY \
        or day.exclude(status=Question.Status.UNCONFIRMED).filter(email=email).count() >= PER_EMAIL_DAY


@never_cache
def ask(request):
    source = request.POST if request.method == "POST" else request.GET
    person = Expert.objects.answering().filter(slug=source.get("ekspert") or "").first()
    open_now = Expert.objects.answering().exists()
    known_email = request.user.email if request.user.is_authenticated else ""
    initial, only = {}, None
    if chosen := Topic.objects.filter(slug=source.get("tema") or "").first():
        initial["topic"] = chosen.pk
        if person is None and chosen.ask_whom and Expert.objects.answering().filter(topics=chosen).exists():
            only = chosen
    form = AskForm(request.POST or None, expert=person, only=only, known_email=known_email, initial=initial)
    if not email_ready() and not known_email:
        open_now = False
    if request.method == "POST" and open_now and form.is_valid():
        if honeypot.tripped(form):  # ловушка для ботов
            return redirect("experts:index")
        email = known_email or form.cleaned_data["email"]
        if _too_many(request, email):
            form.add_error(None, _("Сегодня вы уже задали несколько вопросов. Продолжим завтра."))
        elif not known_email and accounts.too_many_codes(email, request):
            form.add_error(None, _("Слишком много запросов кода. Попробуйте через 15 минут."))
        else:
            item = form.save(commit=False)
            item.expert, item.email, item.language = person, email, current_language()
            item.ip_hash = accounts.ip_hash(request)
            item.save()
            if known_email:  # адрес уже подтверждён входом на сайт
                moderation.start(item)
                return redirect(item.get_status_url())
            try:
                codes.send(email, request)
            except Exception:  # noqa: BLE001 — сбой почты не должен давать 500
                log.exception("Вопрос специалисту: код не отправлен")
                item.delete()
                form.add_error(None, _("Не получилось отправить письмо. Попробуйте позже."))
            else:
                request.session[SESSION_QUESTION] = str(item.token)
                return redirect("experts:ask-code")
    if person:
        people = [person]
    else:
        people = list(Expert.objects.answering().filter(topics=only)) if only else []
    return render(request, "experts/ask.html", {
        "people": people, "form": form, "expert": person, "only": only, "open_now": open_now, "known_email": known_email})


@never_cache
def ask_code(request):
    item = Question.objects.filter(token=request.session.get(SESSION_QUESTION),
                                   status=Question.Status.UNCONFIRMED).first()
    if item is None:
        return redirect("experts:ask")
    form = CodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if accounts.check_code(item.email, form.cleaned_data["code"]):
            request.session.pop(SESSION_QUESTION, None)
            moderation.start(item)
            return redirect(item.get_status_url())
        form.add_error("code", _("Код неверный или устарел. Отправьте вопрос ещё раз."))
    return render(request, "experts/ask_code.html", {"form": form, "email": item.email})


@never_cache
def status(request, token):
    """Личная страница автора: где сейчас вопрос. Адрес знает только он (ссылка из письма)."""
    item = get_object_or_404(Question.objects.select_related("topic", "expert").prefetch_related(visible_answers()),
                             token=token)
    if item.status == Question.Status.UNCONFIRMED:
        raise Http404
    can_withdraw = item.status not in (Question.Status.HIDDEN, Question.Status.REJECTED)
    if request.method == "POST" and can_withdraw:
        item.status = Question.Status.HIDDEN
        item.email = item.text = item.ip_hash = ""
        item.save(update_fields=["status", "email", "text", "ip_hash"])
        messages.success(request, _("Вопрос снят. Ваш e-mail и исходный текст удалены."))
        return redirect(item.get_status_url())
    return render(request, "experts/status.html", {
        "item": item, "can_withdraw": can_withdraw,
        "is_live": item.status == Question.Status.ANSWERED and bool(item.shown_answers)})


# --- приглашение --------------------------------------------------------------------------------

@never_cache
def invite(request, token):
    """Одноразовая ссылка из письма. Вход — только по кнопке (POST): почтовые сканеры сами открывают ссылки."""
    person = Expert.objects.filter(invite_token=token).first()
    if person is None or not person.invite_is_valid:
        return render(request, "experts/invite.html", {"expired": True}, status=404)
    if request.method == "POST":
        user = accounts.user_for(person.email)
        if Expert.objects.filter(user=user).exclude(pk=person.pk).exists() or user.is_staff:
            return render(request, "experts/invite.html", {"expired": True}, status=409)
        person.user, person.joined_at = user, timezone.now()
        person.renew_invite()
        person.invite_expires_at = None  # ссылка сработала — больше не действует
        person.save()
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        messages.success(request, _("Добро пожаловать! Начните с профиля: его увидят читатели."))
        return redirect("experts:cabinet-profile")
    return render(request, "experts/invite.html", {"expert": person})


# --- нажатия на контакты ------------------------------------------------------------------------

@csrf_exempt
@require_POST
def click(request):
    """Сигнал из static/js/experts.js: нажали на телефон, e-mail или сайт. Всегда 204."""
    from stats.tracking import bot_reason, rate_limited
    from stats.views import from_our_page

    done = HttpResponse(status=204)
    if len(request.body) > 500 or rate_limited(request) or not from_our_page(request) \
            or bot_reason(request.META.get("HTTP_USER_AGENT", "")):
        return done
    try:
        data = json.loads(request.body)
        pk, kind = int(data["e"]), str(data["k"])
    except (ValueError, KeyError, TypeError):
        return done
    person = Expert.objects.active().filter(pk=pk).first()
    if person is None or kind not in ContactClick.Kind.values:
        return done
    if request.user.is_authenticated and (request.user.is_staff or request.user.pk == person.user_id):
        return done  # себя и редакцию не считаем
    row, _created = ContactClick.objects.get_or_create(expert=person, date=timezone.localdate(), kind=kind)
    ContactClick.objects.filter(pk=row.pk).update(count=F("count") + 1)
    return done
