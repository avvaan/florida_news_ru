"""Проверка, что e-mail похож на настоящий — без письма и подтверждения.

1. Синтаксис (валидатор Django).
2. Домен не из одноразовых почт (mailinator, 10minutemail…).
3. У домена есть почтовый сервер: DNS-запись MX, а если её нет — хотя бы A/AAAA (по RFC 5321 тогда почту
   принимает сам хост). Несуществующий домен (NXDOMAIN) или домен без адресов — не настоящий.

Запрос MX — короткий UDP-пакет к системному резолверу на стандартной библиотеке, без лишних зависимостей. Если DNS
недоступен (таймаут, сбой сети), адрес принимаем: из-за нашей неполадки читатель не должен оставаться без ответа.
Результат по домену кэшируется на сутки.
"""

from __future__ import annotations

import logging
import random
import socket
import struct

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

log = logging.getLogger(__name__)

DISPOSABLE = {
    "mailinator.com", "10minutemail.com", "10minutemail.net", "guerrillamail.com", "guerrillamail.net",
    "sharklasers.com", "grr.la", "yopmail.com", "yopmail.net", "temp-mail.org", "tempmail.com", "tempmail.net",
    "temp-mail.io", "tempmailo.com", "throwawaymail.com", "trashmail.com", "getnada.com", "nada.email",
    "dispostable.com", "maildrop.cc", "mailnesia.com", "mintemail.com", "fakeinbox.com", "emailondeck.com",
    "mohmal.com", "moakt.com", "tempail.com", "burnermail.io", "spamgourmet.com", "mailcatch.com",
    "example.com", "example.org", "example.net", "test.com",
}
TIMEOUT = 3.0
TYPE_MX = 15
NXDOMAIN = 3


def _nameserver() -> str:
    try:
        with open("/etc/resolv.conf") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 2 and parts[0] == "nameserver" and ":" not in parts[1]:
                    return parts[1]
    except OSError:
        pass
    return "1.1.1.1"


def _query(domain: str, qtype: int) -> tuple[int, int]:
    """(rcode, число записей в ответе). Бросает OSError при сбое сети."""
    qid = random.randint(0, 0xFFFF)
    header = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0)  # рекурсивный запрос, один вопрос
    qname = b"".join(bytes([len(p)]) + p for p in domain.encode("idna").split(b".") if p) + b"\x00"
    packet = header + qname + struct.pack(">HH", qtype, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(TIMEOUT)
        sock.sendto(packet, (_nameserver(), 53))
        while True:
            data, _ = sock.recvfrom(4096)
            if len(data) >= 12 and struct.unpack(">H", data[:2])[0] == qid:
                break
    flags, _qd, ancount = struct.unpack(">HHH", data[2:8])
    return flags & 0x0F, ancount


def _has_address(domain: str) -> bool:
    try:
        return bool(socket.getaddrinfo(domain, None))
    except (socket.gaierror, UnicodeError):
        return False


def domain_accepts_mail(domain: str) -> bool:
    key = f"imm:maildomain:{domain}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        rcode, answers = _query(domain, TYPE_MX)
    except (OSError, UnicodeError, struct.error) as exc:
        log.warning("emailcheck: DNS недоступен для %s: %s", domain, exc)
        return True  # не запоминаем: это наш сбой, а не плохой адрес
    ok = rcode != NXDOMAIN and (answers > 0 or _has_address(domain))
    cache.set(key, ok, 86400)
    return ok


def is_real(email: str) -> bool:
    email = (email or "").strip().lower()
    try:
        validate_email(email)
    except ValidationError:
        return False
    domain = email.rsplit("@", 1)[1].rstrip(".")
    if domain in DISPOSABLE or any(domain.endswith("." + d) for d in DISPOSABLE):
        return False
    return domain_accepts_mail(domain)
