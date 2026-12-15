"""Код подтверждения e-mail для вопроса. Хранение, срок и лимиты — общие с входом на сайт (immigration.accounts)."""

import secrets

from immigration import accounts
from immigration.models import LoginCode

from . import mail


def send(email: str, request) -> None:
    code = f"{secrets.randbelow(1_000_000):06d}"
    LoginCode.objects.filter(email=email, used=False).update(used=True)  # действует только последний код
    LoginCode.objects.create(email=email, code_hash=accounts.code_hash(email, code), ip_hash=accounts.ip_hash(request))
    mail.confirm_code(email, code)
