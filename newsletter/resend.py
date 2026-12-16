"""Клиент Resend (https://resend.com): отправка писем и проверка подписи вебхука.

Письма уходят пачками до 100 штук. Если Resend не принял пачку целиком (например, из-за одного
плохого адреса), её письма отправляются по одному — один адрес не останавливает остальные.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time

import requests
from django.conf import settings

from core.models import SiteSettings

log = logging.getLogger(__name__)

API_URL = "https://api.resend.com"
BATCH_SIZE = 100
PAUSE = 0.6        # секунд между запросами: у Resend лимит на число запросов в секунду
RETRIES = 3
TIMEOUT = 15       # секунд на запрос: три попытки должны уложиться в минуту ответа веб-сервера
WEBHOOK_TOLERANCE = 300  # секунд: вебхук старше не принимаем (защита от повтора чужого запроса)


class SendError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status

    @property
    def rejected(self) -> bool:
        """Resend отклонил сам запрос (а не был недоступен): повтор того же запроса не поможет."""
        return 400 <= self.status < 500 and self.status != 429

    @property
    def unauthorized(self) -> bool:
        return self.status in (401, 403)


def not_ready_reason(conf: SiteSettings | None = None) -> str:
    """Почему письма сейчас не уходят. Пусто — всё готово."""
    conf = conf or SiteSettings.load()
    if not conf.newsletter_enabled:
        return "рассылка выключена в настройках сайта"
    if not settings.RESEND_API_KEY:
        return "не задан RESEND_API_KEY"
    if not conf.newsletter_postal_address.strip():
        return "в настройках сайта нет почтового адреса для писем"
    return ""


def ready(conf: SiteSettings | None = None) -> bool:
    return not not_ready_reason(conf)


def _post(path: str, payload, key: str = "", retries: int = RETRIES) -> dict:
    headers = {
        "Authorization": f"Bearer {settings.RESEND_API_KEY}",
        "User-Agent": "FloridaRU/1.0",
    }
    if key:  # повтор запроса с тем же ключом Resend не отправляет второй раз
        headers["Idempotency-Key"] = key
    error = SendError("нет ответа")
    for attempt in range(retries):
        try:
            resp = requests.post(f"{API_URL}{path}", json=payload, headers=headers, timeout=TIMEOUT)
        except requests.RequestException as exc:
            error = SendError(f"сеть: {type(exc).__name__}")
        else:
            if resp.status_code < 400:
                try:
                    return resp.json()
                except ValueError:
                    return {}
            error = SendError(_error_text(resp), resp.status_code)
            if error.rejected:
                break
        if attempt < retries - 1:
            time.sleep(PAUSE * 2 * (attempt + 1))
    raise error


def _error_text(resp) -> str:
    try:
        data = resp.json()
    except ValueError:
        data = {}
    message = data.get("message") if isinstance(data, dict) else ""
    return f"Resend {resp.status_code}: {message or 'ошибка'}"[:300]


def _key(prefix: str, messages: list[dict]) -> str:
    """Ключ повтора зависит от состава пачки: та же пачка — тот же ключ, другая — другой."""
    if not prefix:
        return ""
    recipients = ",".join(sorted(to for m in messages for to in m["to"]))
    return f"{prefix}/{hashlib.sha256(recipients.encode()).hexdigest()[:32]}"


def send_many(messages: list[dict], key: str = "", *, quick: bool = False) -> list[str]:
    """Отправляет письма. Возвращает по строке на письмо: пусто — принято, иначе текст ошибки.

    quick — одна попытка без повторов: для писем, которых читатель ждёт на странице сайта.
    """
    results: list[str] = []
    for start in range(0, len(messages), BATCH_SIZE):
        chunk = messages[start:start + BATCH_SIZE]
        if start:
            time.sleep(PAUSE)
        results += _send_chunk(chunk, key, 1 if quick else RETRIES)
    return results


def _send_chunk(chunk: list[dict], key: str, retries: int) -> list[str]:
    if len(chunk) > 1:
        try:
            _post("/emails/batch", chunk, _key(key, chunk), retries)
            return [""] * len(chunk)
        except SendError as exc:
            if not exc.rejected or exc.unauthorized:
                return [str(exc)] * len(chunk)
            log.warning("Resend не принял пачку из %s писем (%s) — отправляю по одному", len(chunk), exc)
    results = []
    for n, message in enumerate(chunk):
        if n:
            time.sleep(PAUSE)
        try:
            _post("/emails", message, _key(key, [message]), retries)
            results.append("")
        except SendError as exc:
            results.append(str(exc))
            if exc.unauthorized:  # ключ не подходит — остальные письма постигнет то же
                return results + [str(exc)] * (len(chunk) - len(results))
    return results


def verify_webhook(headers, body: bytes, secret: str, now: float | None = None) -> bool:
    """Подпись вебхука Resend (формат Svix): HMAC-SHA256 от «id.время.тело» ключом из whsec_…"""
    msg_id, stamp, signatures = headers.get("svix-id"), headers.get("svix-timestamp"), headers.get("svix-signature")
    if not (secret and msg_id and stamp and signatures):
        return False
    try:
        if abs((now if now is not None else time.time()) - int(stamp)) > WEBHOOK_TOLERANCE:
            return False
        secret_bytes = base64.b64decode(secret.removeprefix("whsec_"))
    except ValueError:
        return False
    signed = f"{msg_id}.{stamp}.".encode() + body
    expected = base64.b64encode(hmac.new(secret_bytes, signed, hashlib.sha256).digest()).decode()
    return any(
        hmac.compare_digest(expected, part.split(",", 1)[1])
        for part in signatures.split() if part.startswith("v1,")
    )
