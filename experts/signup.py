"""Анкета нового специалиста по одноразовой ссылке редакции: анкета → код из письма → кабинет.

Код обязателен: кабинет привязан к e-mail, и без проверки можно было бы войти в чужую учётную запись.
На сайте страница специалиста появится, когда редакция включит «показывать на сайте».
"""

from __future__ import annotations

import logging

from django.contrib import messages
from django.contrib.auth import login
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache

from immigration import accounts
from lenta.forms import CodeForm

from . import mail
from .forms import SignupForm
from .models import Expert, Invitation

log = logging.getLogger(__name__)

SESSION_SIGNUP = "experts_signup"  # {"token": …, "data": анкета}, пока ждём код


def _open(token: str) -> Invitation | None:
    item = Invitation.objects.filter(token=token).first()
    return item if item and item.is_open else None


def _closed(request):
    return render(request, "experts/invite.html", {"expired": True}, status=404)


def _saved(request, token: str) -> dict | None:
    saved = request.session.get(SESSION_SIGNUP) or {}
    return saved.get("data") if saved.get("token") == token else None


@never_cache
def start(request, token):
    if _open(token) is None:
        return _closed(request)
    form = SignupForm(request.POST or None, initial=_saved(request, token) or {})
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"]
        if accounts.too_many_codes(email, request):
            form.add_error(None, _("Слишком много запросов кода. Попробуйте через 15 минут."))
        else:
            try:
                accounts.send_code(email, request, where=_("в кабинет специалиста TutFlorida"))
            except Exception:  # noqa: BLE001 — сбой почты не должен давать 500
                log.exception("Анкета специалиста: код не отправлен")
                form.add_error(None, _("Не получилось отправить письмо. Попробуйте позже."))
            else:
                request.session[SESSION_SIGNUP] = {"token": token, "data": form.for_session()}
                return redirect("experts:signup-code", token=token)
    return render(request, "experts/signup.html", {"form": form}, status=400 if form.errors else 200)


@never_cache
def confirm(request, token):
    if _open(token) is None:
        return _closed(request)
    data = _saved(request, token)
    if data is None:
        return redirect("experts:signup", token=token)
    form = CodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if not accounts.check_code(data["email"], form.cleaned_data["code"]):
            form.add_error("code", _("Код неверный или устарел. Запросите новый."))
        else:
            expert = create(token, data)
            if expert is None:  # пока ждали код, ссылку или адрес уже использовали
                return _closed(request)
            login(request, expert.user, backend="django.contrib.auth.backends.ModelBackend")
            request.session.pop(SESSION_SIGNUP, None)
            mail.editor_new_expert(expert)
            messages.success(request, _("Кабинет создан. Добавьте фото и расскажите о себе: редакция проверит "
                                        "страницу и откроет её для читателей."))
            return redirect("experts:cabinet-profile")
    return render(request, "experts/signup_code.html", {"form": form, "email": data["email"], "token": token})


@transaction.atomic
def create(token: str, data: dict) -> Expert | None:
    invitation = Invitation.objects.select_for_update().filter(token=token).first()
    if invitation is None or not invitation.is_open or Expert.objects.filter(email=data["email"]).exists():
        return None
    user = accounts.user_for(data["email"])
    if user.is_staff or Expert.objects.filter(user=user).exists():
        return None
    now = timezone.now()
    fields = {k: v for k, v in data.items() if k not in ("topics", "show_email")}
    expert = Expert.objects.create(**fields, user=user, joined_at=now)
    expert.topics.set(data["topics"])
    invitation.expert, invitation.used_at = expert, now
    invitation.save(update_fields=["expert", "used_at"])
    return expert
