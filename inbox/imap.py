"""Чтение ящика по IMAP: папки, список писем, письмо целиком, флаги, перенос, удаление.

Письма не копируются в базу сайта: в админке всегда то же, что в самом ящике (и в почтовой программе
на телефоне). Чтобы страницы открывались быстро, вход на сервер переиспользуется (одно соединение
на процесс, пока им пользуются), а список папок и только что открытое письмо коротко живут в кэше.
"""

from __future__ import annotations

import base64
import contextlib
import email
import hashlib
import imaplib
import re
import socket
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from email import policy
from email.utils import getaddresses, parsedate_to_datetime

from django.core.cache import cache
from django.utils import timezone

TIMEOUT = 25
POOL_IDLE = 15 * 60  # секунд: дольше простаивавшее соединение закрываем (Zoho держит до 30 минут)
POOL_CHECK_AFTER = 20  # секунд простоя, после которых перед повторным использованием шлём NOOP
NOOP_TIMEOUT = 4  # молча оборванное соединение не должно держать страницу 25 секунд
FOLDERS_TTL = 60
RAW_TTL = 15 * 60
RAW_MAX = 4 * 1024 * 1024  # письма крупнее в кэш не кладём
HEADER_FIELDS = "FROM TO CC SUBJECT DATE MESSAGE-ID CONTENT-TYPE"


class MailError(Exception):
    """Понятная редактору ошибка почтового сервера."""


# --- замер: сколько занял каждый шаг (видно внизу страницы почты) ---------------------------------------

_steps: ContextVar[list | None] = ContextVar("inbox_steps", default=None)


def start_timing() -> None:
    _steps.set([])


def timings() -> list[tuple[str, float]]:
    """[(шаг, секунды)], одинаковые шаги сложены."""
    out: dict[str, float] = {}
    for label, sec in _steps.get() or []:
        out[label] = out.get(label, 0.0) + sec
    return list(out.items())


@contextlib.contextmanager
def step(label: str):
    started = time.monotonic()
    try:
        yield
    finally:
        rec = _steps.get()
        if rec is not None:
            rec.append((label, time.monotonic() - started))


# --- имена папок: «модифицированный UTF-7» из RFC 3501 -------------------------------------------------


def utf7_decode(name: str) -> str:
    def repl(m):
        chunk = m.group(1)
        if not chunk:
            return "&"
        data = chunk.replace(",", "/")
        data += "=" * (-len(data) % 4)
        return base64.b64decode(data).decode("utf-16-be")

    return re.sub(r"&([^-]*)-", repl, name)


def utf7_encode(name: str) -> str:
    out, buf = [], []

    def flush():
        if buf:
            data = base64.b64encode("".join(buf).encode("utf-16-be")).decode().rstrip("=").replace("/", ",")
            out.append(f"&{data}-")
            buf.clear()

    for ch in name:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def quote(name: str) -> str:
    raw = utf7_encode(name)
    return '"' + raw.replace("\\", "\\\\").replace('"', '\\"') + '"'


# --- данные ---------------------------------------------------------------------------------------------

SPECIAL = {"\\Sent": "sent", "\\Trash": "trash", "\\Drafts": "drafts", "\\Junk": "spam", "\\Archive": "archive"}
BY_NAME = {"sent": "sent", "sent mail": "sent", "sent items": "sent", "отправленные": "sent",
           "trash": "trash", "deleted items": "trash", "корзина": "trash", "удаленные": "trash",
           "drafts": "drafts", "черновики": "drafts", "spam": "spam", "junk": "spam", "спам": "spam",
           "archive": "archive", "архив": "archive"}
TITLES = {"inbox": "Входящие", "sent": "Отправленные", "drafts": "Черновики", "spam": "Спам",
          "trash": "Корзина", "archive": "Архив"}
ORDER = ["inbox", "drafts", "sent", "archive", "spam", "trash"]


@dataclass
class Folder:
    name: str  # как на сервере, уже раскодированное
    role: str = ""  # inbox / sent / trash / drafts / spam / archive / ""
    unseen: int = 0
    total: int = 0
    selectable: bool = True

    @property
    def title(self) -> str:
        return TITLES.get(self.role) or self.name.rsplit("/", 1)[-1]

    @property
    def sort_key(self):
        return (ORDER.index(self.role) if self.role in ORDER else len(ORDER), self.name.lower())


@dataclass
class Summary:
    uid: int
    sender: str = ""
    sender_email: str = ""
    to: str = ""
    subject: str = ""
    date: datetime | None = None
    size: int = 0
    seen: bool = False
    flagged: bool = False
    answered: bool = False
    has_attachments: bool = False


@dataclass
class Attachment:
    index: int
    filename: str
    content_type: str
    size: int
    content_id: str = ""
    inline: bool = False


@dataclass
class Message:
    uid: int
    folder: str
    subject: str = ""
    sender: str = ""
    sender_email: str = ""
    to: list[tuple[str, str]] = field(default_factory=list)
    cc: list[tuple[str, str]] = field(default_factory=list)
    reply_to: list[tuple[str, str]] = field(default_factory=list)
    date: datetime | None = None
    message_id: str = ""
    references: str = ""
    text: str = ""
    html: str = ""
    attachments: list[Attachment] = field(default_factory=list)
    seen: bool = True
    flagged: bool = False
    answered: bool = False
    was_unseen: bool = False  # до открытия было непрочитанным
    raw: bytes = b""

    @property
    def to_line(self) -> str:
        return ", ".join(addr_label(n, a) for n, a in self.to)

    @property
    def cc_line(self) -> str:
        return ", ".join(addr_label(n, a) for n, a in self.cc)


def addr_label(name: str, addr: str) -> str:
    return f"{name} <{addr}>" if name else addr


# --- разбор писем ---------------------------------------------------------------------------------------


def _str(value) -> str:
    return str(value or "").strip()


def _date(value) -> datetime | None:
    try:
        dt = parsedate_to_datetime(str(value))
    except (TypeError, ValueError, IndexError):
        return None
    if dt is None:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return timezone.localtime(dt)


def _addresses(msg, header: str) -> list[tuple[str, str]]:
    values = msg.get_all(header, [])
    try:
        return [(n, a) for n, a in getaddresses([str(v) for v in values]) if a]
    except Exception:  # noqa: BLE001 — кривой заголовок не должен ломать письмо
        return []


def _first(msg, header: str) -> tuple[str, str]:
    found = _addresses(msg, header)
    return found[0] if found else ("", _str(msg.get(header)))


def _flags(meta: bytes) -> set[str]:
    m = re.search(rb"FLAGS \(([^)]*)\)", meta)
    return set(m.group(1).decode(errors="replace").split()) if m else set()


def _records(data) -> list[tuple[bytes, bytes]]:
    """Ответ FETCH → [(служебная часть, литерал)]. Часть серверов шлёт FLAGS после литерала — склеиваем."""
    out: list[list] = []
    for item in data or []:
        if isinstance(item, tuple):
            out.append([item[0], item[1]])
        elif isinstance(item, bytes) and out:
            out[-1][0] += b" " + item
    return [(meta, lit) for meta, lit in out]


def _payload_text(part) -> str:
    try:
        content = part.get_content()
    except (LookupError, ValueError, AssertionError):
        payload = part.get_payload(decode=True) or b""
        content = payload.decode("utf-8", errors="replace")
    if isinstance(content, bytes):
        content = content.decode("utf-8", errors="replace")
    return content


def parse(raw: bytes, uid: int = 0, folder: str = "INBOX") -> Message:
    msg = email.message_from_bytes(raw, policy=policy.default)
    name, addr = _first(msg, "From")
    out = Message(uid=uid, folder=folder, subject=_str(msg.get("Subject")), sender=name, sender_email=addr,
                  to=_addresses(msg, "To"), cc=_addresses(msg, "Cc"), reply_to=_addresses(msg, "Reply-To"),
                  date=_date(msg.get("Date")), message_id=_str(msg.get("Message-ID")),
                  references=_str(msg.get("References")), raw=raw)
    index = 0
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        disposition = part.get_content_disposition()
        filename = part.get_filename()
        if disposition != "attachment" and not filename and ctype == "text/plain" and not out.text:
            out.text = _payload_text(part)
            continue
        if disposition != "attachment" and not filename and ctype == "text/html" and not out.html:
            out.html = _payload_text(part)
            continue
        if ctype.startswith("text/") and disposition != "attachment" and not filename:
            continue  # вторая текстовая часть (подпись и т. п.) — не вложение
        payload = part.get_payload(decode=True) or b""
        cid = _str(part.get("Content-ID")).strip("<>")
        out.attachments.append(Attachment(
            index=index, filename=filename or f"вложение-{index + 1}", content_type=ctype, size=len(payload),
            content_id=cid, inline=bool(cid) and disposition != "attachment",
        ))
        index += 1
    return out


def attachment_payload(raw: bytes, index: int) -> tuple[Attachment, bytes] | None:
    msg = email.message_from_bytes(raw, policy=policy.default)
    parsed = parse(raw)
    if index >= len(parsed.attachments):
        return None
    meta = parsed.attachments[index]
    i = 0
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype, disposition, filename = part.get_content_type(), part.get_content_disposition(), part.get_filename()
        if disposition != "attachment" and not filename and ctype.startswith("text/"):
            continue
        if i == index:
            return meta, part.get_payload(decode=True) or b""
        i += 1
    return None


def html_to_text(html: str) -> str:
    """Грубый текст из HTML — для цитаты в ответе, когда в письме нет текстовой части."""
    import html as htmllib

    text = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", "", html)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</h\d>|</li>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = htmllib.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()


# --- соединение ----------------------------------------------------------------------------------------


def _check(result, what: str):
    typ, data = result
    if typ != "OK":
        detail = b" ".join(d for d in data if isinstance(d, bytes)).decode(errors="replace")
        raise MailError(f"{what}: сервер ответил {typ} {detail}".strip())
    return data


# --- одно соединение на процесс --------------------------------------------------------------------
# Вход по TLS на Zoho — самая долгая часть запроса (секунда и больше). Соединение после запроса не
# закрываем, а оставляем следующему: страница письма, его HTML в рамке, вложения идут без нового входа.

_pool: dict[tuple, tuple[imaplib.IMAP4, float]] = {}
_pool_lock = threading.Lock()


def _account_key(ms) -> tuple:
    secret = hashlib.sha256(f"{ms.address}\0{ms.password}".encode()).hexdigest()
    return ms.imap_host, int(ms.imap_port), ms.address.lower(), secret


def _logout(conn) -> None:
    try:
        conn.logout()
    except (imaplib.IMAP4.error, OSError, AttributeError):
        pass


def _take(key):
    with _pool_lock:
        item = _pool.pop(key, None)
    if item is None:
        return None
    conn, last = item
    idle = time.monotonic() - last
    if idle > POOL_IDLE:
        _logout(conn)
        return None
    if idle > POOL_CHECK_AFTER:
        sock = getattr(conn, "sock", None)
        try:
            with step("проверка связи"):
                if sock is not None:
                    sock.settimeout(NOOP_TIMEOUT)
                typ, _ = conn.noop()
                if sock is not None:
                    sock.settimeout(TIMEOUT)
        except (imaplib.IMAP4.error, OSError, AttributeError):
            typ = "BAD"
        if typ != "OK":
            _logout(conn)
            return None
    return conn


def _give(key, conn) -> None:
    with _pool_lock:
        stale = [k for k in _pool if k != key] + ([key] if key in _pool else [])
        old = [_pool.pop(k)[0] for k in stale]
        _pool[key] = (conn, time.monotonic())
    for c in old:
        _logout(c)


def drop_pool() -> None:
    """Закрыть сохранённое соединение (смена настроек, тесты)."""
    with _pool_lock:
        old = [c for c, _ in _pool.values()]
        _pool.clear()
    for c in old:
        _logout(c)


# --- короткий кэш: папки и сырое письмо -------------------------------------------------------------


def _cache_id(ms) -> str:
    return hashlib.sha256(f"{ms.imap_host}|{ms.address.lower()}".encode()).hexdigest()[:16]


def _folders_key(ms) -> str:
    return f"inbox:folders:{_cache_id(ms)}"


def _raw_key(ms, folder: str, uid: int) -> str:
    digest = hashlib.sha256(f"{folder}\0{uid}".encode()).hexdigest()[:24]
    return f"inbox:raw:{_cache_id(ms)}:{digest}"


def cached_folders(ms) -> list[Folder] | None:
    try:
        return cache.get(_folders_key(ms))
    except Exception:  # noqa: BLE001 — кэш не должен ломать почту
        return None


def forget_folders(ms) -> None:
    with contextlib.suppress(Exception):  # кэш не должен ломать почту
        cache.delete(_folders_key(ms))


def note_read(ms, folder: str) -> None:
    """Письмо из папки только что прочитано: −1 к счётчику в кэше, без нового опроса сервера."""
    found = cached_folders(ms)
    if not found:
        return
    for f in found:
        if f.name == folder and f.unseen > 0:
            f.unseen -= 1
    with contextlib.suppress(Exception):  # кэш не должен ломать почту
        cache.set(_folders_key(ms), found, FOLDERS_TTL)


def cached_raw(ms, folder: str, uid: int) -> bytes | None:
    try:
        return cache.get(_raw_key(ms, folder, uid))
    except Exception:  # noqa: BLE001
        return None


def remember_raw(ms, folder: str, uid: int, raw: bytes) -> None:
    if not raw or len(raw) > RAW_MAX:
        return
    with contextlib.suppress(Exception):  # кэш не должен ломать почту
        cache.set(_raw_key(ms, folder, uid), raw, RAW_TTL)


class Mailbox:
    """with Mailbox(ms) as box: box.folders() …"""

    def __init__(self, ms):
        self.ms = ms
        self.conn: imaplib.IMAP4_SSL | None = None
        self.selected: str | None = None
        self._folders: list[Folder] | None = None
        self._key: tuple | None = None
        self._broken = False

    def __enter__(self) -> Mailbox:
        if not self.ms.can_read:
            raise MailError("Почта не настроена: укажите адрес, пароль и IMAP-сервер в настройках почты.")
        self._key = _account_key(self.ms)
        self.conn = _take(self._key)
        if self.conn is not None:
            return self
        try:
            with step("подключение"):
                self.conn = imaplib.IMAP4_SSL(self.ms.imap_host, self.ms.imap_port, timeout=TIMEOUT)
        except (OSError, socket.timeout, imaplib.IMAP4.error) as exc:
            raise MailError(f"Не удалось подключиться к {self.ms.imap_host}:{self.ms.imap_port} — {exc}") from exc
        try:
            with step("вход"):
                self.conn.login(self.ms.address, self.ms.password)
        except imaplib.IMAP4.error as exc:
            self._close()
            raise MailError(f"Сервер не принял логин или пароль ({exc}). Для Zoho нужен пароль приложения "
                            "и включённый доступ по IMAP.") from exc
        return self

    def __exit__(self, exc_type, exc, tb):
        # MailError — сервер вежливо ответил NO, соединение исправно; прочие ошибки (обрыв, таймаут) — нет
        healthy = exc_type is None or issubclass(exc_type, MailError)
        if self.conn is not None and healthy and not self._broken:
            conn, self.conn = self.conn, None
            _give(self._key, conn)
            return
        self._close()

    def _close(self):
        if not self.conn:
            return
        try:
            if self.selected:
                self.conn.close()
        except (imaplib.IMAP4.error, OSError):
            pass
        try:
            self.conn.logout()
        except (imaplib.IMAP4.error, OSError):
            pass
        self.conn = None

    # --- папки ---

    def folders(self, counts: bool = True, fresh: bool = False) -> list[Folder]:
        """Папки со счётчиками. Без fresh берём из кэша (минута): опрос каждой папки — по запросу на папку."""
        if self._folders is not None and not fresh:
            return self._folders
        if not fresh and (hit := cached_folders(self.ms)) is not None:
            self._folders = hit
            return hit
        try:
            with step("папки"):
                data = _check(self.conn.list(), "Список папок")
        except (imaplib.IMAP4.abort, OSError) as exc:
            self._broken = True
            raise MailError(f"Связь с почтовым сервером оборвалась ({exc}). Обновите страницу.") from exc
        found = []
        for line in data:
            if not line:
                continue
            if isinstance(line, tuple):  # имя пришло литералом
                line = line[0] + b'"' + line[1] + b'"'
            m = re.match(rb'\((?P<flags>[^)]*)\) (?P<delim>"[^"]*"|NIL) (?P<name>.+)$', line)
            if not m:
                continue
            flags = m.group("flags").decode(errors="replace").split()
            raw = m.group("name").decode(errors="replace").strip()
            if raw.startswith('"') and raw.endswith('"'):
                raw = raw[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            name = utf7_decode(raw)
            role = "inbox" if name.upper() == "INBOX" else ""
            for flag in flags:
                role = role or SPECIAL.get(flag, "")
            role = role or BY_NAME.get(name.rsplit("/", 1)[-1].lower(), "")
            found.append(Folder(name=name, role=role, selectable="\\Noselect" not in flags
                                and "\\NonExistent" not in flags))
        # одна папка на роль: вторую «Sent» показываем под своим именем
        seen_roles = set()
        for f in sorted(found, key=lambda f: (f.role != "", f.name != f.name.upper())):
            if f.role and f.role in seen_roles:
                f.role = ""
            elif f.role:
                seen_roles.add(f.role)
        if counts:
            for f in found:
                if not f.selectable:
                    continue
                try:
                    with step("счётчики папок"):
                        typ, data = self.conn.status(quote(f.name), "(MESSAGES UNSEEN)")
                except (imaplib.IMAP4.error, OSError):
                    continue
                if typ == "OK" and data and data[0]:
                    text = data[0].decode(errors="replace") if isinstance(data[0], bytes) else str(data[0])
                    if m := re.search(r"MESSAGES (\d+)", text):
                        f.total = int(m.group(1))
                    if m := re.search(r"UNSEEN (\d+)", text):
                        f.unseen = int(m.group(1))
        self._folders = sorted(found, key=lambda f: f.sort_key)
        if counts:
            with contextlib.suppress(Exception):  # кэш не должен ломать почту
                cache.set(_folders_key(self.ms), self._folders, FOLDERS_TTL)
        return self._folders

    def folder_by_role(self, role: str) -> Folder | None:
        return next((f for f in self.folders(counts=False) if f.role == role), None)

    def select(self, folder: str, readonly: bool = True) -> int:
        try:
            with step("открыть папку"):
                typ, data = self.conn.select(quote(folder), readonly=readonly)
        except (imaplib.IMAP4.abort, OSError) as exc:
            self._broken = True
            raise MailError(f"Связь с почтовым сервером оборвалась ({exc}). Обновите страницу.") from exc
        if typ != "OK":
            raise MailError(f"Папка «{folder}» не открывается.")
        self.selected = folder
        try:
            return int(data[0])
        except (TypeError, ValueError, IndexError):
            return 0

    # --- поиск и список ---

    def search(self, query: str = "", unread: bool = False, flagged: bool = False) -> list[int]:
        criteria = []
        if unread:
            criteria.append("UNSEEN")
        if flagged:
            criteria.append("FLAGGED")
        with step("поиск"):
            if query:
                criteria.append("TEXT")
                self.conn.literal = query.encode("utf-8")
                data = _check(self.conn.uid("SEARCH", "CHARSET", "UTF-8", *criteria), "Поиск")
            else:
                data = _check(self.conn.uid("SEARCH", *(criteria or ["ALL"])), "Поиск")
        uids = [int(x) for x in b" ".join(d for d in data if d).split() if x.isdigit()]
        return sorted(uids, reverse=True)

    SUMMARY_SPEC = f"(UID FLAGS RFC822.SIZE BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})])"

    def summaries(self, uids: list[int]) -> list[Summary]:
        if not uids:
            return []
        with step("заголовки писем"):
            data = _check(self.conn.uid("FETCH", ",".join(map(str, uids)), self.SUMMARY_SPEC), "Список писем")
        found = self._parse_summaries(data)
        return [found[u] for u in uids if u in found]

    def summaries_range(self, lo: int, hi: int) -> list[Summary]:
        """Письма с порядковыми номерами lo..hi (новые — в конце папки), новые сверху. Без поиска по всей папке."""
        with step("заголовки писем"):
            data = _check(self.conn.fetch(f"{lo}:{hi}", self.SUMMARY_SPEC), "Список писем")
        found = self._parse_summaries(data)
        return [found[u] for u in sorted(found, reverse=True)]

    def _parse_summaries(self, data) -> dict[int, Summary]:
        found = {}
        for meta, headers in _records(data):
            m = re.search(rb"UID (\d+)", meta)
            if not m:
                continue
            uid = int(m.group(1))
            flags = _flags(meta)
            size = re.search(rb"RFC822\.SIZE (\d+)", meta)
            msg = email.message_from_bytes(headers, policy=policy.default)
            name, addr = _first(msg, "From")
            to = _addresses(msg, "To")
            ctype = _str(msg.get("Content-Type")).lower()
            found[uid] = Summary(
                uid=uid, sender=name or addr, sender_email=addr,
                to=", ".join(n or a for n, a in to), subject=_str(msg.get("Subject")), date=_date(msg.get("Date")),
                size=int(size.group(1)) if size else 0, seen="\\Seen" in flags, flagged="\\Flagged" in flags,
                answered="\\Answered" in flags, has_attachments=ctype.startswith("multipart/mixed"),
            )
        return found

    def page(self, folder: str, page: int = 1, per_page: int = 50, query: str = "", unread: bool = False,
             flagged: bool = False) -> tuple[list[Summary], int]:
        exists = self.select(folder)
        if not (query or unread or flagged):
            # обычный просмотр: число писем уже пришло в ответ на SELECT — поиск по всей папке не нужен
            hi = exists - (page - 1) * per_page
            if hi < 1:
                return [], exists
            return self.summaries_range(max(hi - per_page + 1, 1), hi), exists
        uids = self.search(query, unread=unread, flagged=flagged)
        start = (page - 1) * per_page
        return self.summaries(uids[start:start + per_page]), len(uids)

    # --- письмо ---

    def fetch(self, folder: str, uid: int, mark_seen: bool = True) -> Message:
        self.select(folder, readonly=not mark_seen)
        with step("письмо"):
            data = _check(self.conn.uid("FETCH", str(uid), "(UID FLAGS BODY.PEEK[])"), "Письмо")
        raw, meta = None, b""
        for meta, literal in _records(data):
            if re.search(rb"UID %d\b" % uid, meta) or len(data) <= 2:
                raw = literal
                break
        if raw is None:
            raise MailError("Письмо не найдено — возможно, его уже перенесли или удалили.")
        flags = _flags(meta)
        msg = parse(raw, uid=uid, folder=folder)
        msg.seen, msg.flagged, msg.answered = True, "\\Flagged" in flags, "\\Answered" in flags
        msg.was_unseen = "\\Seen" not in flags
        if mark_seen and msg.was_unseen:
            with step("отметка «прочитано»"):
                self.conn.uid("STORE", str(uid), "+FLAGS", "(\\Seen)")
        elif not mark_seen:
            msg.seen = "\\Seen" in flags
        return msg

    def raw(self, folder: str, uid: int) -> bytes:
        return self.fetch(folder, uid, mark_seen=False).raw

    # --- действия ---

    def set_flag(self, folder: str, uids: list[int], flag: str, on: bool = True) -> None:
        if not uids:
            return
        self.select(folder, readonly=False)
        _check(self.conn.uid("STORE", ",".join(map(str, uids)), "+FLAGS" if on else "-FLAGS", f"({flag})"),
               "Отметка писем")

    def move(self, folder: str, uids: list[int], dest: str) -> None:
        if not uids or folder == dest:
            return
        self.select(folder, readonly=False)
        uid_set = ",".join(map(str, uids))
        caps = getattr(self.conn, "capabilities", ())
        if "MOVE" in caps:
            _check(self.conn.uid("MOVE", uid_set, quote(dest)), "Перенос писем")
            return
        _check(self.conn.uid("COPY", uid_set, quote(dest)), "Перенос писем")
        self._expunge(uid_set)

    def delete_forever(self, folder: str, uids: list[int]) -> None:
        if not uids:
            return
        self.select(folder, readonly=False)
        self._expunge(",".join(map(str, uids)))

    def _expunge(self, uid_set: str) -> None:
        _check(self.conn.uid("STORE", uid_set, "+FLAGS", "(\\Deleted)"), "Удаление писем")
        if "UIDPLUS" in getattr(self.conn, "capabilities", ()):
            self.conn.uid("EXPUNGE", uid_set)
        else:
            self.conn.expunge()

    def trash(self, folder: str, uids: list[int]) -> str:
        """В корзину; из корзины (или если корзины нет) — насовсем. Возвращает, что сделано."""
        bin_ = self.folder_by_role("trash")
        if bin_ is None or bin_.name == folder:
            self.delete_forever(folder, uids)
            return "deleted"
        self.move(folder, uids, bin_.name)
        return "trashed"

    def append(self, folder: str, message: bytes, seen: bool = True) -> None:
        _check(self.conn.append(quote(folder), "(\\Seen)" if seen else None,
                                imaplib.Time2Internaldate(timezone.now()), message), "Сохранение копии")

    def unseen_inbox(self) -> int:
        typ, data = self.conn.status("INBOX", "(UNSEEN)")
        if typ == "OK" and data and data[0]:
            text = data[0].decode(errors="replace") if isinstance(data[0], bytes) else str(data[0])
            if m := re.search(r"UNSEEN (\d+)", text):
                return int(m.group(1))
        return 0


def build_reply(original: Message, mode: str, signature: str = "") -> dict:
    """Начальные поля формы для «Ответить», «Ответить всем» и «Переслать»."""
    subject = original.subject or ""
    quoted_src = original.text or html_to_text(original.html)
    when = timezone.localtime(original.date).strftime("%d.%m.%Y %H:%M") if original.date else ""
    who = addr_label(original.sender, original.sender_email)
    sig = f"\n\n{signature}" if signature else ""
    if mode == "forward":
        if not re.match(r"(?i)^(fwd?|пересл)\s*:", subject):
            subject = f"Fwd: {subject}"
        header = ["---------- Пересылаемое письмо ----------", f"От: {who}", f"Дата: {when}",
                  f"Тема: {original.subject}", f"Кому: {original.to_line}"]
        if original.cc:
            header.append(f"Копия: {original.cc_line}")
        return {"to": "", "cc": "", "subject": subject,
                "body": f"{sig}\n\n" + "\n".join(header) + f"\n\n{quoted_src}"}
    if not re.match(r"(?i)^(re|отв)\s*:", subject):
        subject = f"Re: {subject}"
    reply_to = original.reply_to or [(original.sender, original.sender_email)]
    to = [addr_label(n, a) for n, a in reply_to if a]
    cc = []
    if mode == "all":
        mine = set()
        skip = {a.lower() for _, a in reply_to}
        for n, a in original.to + original.cc:
            if a.lower() in skip or a.lower() in mine:
                continue
            mine.add(a.lower())
            cc.append(addr_label(n, a))
    quote_lines = "\n".join(f"> {line}" if line else ">" for line in quoted_src.strip().splitlines())
    return {"to": ", ".join(to), "cc": ", ".join(cc), "subject": subject,
            "body": f"{sig}\n\n{when}, {who} пишет:\n{quote_lines}\n"}


def compose(ms, to: list[str], subject: str, body: str, cc: list[str] | None = None,
            bcc: list[str] | None = None, files: list[tuple[str, bytes, str]] | None = None,
            in_reply_to: str = "", references: str = ""):
    """Готовое письмо: From — ящик редакции, Message-ID на его домене, заголовки ответа для цепочки."""
    from email.utils import make_msgid

    from django.core.mail import EmailMessage as DjangoMessage

    headers = {"Message-ID": make_msgid(domain=ms.address.rsplit("@", 1)[-1] or None)}
    if in_reply_to:
        headers["In-Reply-To"] = in_reply_to
        headers["References"] = f"{references} {in_reply_to}".strip()
    msg = DjangoMessage(subject=subject, body=body, from_email=ms.from_header, to=to, cc=cc or [],
                        bcc=bcc or [], headers=headers)
    for name, content, ctype in files or []:
        msg.attach(name, content, ctype or "application/octet-stream")
    return msg
