"""Вход по логину и паролю (в дополнение к коду на e-mail).

Логин хранится в Profile.login, пароль — обычный пароль пользователя Django. Учётки, созданные регистрацией,
называются «u:<логин>», поэтому никогда не совпадают с сотрудниками и с «r:<e-mail>». Сотрудники через
публичную форму не входят — только через админку. Неудачные попытки считаются в общем кэше (таблица в базе),
поэтому лимит один на все процессы сайта.
"""

from __future__ import annotations

import re

from django.contrib.auth import get_user_model
from django.core.cache import cache

from immigration.accounts import client_ip

LOGIN_PREFIX = "u:"
LOGIN_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,29}$")
RESERVED = {
    "admin", "administrator", "root", "support", "help", "info", "moderator", "moder", "staff", "editor",
    "redakciya", "redaktsiya", "redakcia", "tutflorida", "tut-florida", "florida", "system", "bot", "robot",
    "null", "none", "anonymous", "pelikan-pyotr", "lamantina-masha", "flamingo-fima", "pelican", "manatee",
    "flamingo", "agent", "api", "mail", "noreply", "no-reply", "webmaster", "security",
}

FAILS_PER_LOGIN = 10
FAILS_PER_IP = 30
SIGNUPS_PER_IP_DAY = 5
WINDOW = 15 * 60


def normalize(login: str) -> str:
    return (login or "").strip().lower()


def _bump(key: str, timeout: int) -> int:
    cache.add(key, 0, timeout)
    try:
        return cache.incr(key)
    except ValueError:  # ключ истёк между add и incr
        cache.set(key, 1, timeout)
        return 1


def _ip_key(request, what: str) -> str:
    import hashlib

    return f"lenta:{what}:" + hashlib.sha256(client_ip(request).encode()).hexdigest()[:24]


def locked(login: str, request) -> bool:
    return (cache.get(f"lenta:pwfail:{normalize(login)}", 0) >= FAILS_PER_LOGIN
            or cache.get(_ip_key(request, "pwfail-ip"), 0) >= FAILS_PER_IP)


def failed(login: str, request) -> None:
    _bump(f"lenta:pwfail:{normalize(login)}", WINDOW)
    _bump(_ip_key(request, "pwfail-ip"), WINDOW)


def forget_fails(login: str) -> None:
    cache.delete(f"lenta:pwfail:{normalize(login)}")


def signups_left(request) -> bool:
    return cache.get(_ip_key(request, "signup"), 0) < SIGNUPS_PER_IP_DAY


def signed_up(request) -> None:
    _bump(_ip_key(request, "signup"), 24 * 3600)


def check(login: str, password: str):
    """Пользователь по логину и паролю или None. Сотрудников и заблокированных не пускает."""
    from .models import Profile

    profile = Profile.objects.filter(login=normalize(login)).select_related("user").first()
    if profile is None:
        get_user_model()().set_password(password)  # то же время ответа, что и для существующего логина
        return None
    user = profile.user
    if not user.is_active or user.is_staff or user.is_superuser or profile.is_bot:
        return None
    return user if user.check_password(password) else None


def login_taken(login: str, exclude_user=None) -> bool:
    from .models import Profile

    qs = Profile.objects.filter(login=normalize(login))
    if exclude_user is not None:
        qs = qs.exclude(user=exclude_user)
    return qs.exists() or get_user_model().objects.filter(username=f"{LOGIN_PREFIX}{normalize(login)}") \
        .exclude(pk=getattr(exclude_user, "pk", None)).exists()


def mask_email(email: str) -> str:
    """name@example.com → n***@example.com: на странице кода после восстановления по логину."""
    local, _, domain = (email or "").partition("@")
    return f"{local[:1]}***@{domain}" if domain else "***"
