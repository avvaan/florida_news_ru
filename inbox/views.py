"""Почтовый клиент в админке: /admin/pochta/ — папки, письма, ответ, пересылка, вложения, настройки."""

from __future__ import annotations

import base64
import html as htmllib
import math
import re
import time
from functools import wraps
from urllib.parse import urlencode

from django.contrib import messages
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.mail import get_connection
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_POST

from . import conf, imap
from .backend import smtp_for
from .forms import ComposeForm, SettingsForm, TestSendForm
from .imap import Mailbox, MailError, build_reply, compose
from .models import MailSettings

PER_PAGE = 50
UNSEEN_CACHE_KEY = "inbox:unseen"
SAFE_INLINE = {"image/png", "image/jpeg", "image/gif", "image/webp"}
ACTIONS = {"read", "unread", "flag", "unflag", "trash", "delete", "archive", "spam", "inbox", "move"}


def needs(perm: str):
    def deco(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if not request.user.has_perm(perm):
                raise PermissionDenied
            return view(request, *args, **kwargs)
        return wrapped
    return deco


def timing_line(started: float) -> str:
    """«Почтовый сервер: вход 1,2 с · заголовки писем 0,4 с · всего 1,9 с» — видно, где тормозит."""
    parts = [f"{label} {sec:.1f} с".replace(".", ",") for label, sec in imap.timings() if sec >= 0.05]
    total = f"всего {time.monotonic() - started:.1f} с".replace(".", ",")
    return " · ".join([*parts, total])


def ctx(request, admin_site, **extra) -> dict:
    data = admin_site.each_context(request)
    data.update(ms=MailSettings.load(), can_configure=request.user.has_perm("inbox.change_mailsettings"),
                now_ymd=timezone.localtime().strftime("%Y%m%d"))
    data.update(extra)
    return data


def list_url(folder: str = "INBOX", **params) -> str:
    query = {"f": folder, **{k: v for k, v in params.items() if v}}
    return reverse("admin:inbox-list") + "?" + urlencode(query)


def message_url(folder: str, uid: int) -> str:
    return reverse("admin:inbox-message", args=[uid]) + "?" + urlencode({"f": folder})


def folder_param(request) -> str:
    return (request.GET.get("f") or request.POST.get("f") or "INBOX")[:300]


def not_ready(request):
    if request.user.has_perm("inbox.change_mailsettings"):
        messages.warning(request, "Почта ещё не настроена: укажите адрес, пароль и IMAP-сервер.")
        return redirect("admin:inbox-settings")
    raise PermissionDenied("Почта не настроена")


def load_message(ms, folder: str, uid: int):
    """Письмо без отметки «прочитано»: из кэша, если его только что открывали, иначе с сервера."""
    raw = imap.cached_raw(ms, folder, uid)
    if raw is not None:
        return imap.parse(raw, uid=uid, folder=folder)
    with Mailbox(ms) as box:
        msg = box.fetch(folder, uid, mark_seen=False)
    imap.remember_raw(ms, folder, uid, msg.raw)
    return msg


def remember_unseen(box: Mailbox) -> None:
    inbox = next((f for f in box.folders(counts=False) if f.role == "inbox"), None)
    if inbox is not None:
        cache.set(UNSEEN_CACHE_KEY, {"n": inbox.unseen, "at": timezone.now()}, 60 * 60)


# --- список ---------------------------------------------------------------------------------------------


def mail_list(request, admin_site):
    started = time.monotonic()
    imap.start_timing()
    ms = MailSettings.load()
    if not ms.can_read:
        return not_ready(request)
    folder = folder_param(request)
    query = request.GET.get("q", "").strip()[:200]
    only = request.GET.get("only", "")
    try:
        page = max(int(request.GET.get("page", 1)), 1)
    except ValueError:
        page = 1
    error, folders, items, total = "", [], [], 0
    try:
        with Mailbox(ms) as box:
            folders = box.folders()
            remember_unseen(box)
            items, total = box.page(folder, page, PER_PAGE, query=query, unread=only == "unread",
                                    flagged=only == "flagged")
    except MailError as exc:
        error = str(exc)
    current = next((f for f in folders if f.name == folder), None)
    pages = max(math.ceil(total / PER_PAGE), 1)
    return render(request, "admin/inbox/list.html", ctx(
        request, admin_site, title=current.title if current else folder, folder=folder, current=current,
        folders=folders, items=items, total=total, page=page, pages=pages, query=query, only=only, error=error,
        prev_url=list_url(folder, q=query, only=only, page=page - 1) if page > 1 else "",
        next_url=list_url(folder, q=query, only=only, page=page + 1) if page < pages else "",
        move_targets=[f for f in folders if f.selectable and f.name != folder], timing=timing_line(started),
    ))


# --- письмо ---------------------------------------------------------------------------------------------


def mail_message(request, admin_site, uid: int):
    started = time.monotonic()
    imap.start_timing()
    ms = MailSettings.load()
    if not ms.can_read:
        return not_ready(request)
    folder = folder_param(request)
    try:
        with Mailbox(ms) as box:
            msg = box.fetch(folder, uid, mark_seen=True)
            if msg.was_unseen:
                imap.note_read(ms, folder)
            folders = box.folders(counts=False)
            if msg.was_unseen and imap.cached_folders(ms) is not None:
                remember_unseen(box)
    except MailError as exc:
        messages.error(request, str(exc))
        return redirect(list_url(folder))
    # рамка с HTML, вложения, ответ и пересылка возьмут письмо отсюда, без второго похода на сервер
    imap.remember_raw(ms, folder, uid, msg.raw)
    images = request.GET.get("images") == "1"
    remote = bool(msg.html and re.search(r"""(?i)<img[^>]+src=["']?https?:""", msg.html))
    current = next((f for f in folders if f.name == folder), None)
    return render(request, "admin/inbox/message.html", ctx(
        request, admin_site, title=msg.subject or "(без темы)", msg=msg, folder=folder, current=current,
        folders=folders, images=images, remote_images=remote,
        html_url=(reverse("admin:inbox-html", args=[uid]) + "?" + urlencode({"f": folder, "images": int(images)}))
        if msg.html else "",
        files=[a for a in msg.attachments if not (a.inline and msg.html)],
        move_targets=[f for f in folders if f.selectable and f.name != folder], timing=timing_line(started),
    ))


def _inline_cids(msg, raw: bytes) -> dict[str, str]:
    """cid:картинки письма → data: URI. Ссылки на наш сайт из песочницы шли бы без куки входа."""
    from .imap import attachment_payload

    out = {}
    for a in msg.attachments:
        if a.content_id and a.content_type in SAFE_INLINE and a.size <= 5 * 1024 * 1024:
            found = attachment_payload(raw, a.index)
            if found:
                out[a.content_id] = f"data:{a.content_type};base64,{base64.b64encode(found[1]).decode()}"
    return out


@xframe_options_sameorigin
def mail_html(request, admin_site, uid: int):
    """HTML письма для iframe в песочнице: без скриптов, форм и (по умолчанию) без внешних картинок."""
    started = time.monotonic()
    imap.start_timing()
    ms = MailSettings.load()
    if not ms.can_read:
        raise Http404
    folder = folder_param(request)
    try:
        msg = load_message(ms, folder, uid)
    except MailError as exc:
        return HttpResponse(htmllib.escape(str(exc)), content_type="text/plain; charset=utf-8", status=502)
    body = msg.html or ""
    cids = _inline_cids(msg, msg.raw)
    body = re.sub(r"""cid:([^"'\s>)]+)""", lambda m: cids.get(m.group(1), "about:blank"), body)
    images = request.GET.get("images") == "1"
    img_src = "data: https: http:" if images else "data:"
    head = ('<meta charset="utf-8"><base target="_blank">'
            "<style>body{font:15px/1.5 -apple-system,Segoe UI,Roboto,Arial,sans-serif;margin:12px;"
            "color:#1d1d1f;word-wrap:break-word}img{max-width:100%;height:auto}</style>")
    if re.search(r"(?i)<head[^>]*>", body):
        body = re.sub(r"(?i)<head[^>]*>", lambda m: m.group(0) + head, body, count=1)
    else:
        body = f"<!doctype html><html><head>{head}</head><body>{body}</body></html>"
    response = HttpResponse(body, content_type="text/html; charset=utf-8")
    response["Content-Security-Policy"] = (
        "sandbox allow-popups allow-popups-to-escape-sandbox; default-src 'none'; "
        f"img-src {img_src}; style-src 'unsafe-inline' {'https:' if images else ''}; font-src data:; "
        "form-action 'none'; base-uri 'none'"
    )
    response["Referrer-Policy"] = "no-referrer"
    response["Cache-Control"] = "private, no-store"
    response["Server-Timing"] = f'mail;dur={(time.monotonic() - started) * 1000:.0f};desc="{"из кэша" if not imap.timings() else "с сервера"}"'
    return response


def mail_attachment(request, admin_site, uid: int, index: int):
    from .imap import attachment_payload

    ms = MailSettings.load()
    if not ms.can_read:
        raise Http404
    folder = folder_param(request)
    try:
        raw = load_message(ms, folder, uid).raw
    except MailError as exc:
        messages.error(request, str(exc))
        return redirect(message_url(folder, uid))
    found = attachment_payload(raw, index)
    if not found:
        raise Http404
    meta, payload = found
    inline = request.GET.get("inline") == "1" and meta.content_type in SAFE_INLINE
    import io

    response = FileResponse(io.BytesIO(payload), as_attachment=not inline, filename=meta.filename,
                            content_type=meta.content_type if inline else "application/octet-stream")
    response["Cache-Control"] = "private, no-store"
    return response


def mail_eml(request, admin_site, uid: int):
    ms = MailSettings.load()
    if not ms.can_read:
        raise Http404
    folder = folder_param(request)
    try:
        raw = load_message(ms, folder, uid).raw
    except MailError as exc:
        messages.error(request, str(exc))
        return redirect(message_url(folder, uid))
    import io

    response = FileResponse(io.BytesIO(raw), as_attachment=True, filename=f"letter-{uid}.eml",
                            content_type="message/rfc822")
    response["Cache-Control"] = "private, no-store"
    return response


# --- действия -------------------------------------------------------------------------------------------


@require_POST
def mail_action(request, admin_site):
    ms = MailSettings.load()
    if not ms.can_read:
        return not_ready(request)
    folder = folder_param(request)
    action = request.POST.get("action", "")
    uids = [int(u) for u in request.POST.getlist("uid") if u.isdigit()]
    nxt = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=False):
        nxt = ""
    back = nxt or list_url(folder)
    if action not in ACTIONS or not uids:
        messages.warning(request, "Отметьте письма и выберите действие.")
        return redirect(back)
    n = len(uids)
    imap.forget_folders(ms)
    leaves = action in {"trash", "delete", "archive", "spam", "inbox", "move"}
    try:
        with Mailbox(ms) as box:
            if action in {"read", "unread"}:
                box.set_flag(folder, uids, "\\Seen", on=action == "read")
                text = "Отмечено прочитанным" if action == "read" else "Отмечено непрочитанным"
            elif action in {"flag", "unflag"}:
                box.set_flag(folder, uids, "\\Flagged", on=action == "flag")
                text = "Помечено звёздочкой" if action == "flag" else "Звёздочка снята"
            elif action == "delete":
                box.delete_forever(folder, uids)
                text = "Удалено насовсем"
            elif action == "trash":
                done = box.trash(folder, uids)
                text = "Перенесено в корзину" if done == "trashed" else "Удалено насовсем"
            else:
                if action == "move":
                    dest = request.POST.get("dest", "")
                    if dest not in {f.name for f in box.folders(counts=False) if f.selectable}:
                        raise MailError("Выберите папку, куда перенести.")
                elif action == "inbox":
                    dest = "INBOX"
                else:
                    target = box.folder_by_role(action)
                    if target is None:
                        raise MailError("В ящике нет папки «Архив»." if action == "archive"
                                        else "В ящике нет папки «Спам».")
                    dest = target.name
                box.move(folder, uids, dest)
                text = f"Перенесено в «{dest}»"
            imap.forget_folders(ms)
            box.folders(fresh=True)
            remember_unseen(box)
    except MailError as exc:
        imap.forget_folders(ms)
        messages.error(request, str(exc))
        return redirect(back)
    messages.success(request, f"{text}: {n}")
    # письмо, которое ушло из папки, больше не открыть по старому адресу
    if leaves and nxt and "/pochta/pismo/" in nxt:
        back = list_url(folder)
    return redirect(back)


# --- написать / ответить / переслать --------------------------------------------------------------------


def mail_compose(request, admin_site):
    ms = MailSettings.load()
    if not ms.can_send:
        return not_ready(request)
    source = request.POST if request.method == "POST" else request.GET
    mode = source.get("mode", "") if source.get("mode") in {"reply", "all", "forward"} else ""
    folder = (source.get("folder") or source.get("f") or "INBOX")[:300]
    try:
        uid = int(source.get("uid") or 0)
    except ValueError:
        uid = 0
    original = None
    if mode and uid and ms.can_read:
        try:
            original = load_message(ms, folder, uid)
        except MailError as exc:
            messages.error(request, str(exc))
            return redirect(list_url(folder))
    if request.method == "POST":
        form = ComposeForm(request.POST, request.FILES)
        if form.is_valid():
            data = form.cleaned_data
            files = [(f.name, f.read(), f.content_type) for f in data["files"]]
            if original and mode == "forward" and data["keep_attachments"]:
                from .imap import attachment_payload

                for a in original.attachments:
                    found = attachment_payload(original.raw, a.index)
                    if found:
                        files.append((a.filename, found[1], a.content_type))
            msg = compose(ms, data["to"], data["subject"], data["body"], cc=data["cc"], bcc=data["bcc"],
                          files=files, in_reply_to=original.message_id if original and mode != "forward" else "",
                          references=original.references if original and mode != "forward" else "")
            try:
                with get_connection(fail_silently=False) as connection:
                    connection.send_messages([msg])
            except Exception as exc:  # noqa: BLE001 — показываем редактору, что ответил сервер
                form.add_error(None, f"Письмо не отправлено: {type(exc).__name__}: {exc}")
            else:
                after_send(request, ms, msg, original, mode, folder, uid)
                messages.success(request, "Письмо отправлено: " + ", ".join(data["to"]))
                return redirect(message_url(folder, uid) if original else list_url("INBOX"))
    else:
        initial = {"mode": mode, "uid": uid or "", "folder": folder, "body": f"\n\n{ms.signature}"
                   if ms.signature else ""}
        if original:
            initial.update(build_reply(original, mode, ms.signature))
        elif request.GET.get("to"):
            initial["to"] = request.GET["to"][:300]
        form = ComposeForm(initial=initial)
    titles = {"reply": "Ответ", "all": "Ответ всем", "forward": "Пересылка"}
    return render(request, "admin/inbox/compose.html", ctx(
        request, admin_site, title=titles.get(mode, "Новое письмо"), form=form, original=original, mode=mode,
        folder=folder, forward_files=original.attachments if original and mode == "forward" else [],
    ))


def after_send(request, ms, msg, original, mode, folder, uid) -> None:
    """Копия в «Отправленные» (если включено) и отметка «отвечено» на исходном письме."""
    if not ms.can_read or not (ms.save_sent_copy or (original and mode in {"reply", "all"})):
        return
    try:
        with Mailbox(ms) as box:
            if ms.save_sent_copy:
                sent = box.folder_by_role("sent")
                if sent:
                    box.append(sent.name, msg.message().as_bytes())
            if original and mode in {"reply", "all"}:
                box.set_flag(folder, [uid], "\\Answered")
    except MailError as exc:
        messages.warning(request, f"Письмо ушло, но ящик не обновился: {exc}")
    imap.forget_folders(ms)


# --- настройки ------------------------------------------------------------------------------------------


def check_connection(ms) -> tuple[bool, str]:
    """Пробует войти на SMTP и IMAP. Ничего не отправляет."""
    lines, ok = [], True
    try:
        backend = smtp_for(ms, fail_silently=False)
        backend.open()
        backend.close()
        lines.append(f"✓ Отправка (SMTP {ms.smtp_host}:{ms.smtp_port}) — вход выполнен")
    except Exception as exc:  # noqa: BLE001
        ok = False
        lines.append(f"✗ Отправка (SMTP {ms.smtp_host}:{ms.smtp_port}) — {type(exc).__name__}: {exc}")
    if ms.imap_host:
        try:
            with Mailbox(ms) as box:
                n = box.unseen_inbox()
            lines.append(f"✓ Чтение (IMAP {ms.imap_host}:{ms.imap_port}) — вход выполнен, непрочитанных: {n}")
        except MailError as exc:
            ok = False
            lines.append(f"✗ Чтение (IMAP {ms.imap_host}:{ms.imap_port}) — {exc}")
    return ok, "\n".join(lines)


def mail_settings(request, admin_site):
    ms = MailSettings.load()
    form = SettingsForm(instance=ms)
    test_form = TestSendForm(initial={"to": request.user.email})
    if request.method == "POST":
        action = request.POST.get("action", "save")
        if action == "save":
            form = SettingsForm(request.POST, instance=ms)
            if form.is_valid():
                ms = form.save()
                conf.forget()
                imap.drop_pool()
                imap.forget_folders(ms)
                if ms.address and ms.has_password and not ms.password:
                    messages.error(request, "Сохранённый пароль не расшифровывается (сменился ключ сайта) — "
                                   "введите его заново.")
                elif ms.can_send:
                    ok, report = check_connection(ms)
                    store_check(ms, ok, report)
                    (messages.success if ok else messages.error)(request, "Сохранено. " + report)
                else:
                    messages.success(request, "Сохранено.")
                return redirect("admin:inbox-settings")
        elif action == "check":
            if not ms.can_send:
                messages.error(request, "Сначала сохраните адрес, пароль и SMTP-сервер.")
            else:
                ok, report = check_connection(ms)
                store_check(ms, ok, report)
                (messages.success if ok else messages.error)(request, report)
            return redirect("admin:inbox-settings")
        elif action == "test":
            test_form = TestSendForm(request.POST)
            if not ms.can_send:
                messages.error(request, "Сначала сохраните адрес, пароль и SMTP-сервер.")
                return redirect("admin:inbox-settings")
            if test_form.is_valid():
                to = test_form.cleaned_data["to"]
                msg = compose(ms, [to], "Проверка почты TutFlorida",
                              "Это тестовое письмо из админки TutFlorida. Если вы его видите — отправка работает, "
                              "и читатели получат коды входа.\n\n" + ms.signature)
                try:
                    with get_connection(fail_silently=False) as connection:
                        connection.send_messages([msg])
                except Exception as exc:  # noqa: BLE001
                    messages.error(request, f"Не отправлено: {type(exc).__name__}: {exc}")
                else:
                    messages.success(request, f"Тестовое письмо отправлено на {to}. Проверьте ящик и папку «Спам».")
                return redirect("admin:inbox-settings")
    from django.conf import settings as dj

    return render(request, "admin/inbox/settings.html", ctx(
        request, admin_site, title="Настройки почты", form=form, test_form=test_form, ms=ms,
        env_host=dj.EMAIL_HOST, login_open=conf.email_ready(),
    ))


def store_check(ms, ok: bool, report: str) -> None:
    ms.last_check_at, ms.last_check_ok, ms.last_check_message = timezone.now(), ok, report
    ms.save(update_fields=["last_check_at", "last_check_ok", "last_check_message"])


# --- маршруты -------------------------------------------------------------------------------------------


def urls(admin_site) -> list:
    from django.urls import path

    def view(fn, perm="inbox.use_mailbox"):
        guarded = needs(perm)(fn)

        @wraps(fn)
        def bound(request, *args, **kwargs):
            return guarded(request, admin_site, *args, **kwargs)

        return admin_site.admin_view(bound)

    return [
        path("pochta/", view(mail_list), name="inbox-list"),
        path("pochta/pismo/<int:uid>/", view(mail_message), name="inbox-message"),
        path("pochta/pismo/<int:uid>/html/", view(mail_html), name="inbox-html"),
        path("pochta/pismo/<int:uid>/vlozhenie/<int:index>/", view(mail_attachment), name="inbox-attachment"),
        path("pochta/pismo/<int:uid>/eml/", view(mail_eml), name="inbox-eml"),
        path("pochta/dejstvie/", view(mail_action), name="inbox-action"),
        path("pochta/napisat/", view(mail_compose), name="inbox-compose"),
        path("pochta/nastrojki/", view(mail_settings, "inbox.change_mailsettings"), name="inbox-settings"),
    ]
