"""Письма раздела: специалисту, автору вопроса и редакции. Сбой почты никогда не ломает действие на сайте."""

from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import send_mail
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import override

from core.models import SiteSettings
from inbox.conf import email_ready

log = logging.getLogger(__name__)


def absolute(path: str) -> str:
    return path if path.startswith("http") else f"{settings.SITE_URL}{path}"


def _send(to: str, subject: str, body: str) -> bool:
    if not to or not email_ready():
        log.info("Эксперты: письмо не отправлено (нет адреса или почта не настроена): %s", subject)
        return False
    try:
        # Заголовок письма — одна строка: перевод строки в теме Django считает атакой и бросает ошибку.
        send_mail(" ".join(subject.split()), body, settings.DEFAULT_FROM_EMAIL, [to], fail_silently=False)
    except Exception:  # noqa: BLE001
        log.exception("Эксперты: письмо не отправлено: %s", subject)
        return False
    return True


SIGN = "\n\nTutFlorida\n"


# --- специалисту (по-русски) -----------------------------------------------------------

def invite_url(expert) -> str:
    with override("ru"):
        return absolute(reverse("experts:invite", args=[expert.invite_token]))


def signup_url(invitation) -> str:
    with override("ru"):
        return absolute(reverse("experts:signup", args=[invitation.token]))


def invite(expert) -> bool:
    return _send(expert.email, "Ваш кабинет на TutFlorida", (
        f"Здравствуйте, {expert.name}!\n\n"
        "Для вас готова страница специалиста на TutFlorida — сайте для русскоязычных жителей Флориды. "
        "В кабинете вы отвечаете на вопросы читателей, пишете статьи и правите свой профиль.\n\n"
        f"Откройте кабинет по этой ссылке:\n{invite_url(expert)}\n\n"
        f"Ссылка действует {expert.INVITE_DAYS} дней и срабатывает один раз. Потом входите на сайте по коду, "
        f"который приходит на {expert.email}.{SIGN}"))


def _question_body(question) -> str:
    with override("ru"):
        url = absolute(question.get_cabinet_url())
    city = f"Город: {question.city}\n" if question.city else ""
    return (f"Тема: {question.topic.name}\n{city}\n{question.title}\n\n{question.public_text}\n\n"
            f"Ответить: {url}\n\n"
            "Вопрос и ответ появятся на сайте вместе, без имени автора.")


def new_question(expert, question) -> bool:
    return _send(expert.email, f"Новый вопрос: {question.title}",
                 f"Здравствуйте, {expert.name}!\n\nЧитатель задал вопрос.\n\n{_question_body(question)}{SIGN}")


def reminder(expert, question) -> bool:
    return _send(expert.email, f"Вопрос ждёт ответа: {question.title}", (
        f"Здравствуйте, {expert.name}!\n\nНа этот вопрос пока никто не ответил. Если он не по вашей части, "
        f"нажмите в кабинете «Не моя тема».\n\n{_question_body(question)}{SIGN}"))


def article_published(article) -> bool:
    with override("ru"):
        url = absolute(article.get_absolute_url())
    return _send(article.expert.email, f"Статья опубликована: {article.title}",
                 f"Здравствуйте, {article.expert.name}!\n\nВаша статья на сайте:\n{url}{SIGN}")


def article_returned(article) -> bool:
    with override("ru"):
        url = absolute(reverse("experts:cabinet-article", args=[article.pk]))
    note = f"\n\nЧто поправить:\n{article.editor_note}" if article.editor_note else ""
    return _send(article.expert.email, f"Статья ждёт правок: {article.edit_title}",
                 f"Здравствуйте, {article.expert.name}!\n\nРедакция просит поправить статью.{note}"
                 f"\n\nОткрыть: {url}{SIGN}")


# --- редакции ---------------------------------------------------------------------------

def _editor() -> str:
    return SiteSettings.load().contact_email


def editor_article(article) -> bool:
    url = absolute(reverse("admin:experts_article_change", args=[article.pk]))
    what = "Правки статьи" if article.has_revision else "Новая статья"
    return _send(_editor(), f"{what} на проверку: {article.edit_title}",
                 f"{what} от специалиста {article.expert.name} ждёт одобрения:\n{url}\n")


def editor_new_expert(expert) -> bool:
    url = absolute(reverse("admin:experts_expert_change", args=[expert.pk]))
    topics = ", ".join(t.name for t in expert.topics.all())
    return _send(_editor(), f"Новый специалист: {expert.name}", (
        f"{expert.name} создал(а) кабинет по вашей ссылке.\n\nКто это: {expert.headline}\nТемы: {topics}\n"
        f"Лицензия: {expert.license_text or 'не указана'}\n{expert.license_url}\n\n"
        f"Проверьте данные и включите «показывать на сайте»:\n{url}\n"))


def editor_unanswered(question) -> bool:
    url = absolute(reverse("admin:experts_question_change", args=[question.pk]))
    return _send(_editor(), f"Вопрос без ответа: {question.title}",
                 f"Специалисты не ответили и после напоминания. Вопрос открыт всем в теме «{question.topic.name}».\n{url}\n")


# --- автору вопроса (на языке, на котором спросил) ----------------------------------------

def confirm_code(email: str, code: str) -> None:
    """Код подтверждения. Ошибку не прячем: форма должна сказать, что письмо не ушло."""
    send_mail(
        _("Код для вопроса специалисту: %(code)s") % {"code": code},
        _("Ваш код: %(code)s\n\nВведите его на сайте TutFlorida, и мы передадим вопрос специалисту. Код действует "
          "15 минут. Если вы ничего не спрашивали, просто удалите это письмо.") % {"code": code},
        settings.DEFAULT_FROM_EMAIL, [email], fail_silently=False)


def asker_answered(answer) -> bool:
    question = answer.question
    with override(question.language):
        return _send(question.email, _("Ответ на ваш вопрос: %(title)s") % {"title": question.title}, _(
            "Здравствуйте!\n\nНа ваш вопрос ответил специалист: %(name)s, %(headline)s.\n\nПрочитать ответ:\n%(url)s\n\n"
            "Управлять вопросом или снять его с сайта:\n%(status)s\n\nTutFlorida\n") % {
                "name": answer.expert.name, "headline": answer.expert.headline,
                "url": absolute(question.get_absolute_url()), "status": absolute(question.get_status_url())})


def asker_rejected(question) -> bool:
    with override(question.language):
        return _send(question.email, _("Мы не смогли принять ваш вопрос"), _(
            "Здравствуйте!\n\nВопрос не прошёл проверку. %(why)s\n\nЗадать другой вопрос:\n%(url)s\n\nTutFlorida\n") % {
                "why": question.public_reason, "url": absolute(reverse("experts:ask"))})


def asker_closed(question) -> bool:
    with override(question.language):
        return _send(question.email, _("На ваш вопрос пока не ответили"), _(
            "Здравствуйте!\n\nНам жаль: специалисты не ответили на вопрос «%(title)s», и мы его закрыли. "
            "Попробуйте обратиться напрямую — контакты есть в справочнике:\n%(url)s\n\nTutFlorida\n") % {
                "title": question.title, "url": absolute(reverse("directory:index"))})
