"""Почта в админке: настройки, отправка через ящик редакции, чтение, ответ, пересылка, действия."""

import re
from email.message import EmailMessage
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core import mail
from django.test import override_settings

from inbox import conf, imap
from inbox.backend import EmailBackend, mailbox_connection
from inbox.models import MailSettings

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def fresh_conf():
    conf.forget()
    imap.drop_pool()
    yield
    conf.forget()
    imap.drop_pool()


# --- поддельный IMAP-сервер ------------------------------------------------------------------------------


class FakeServer:
    def __init__(self):
        self.folders = {"INBOX": {}, "Sent": {}, "Trash": {}, "Spam": {}, "Archive": {}, "Отчёты": {}}
        self.special = {"Sent": "\\Sent", "Trash": "\\Trash", "Spam": "\\Junk", "Archive": "\\Archive"}
        self.next_uid = 1
        self.searches = []
        self.logins = []
        self.seq_fetches = []

    def add(self, folder, raw: bytes, flags=()):
        uid = self.next_uid
        self.next_uid += 1
        self.folders[folder][uid] = [set(flags), raw]
        return uid


class FakeIMAP:
    server: FakeServer = None

    def __init__(self, host, port, timeout=None):
        self.host, self.port = host, port
        self.capabilities = ("IMAP4REV1", "MOVE", "UIDPLUS")
        self.literal = None
        self.current = None

    def login(self, user, password):
        import imaplib

        if password != "app-pass":
            raise imaplib.IMAP4.error("AUTHENTICATE failed")
        self.server.logins.append(user)
        return "OK", [b"LOGIN completed"]

    @staticmethod
    def _name(quoted):
        name = quoted[1:-1] if quoted.startswith('"') else quoted
        return imap.utf7_decode(name.replace('\\"', '"'))

    def list(self):
        lines = []
        for name in self.server.folders:
            flags = "\\HasNoChildren" + (" " + self.server.special[name] if name in self.server.special else "")
            lines.append(f'({flags}) "/" "{imap.utf7_encode(name)}"'.encode())
        return "OK", lines

    def status(self, quoted, items):
        name = self._name(quoted)
        box = self.server.folders.get(name)
        if box is None:
            return "NO", [b"no such folder"]
        unseen = sum(1 for f, _ in box.values() if "\\Seen" not in f)
        return "OK", [f'"{name}" (MESSAGES {len(box)} UNSEEN {unseen})'.encode()]

    def select(self, quoted, readonly=False):
        name = self._name(quoted)
        if name not in self.server.folders:
            return "NO", [b"no such folder"]
        self.current = name
        return "OK", [str(len(self.server.folders[name])).encode()]

    def close(self):
        self.current = None

    def logout(self):
        return "BYE", []

    def noop(self):
        return "OK", [b"NOOP completed"]

    def fetch(self, seq_range, spec):
        box = self.server.folders[self.current]
        lo, hi = (int(x) for x in seq_range.split(":"))
        uids = sorted(box)[lo - 1:hi]
        self.server.seq_fetches.append(seq_range)
        return self.uid("FETCH", ",".join(map(str, uids)), spec) if uids else ("OK", [None])

    def expunge(self):
        box = self.server.folders[self.current]
        for uid in [u for u, (f, _) in box.items() if "\\Deleted" in f]:
            del box[uid]
        return "OK", []

    def append(self, quoted, flags, date, message):
        self.server.add(self._name(quoted), message, ["\\Seen"] if flags else [])
        return "OK", [b"APPEND completed"]

    @staticmethod
    def _text(raw):
        msg = imap.parse(raw)
        return f"{msg.subject} {msg.sender} {msg.sender_email} {msg.text}"

    def _uids(self, uid_set):
        box = self.server.folders[self.current]
        return [int(u) for u in uid_set.split(",") if int(u) in box]

    def uid(self, command, *args):
        box = self.server.folders[self.current]
        if command == "SEARCH":
            args = list(args)
            query = None
            if args[:2] == ["CHARSET", "UTF-8"]:
                args = args[2:]
                query = self.literal.decode()
                self.literal = None
            self.server.searches.append((tuple(args), query))
            uids = sorted(box)
            if "UNSEEN" in args:
                uids = [u for u in uids if "\\Seen" not in box[u][0]]
            if "FLAGGED" in args:
                uids = [u for u in uids if "\\Flagged" in box[u][0]]
            if query:
                uids = [u for u in uids if query.lower() in self._text(box[u][1]).lower()]
            return "OK", [" ".join(map(str, uids)).encode()]
        if command == "FETCH":
            out = []
            for i, uid in enumerate(self._uids(args[0]), 1):
                flags, raw = box[uid]
                part = raw if "BODY.PEEK[]" in args[1] else raw.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
                item = "BODY[]" if "BODY.PEEK[]" in args[1] else "BODY[HEADER.FIELDS (FROM)]"
                meta = f"{i} (UID {uid} FLAGS ({' '.join(sorted(flags))}) RFC822.SIZE {len(raw)} {item} {{{len(part)}}}"
                out += [(meta.encode(), part), b")"]
            return "OK", out
        if command == "STORE":
            uids, op, flag = self._uids(args[0]), args[1], args[2].strip("()")
            for uid in uids:
                (box[uid][0].add if op == "+FLAGS" else box[uid][0].discard)(flag)
            return "OK", []
        if command in {"MOVE", "COPY"}:
            dest = self.server.folders[self._name(args[1])]
            for uid in self._uids(args[0]):
                flags, raw = box[uid]
                dest[self.server.next_uid] = [set(flags), raw]
                self.server.next_uid += 1
                if command == "MOVE":
                    del box[uid]
            return "OK", []
        if command == "EXPUNGE":
            for uid in self._uids(args[0]):
                if "\\Deleted" in box[uid][0]:
                    del box[uid]
            return "OK", []
        raise AssertionError(command)


def letter(subject="Вопрос о рекламе", sender="Иван Петров <ivan@example.com>", text="Здравствуйте! Сколько стоит баннер?",
           html=None, attachment=None, inline_png=None, to="info@tutflorida.com", cc=None) -> bytes:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, subject
    if cc:
        msg["Cc"] = cc
    msg["Date"] = "Tue, 08 Dec 2026 10:15:00 -0500"
    msg["Message-ID"] = "<orig-1@example.com>"
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
        if inline_png:
            msg.get_payload()[1].add_related(inline_png, maintype="image", subtype="png", cid="<logo1>")
    if attachment:
        msg.add_attachment(attachment, maintype="application", subtype="pdf", filename="прайс.pdf")
    return msg.as_bytes().replace(b"\n", b"\r\n").replace(b"\r\r\n", b"\r\n")


@pytest.fixture
def server():
    srv = FakeServer()
    FakeIMAP.server = srv
    with mock.patch("inbox.imap.imaplib.IMAP4_SSL", FakeIMAP):
        yield srv


@pytest.fixture
def configured():
    ms = MailSettings(address="info@tutflorida.com")
    ms.password = "app-pass"
    ms.save()
    return ms


@pytest.fixture
def boss(client):
    user = get_user_model().objects.create_superuser("boss", "boss@tutflorida.com", "x")
    client.force_login(user)
    return user


# --- основы -----------------------------------------------------------------------------------------------


def test_folder_names_utf7_roundtrip():
    for name in ["Отправленные", "A&B", "Входящие/Реклама", "INBOX"]:
        assert imap.utf7_decode(imap.utf7_encode(name)) == name
    assert imap.utf7_encode("A&B") == "A&-B"


def test_parse_text_html_attachments_and_inline_image():
    raw = letter(html='<p>Привет <img src="cid:logo1"></p>', attachment=b"%PDF-1", inline_png=b"\x89PNG")
    msg = imap.parse(raw)
    assert msg.subject == "Вопрос о рекламе" and msg.sender == "Иван Петров" and msg.sender_email == "ivan@example.com"
    assert "Сколько стоит" in msg.text and "Привет" in msg.html
    names = {a.filename: a for a in msg.attachments}
    assert names["прайс.pdf"].content_type == "application/pdf" and not names["прайс.pdf"].inline
    logo = next(a for a in msg.attachments if a.content_id == "logo1")
    assert logo.inline and imap.attachment_payload(raw, logo.index)[1] == b"\x89PNG"


def test_password_is_encrypted_and_survives_only_with_the_same_key(configured):
    stored = MailSettings.objects.get().password_encrypted
    assert "app-pass" not in stored and MailSettings.load().password == "app-pass"
    with override_settings(SECRET_KEY="another-key-" * 4):
        assert MailSettings.load().password == ""
        assert not MailSettings.load().can_send


@override_settings(EMAIL_CONFIGURED=False)
def test_login_opens_once_mail_is_configured_in_admin(client):
    assert "По коду на e-mail" not in client.get("/lenta/vhod/").content.decode()  # только логин и пароль
    ms = MailSettings(address="info@tutflorida.com")
    ms.password = "app-pass"
    ms.save()
    conf.forget()
    assert "По коду на e-mail" in client.get("/lenta/vhod/").content.decode()
    assert client.get("/immigration/vhod/", follow=False).status_code in (200, 302)


def test_site_backend_uses_admin_mailbox_and_its_address(configured):
    backend = EmailBackend()
    from django.core.mail.backends.smtp import EmailBackend as SMTP

    assert isinstance(backend.inner, SMTP)
    assert (backend.inner.host, backend.inner.port, backend.inner.username) == ("smtppro.zoho.com", 587,
                                                                                "info@tutflorida.com")
    assert backend.inner.use_tls and not backend.inner.use_ssl and backend.inner.password == "app-pass"
    msg = mail.EmailMessage("Код", "123456", None, ["reader@example.com"])
    with mock.patch.object(SMTP, "send_messages", return_value=1) as send:
        backend.send_messages([msg])
    assert send.called and msg.from_email == "TutFlorida <info@tutflorida.com>"


@override_settings(EMAIL_BACKEND="inbox.backend.EmailBackend")
def test_send_mail_logs_in_to_admin_mailbox(configured):
    """Так уходят коды входа и приглашения: send_mail() передаёт backend username=None и password=None."""
    from django.core.mail.backends.smtp import EmailBackend as SMTP

    with mock.patch.object(SMTP, "send_messages", autospec=True, return_value=1) as send:
        assert mail.send_mail("Код", "123456", None, ["reader@example.com"]) == 1
    backend, messages = send.call_args.args
    assert (backend.username, backend.password) == ("info@tutflorida.com", "app-pass")
    assert messages[0].from_email == "TutFlorida <info@tutflorida.com>"


SERVICE = {"EMAIL_HOST": "smtp.resend.com", "EMAIL_PORT": 587, "EMAIL_HOST_USER": "resend",
           "EMAIL_HOST_PASSWORD": "re_test", "EMAIL_USE_TLS": True, "EMAIL_USE_SSL": False,
           "DEFAULT_FROM_EMAIL": "Tut Florida <info@tutflorida.com>"}


@override_settings(EMAIL_BACKEND="inbox.backend.EmailBackend", **SERVICE)
def test_site_mail_goes_through_service_even_with_mailbox(configured):
    """Ящик могут закрыть за рассылку, а коды входа должны приходить."""
    from django.core.mail.backends.smtp import EmailBackend as SMTP

    with mock.patch.object(SMTP, "send_messages", autospec=True, return_value=1) as send:
        mail.send_mail("Код", "123456", None, ["reader@example.com"])
    backend, messages = send.call_args.args
    assert (backend.host, backend.username, backend.password) == ("smtp.resend.com", "resend", "re_test")
    assert messages[0].from_email == "Tut Florida <info@tutflorida.com>"


@override_settings(MAILBOX_EMAIL_BACKEND="inbox.backend.MailboxBackend", **SERVICE)
def test_mailbox_mail_never_uses_service(configured):
    from django.core.mail.backends.console import EmailBackend as Console

    assert mailbox_connection().inner.host == "smtppro.zoho.com"
    MailSettings.objects.all().delete()
    conf.forget()
    assert isinstance(mailbox_connection().inner, Console)


@override_settings(**SERVICE)
def test_settings_page_names_both_senders(client, boss, configured):
    page = client.get("/admin/pochta/nastrojki/").content.decode()
    assert "через отдельный сервис <strong>smtp.resend.com</strong>" in page
    assert "Через <strong>info@tutflorida.com</strong>" in page


def test_site_backend_without_admin_settings_prints_to_console():
    from django.core.mail.backends.console import EmailBackend as Console

    with override_settings(EMAIL_HOST=""):
        assert isinstance(EmailBackend().inner, Console)


# --- настройки --------------------------------------------------------------------------------------------


def test_settings_page_saves_and_checks(client, boss):
    assert client.get("/admin/pochta/").status_code == 302  # не настроено → в настройки
    with mock.patch("inbox.views.check_connection", return_value=(True, "✓ всё работает")) as check:
        response = client.post("/admin/pochta/nastrojki/", {
            "action": "save", "enabled": "on", "address": "info@tutflorida.com", "from_name": "TutFlorida",
            "password": "app-pass", "smtp_host": "smtppro.zoho.com", "smtp_port": 587,
            "smtp_security": "starttls", "imap_host": "imappro.zoho.com", "imap_port": 993, "signature": "—\nTF",
        })
    assert response.status_code == 302 and check.called
    ms = MailSettings.load()
    assert ms.password == "app-pass" and ms.last_check_ok
    # пустой пароль при повторном сохранении не стирает сохранённый
    with mock.patch("inbox.views.check_connection", return_value=(True, "ok")):
        client.post("/admin/pochta/nastrojki/", {
            "action": "save", "enabled": "on", "address": "info@tutflorida.com", "from_name": "TF", "password": "",
            "smtp_host": "smtppro.zoho.com", "smtp_port": 587, "smtp_security": "starttls",
            "imap_host": "imappro.zoho.com", "imap_port": 993, "signature": "",
        })
    assert MailSettings.load().password == "app-pass"
    page = client.get("/admin/pochta/nastrojki/").content.decode()
    assert "app-pass" not in page and "Пароль сохранён" in page


def test_test_letter(client, boss, configured):
    response = client.post("/admin/pochta/nastrojki/", {"action": "test", "to": "boss@tutflorida.com"})
    assert response.status_code == 302
    assert len(mail.outbox) == 1 and mail.outbox[0].to == ["boss@tutflorida.com"]
    assert mail.outbox[0].from_email == "TutFlorida <info@tutflorida.com>"


def test_permissions(client, configured, server):
    user = get_user_model().objects.create_user("editor", "ed@tutflorida.com", "x", is_staff=True)
    client.force_login(user)
    assert client.get("/admin/pochta/").status_code == 403
    assert client.get("/admin/pochta/nastrojki/").status_code == 403
    user.user_permissions.add(Permission.objects.get(codename="use_mailbox"))
    user = get_user_model().objects.get(pk=user.pk)
    client.force_login(user)
    assert client.get("/admin/pochta/").status_code == 200
    assert client.get("/admin/pochta/nastrojki/").status_code == 403
    client.logout()
    assert client.get("/admin/pochta/")["Location"].startswith("/admin/login/")


# --- ящик -------------------------------------------------------------------------------------------------


def test_inbox_list_folders_and_search(client, boss, configured, server):
    server.add("INBOX", letter(), flags=["\\Seen"])
    server.add("INBOX", letter(subject="Партнёрство с рестораном", sender="anna@example.com"))
    server.add("Отчёты", letter(subject="Отчёт за ноябрь"))
    page = client.get("/admin/pochta/").content.decode()
    assert "Вопрос о рекламе" in page and "Партнёрство с рестораном" in page
    assert "Входящие" in page and "Отправленные" in page and "Корзина" in page and "Отчёты" in page
    assert re.search(r'class="is-new".*Партнёрство', page, re.S)
    assert '<span class="n">1</span>' in page  # непрочитанное во входящих
    found = client.get("/admin/pochta/", {"q": "ресторан"}).content.decode()
    assert "Партнёрство" in found and "Вопрос о рекламе" not in found
    assert server.searches[-1][1] == "ресторан"
    unread = client.get("/admin/pochta/", {"only": "unread"}).content.decode()
    assert "Партнёрство" in unread and "Вопрос о рекламе" not in unread
    other = client.get("/admin/pochta/", {"f": "Отчёты"}).content.decode()
    assert "Отчёт за ноябрь" in other


def test_open_letter_marks_it_read_and_html_is_sandboxed(client, boss, configured, server):
    raw = letter(html='<p>Цены</p><img src="cid:logo1"><img src="https://tracker.example/p.gif"><script>alert(1)</script>',
                 attachment=b"%PDF-1", inline_png=b"\x89PNG")
    uid = server.add("INBOX", raw)
    page = client.get(f"/admin/pochta/pismo/{uid}/").content.decode()
    assert "Вопрос о рекламе" in page and "ivan@example.com" in page and "прайс.pdf" in page
    assert "Картинки из интернета скрыты" in page and 'sandbox="allow-popups' in page
    assert "\\Seen" in server.folders["INBOX"][uid][0]
    response = client.get(f"/admin/pochta/pismo/{uid}/html/")
    body = response.content.decode()
    csp = response["Content-Security-Policy"]
    assert csp.startswith("sandbox") and "img-src data:;" in csp and "script-src" not in csp
    assert "default-src 'none'" in csp and response["X-Frame-Options"] == "SAMEORIGIN"
    assert "data:image/png;base64," in body and "cid:logo1" not in body
    shown = client.get(f"/admin/pochta/pismo/{uid}/html/", {"images": "1"})
    assert "img-src data: https: http:" in shown["Content-Security-Policy"]
    pdf = next(a for a in imap.parse(raw).attachments if a.filename == "прайс.pdf")
    response = client.get(f"/admin/pochta/pismo/{uid}/vlozhenie/{pdf.index}/")
    assert b"".join(response.streaming_content) == b"%PDF-1"
    assert "attachment" in response["Content-Disposition"] and response["Content-Type"] == "application/octet-stream"
    eml = client.get(f"/admin/pochta/pismo/{uid}/eml/")
    assert b"".join(eml.streaming_content) == raw


def test_mail_reuses_one_login_and_does_not_refetch_the_open_letter(client, boss, configured, server):
    uid = server.add("INBOX", letter(html="<p>Цены</p>"))
    server.add("INBOX", letter(subject="Второе письмо"))
    fetches = []
    real_uid = FakeIMAP.uid

    def counting(self, command, *args):
        if command == "FETCH" and "BODY.PEEK[]" in args[1]:
            fetches.append(args[0])
        return real_uid(self, command, *args)

    statuses = []
    real_status = FakeIMAP.status

    def counting_status(self, quoted, items):
        statuses.append(quoted)
        return real_status(self, quoted, items)

    with mock.patch.object(FakeIMAP, "uid", counting), mock.patch.object(FakeIMAP, "status", counting_status):
        assert '<span class="n">2</span>' in client.get("/admin/pochta/").content.decode()
        polled = len(statuses)
        assert polled == len(server.folders)
        client.get(f"/admin/pochta/pismo/{uid}/")
        client.get(f"/admin/pochta/pismo/{uid}/html/")
        client.get("/admin/pochta/napisat/", {"mode": "reply", "uid": uid, "f": "INBOX"})
        page = client.get("/admin/pochta/").content.decode()
    assert len(server.logins) == 1  # вход один раз, дальше то же соединение
    assert fetches == [str(uid)]  # рамка с HTML и ответ взяли письмо из кэша
    assert len(statuses) == polled  # счётчики папок не опрашивались заново
    assert '<span class="n">1</span>' in page  # но прочитанное письмо из счётчика ушло


def test_plain_list_pages_without_searching_the_whole_folder(client, boss, configured, server):
    from inbox import views

    for i in range(1, views.PER_PAGE + 4):
        server.add("INBOX", letter(subject=f"Письмо номер {i:03d}"), flags=["\\Seen"])
    page = client.get("/admin/pochta/").content.decode()
    assert server.searches == [] and server.seq_fetches == ["4:53"]
    assert "Письмо номер 053" in page and "Письмо номер 004" in page and "Письмо номер 003" not in page
    assert page.index("номер 053") < page.index("номер 004")  # новые сверху
    assert "Почтовый сервер:" in page and "всего" in page
    second = client.get("/admin/pochta/", {"page": 2}).content.decode()
    assert server.seq_fetches[-1] == "1:3" and "Письмо номер 001" in second and "номер 004" not in second
    empty = client.get("/admin/pochta/", {"f": "Отчёты"}).content.decode()
    assert "Письмо номер" not in empty


def test_actions_refresh_folder_counts(client, boss, configured, server):
    uid = server.add("INBOX", letter())
    assert '<span class="n">1</span>' in client.get("/admin/pochta/").content.decode()
    client.post("/admin/pochta/dejstvie/", {"f": "INBOX", "uid": uid, "action": "read"})
    assert '<span class="n">' not in client.get("/admin/pochta/").content.decode()


def test_reply_threads_and_marks_answered(client, boss, configured, server):
    uid = server.add("INBOX", letter(cc="Ольга <olga@example.com>, info@tutflorida.com"))
    form = client.get("/admin/pochta/napisat/", {"mode": "all", "uid": uid, "f": "INBOX"}).content.decode()
    assert "Re: Вопрос о рекламе" in form and "ivan@example.com" in form and "olga@example.com" in form
    assert "&gt; Здравствуйте! Сколько стоит баннер?" in form
    response = client.post("/admin/pochta/napisat/", {
        "mode": "reply", "uid": uid, "folder": "INBOX", "to": "Иван Петров <ivan@example.com>",
        "subject": "Re: Вопрос о рекламе", "body": "Добрый день! Баннер — $50 в неделю.",
    })
    assert response.status_code == 302
    sent = mail.outbox[-1]
    assert sent.to == ["Иван Петров <ivan@example.com>"] and sent.from_email == "TutFlorida <info@tutflorida.com>"
    assert sent.extra_headers["In-Reply-To"] == "<orig-1@example.com>"
    assert sent.extra_headers["Message-ID"].endswith("@tutflorida.com>")
    assert "\\Answered" in server.folders["INBOX"][uid][0]
    assert not server.folders["Sent"]  # копию кладёт сам почтовый сервер, пока не включено обратное


def test_forward_with_attachments_and_sent_copy(client, boss, configured, server):
    configured.save_sent_copy = True
    configured.save()
    uid = server.add("INBOX", letter(attachment=b"%PDF-1"))
    form = client.get("/admin/pochta/napisat/", {"mode": "forward", "uid": uid, "f": "INBOX"}).content.decode()
    assert "Fwd: Вопрос о рекламе" in form and "Пересылаемое письмо" in form and "прайс.pdf" in form
    client.post("/admin/pochta/napisat/", {
        "mode": "forward", "uid": uid, "folder": "INBOX", "to": "sales@tutflorida.com", "subject": "Fwd: Вопрос",
        "body": "Посмотри", "keep_attachments": "on",
    })
    sent = mail.outbox[-1]
    assert sent.attachments[0][0] == "прайс.pdf" and sent.attachments[0][1] == b"%PDF-1"
    assert "In-Reply-To" not in sent.extra_headers
    assert len(server.folders["Sent"]) == 1


def test_new_letter_with_upload_and_bad_address(client, boss, configured, server):
    from django.core.files.uploadedfile import SimpleUploadedFile

    bad = client.post("/admin/pochta/napisat/", {"to": "не-адрес", "subject": "x", "body": "y"})
    assert bad.status_code == 200 and "Неверный адрес" in bad.content.decode() and not mail.outbox
    client.post("/admin/pochta/napisat/", {
        "to": "a@example.com, Б <b@example.com>", "bcc": "c@example.com", "subject": "Пресс-релиз", "body": "Текст",
        "files": [SimpleUploadedFile("photo.jpg", b"JPG", content_type="image/jpeg")],
    })
    sent = mail.outbox[-1]
    assert sent.to == ["a@example.com", "Б <b@example.com>"] and sent.bcc == ["c@example.com"]
    assert sent.attachments[0][0] == "photo.jpg"


def test_actions_trash_delete_move_and_flags(client, boss, configured, server):
    a = server.add("INBOX", letter(subject="Первое"), flags=["\\Seen"])
    b = server.add("INBOX", letter(subject="Второе"), flags=["\\Seen"])
    c = server.add("INBOX", letter(subject="Третье"))
    client.post("/admin/pochta/dejstvie/", {"f": "INBOX", "action": "unread", "uid": [a]})
    assert "\\Seen" not in server.folders["INBOX"][a][0]
    client.post("/admin/pochta/dejstvie/", {"f": "INBOX", "action": "flag", "uid": [a, b]})
    assert "\\Flagged" in server.folders["INBOX"][b][0]
    client.post("/admin/pochta/dejstvie/", {"f": "INBOX", "action": "trash", "uid": [a, b]})
    assert set(server.folders["INBOX"]) == {c} and len(server.folders["Trash"]) == 2
    in_trash = list(server.folders["Trash"])
    client.post("/admin/pochta/dejstvie/", {"f": "Trash", "action": "trash", "uid": in_trash[:1]})
    assert len(server.folders["Trash"]) == 1  # из корзины — насовсем
    client.post("/admin/pochta/dejstvie/", {"f": "INBOX", "action": "move", "dest": "Отчёты", "uid": [c]})
    assert not server.folders["INBOX"] and len(server.folders["Отчёты"]) == 1
    response = client.post("/admin/pochta/dejstvie/", {"f": "INBOX", "action": "move", "dest": "Нет такой", "uid": [c]})
    assert response.status_code == 302
    # из открытого письма после переноса возвращаемся в список, а не на исчезнувшее письмо
    d = server.add("INBOX", letter(subject="Спамное"))
    back = client.post("/admin/pochta/dejstvie/", {"f": "INBOX", "action": "spam", "uid": [d],
                                                   "next": f"/admin/pochta/pismo/{d}/?f=INBOX"})
    assert "/pismo/" not in back["Location"] and len(server.folders["Spam"]) == 1
    evil = client.post("/admin/pochta/dejstvie/", {"f": "INBOX", "action": "read", "uid": [d],
                                                   "next": "https://evil.example/"})
    assert "evil" not in evil["Location"]


def test_wrong_password_is_shown_not_crashed(client, boss, server):
    ms = MailSettings(address="info@tutflorida.com")
    ms.password = "wrong"
    ms.save()
    page = client.get("/admin/pochta/").content.decode()
    assert "не принял логин или пароль" in page


def test_fetch_records_with_flags_after_the_literal():
    data = [(b"1 (UID 7 BODY[] {5}", b"hello"), b" FLAGS (\\Seen \\Answered))"]
    meta, literal = imap._records(data)[0]
    assert literal == b"hello" and imap._flags(meta) == {"\\Seen", "\\Answered"}


def test_dashboard_card(client, boss):
    page = client.get("/admin/").content.decode()
    assert "не настроена" in page and "/admin/pochta/nastrojki/" in page and "db-mail--off" in page


def test_dashboard_mail_button(client, boss, configured):
    from django.core.cache import cache
    from django.utils import timezone

    cache.set("inbox:unseen", {"n": 3, "at": timezone.now()})
    page = client.get("/admin/").content.decode()
    assert re.search(r'class="db-mail" href="/admin/pochta/">✉ Почта <span class="db-mail__n"[^>]*>3</span>', page)
