"""Путь вопроса: проверка → специалисты → ответ → сайт. Напоминания и чистка — команда experts_tick."""

from __future__ import annotations

import logging
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import mail
from .models import Answer, Article, Expert, Question

log = logging.getLogger(__name__)

REMIND_AFTER = timedelta(days=3)
ESCALATE_AFTER = timedelta(days=2)   # после напоминания
CLOSE_AFTER = timedelta(days=21)
UNCONFIRMED_TTL = timedelta(hours=48)
PERSONAL_DATA_TTL = timedelta(days=30)
ALSO_ANSWER_DAYS = 14  # столько дней после первого ответа другие специалисты темы могут добавить свой

S = Question.Status


# --- кому виден вопрос --------------------------------------------------------------------

def recipients(question: Question) -> list[Expert]:
    """Кому писать о вопросе: адресату, а если вопрос общий или открыт теме — всем её специалистам."""
    experts = Expert.objects.answering().exclude(pk__in=question.declined_by.values("pk")) \
        .exclude(answers__question=question)
    if question.expert_id and not question.open_to_topic:
        return list(experts.filter(pk=question.expert_id))
    return list(experts.filter(Q(topics=question.topic) | Q(pk=question.expert_id)).distinct())


def inbox(expert: Expert):
    """Вопросы, на которые этот специалист может ответить: новые и недавно отвеченные другими."""
    fresh = timezone.now() - timedelta(days=ALSO_ANSWER_DAYS)
    mine = Q(expert=expert) | Q(topic__in=expert.topics.all()) & (Q(expert=None) | Q(open_to_topic=True))
    return (Question.objects.filter(mine)
            .filter(Q(status=S.OPEN) | Q(status=S.ANSWERED, published_at__gte=fresh))
            .exclude(declined_by=expert).exclude(answers__expert=expert)
            .select_related("topic", "expert").order_by("-status", "opened_at").distinct())


def new_count(expert: Expert) -> int:
    return inbox(expert).filter(status=S.OPEN).count()


# --- движение вопроса ---------------------------------------------------------------------

def notify(question: Question) -> int:
    """Письма специалистам. Время ставим, только если письмо ушло хоть кому-то: иначе повторит experts_tick."""
    if question.expert_id and not question.open_to_topic and not question.expert.can_be_asked:
        question.open_to_topic = True  # адресата сняли с сайта, пока вопрос проверялся
        question.save(update_fields=["open_to_topic"])
    sent = sum(mail.new_question(expert, question) for expert in recipients(question))
    if sent:
        question.notified_at = timezone.now()
        question.save(update_fields=["notified_at"])
    return sent


def open_question(question: Question) -> None:
    question.status = S.OPEN
    question.opened_at = timezone.now()
    question.save()
    notify(question)


def open_to_topic(question: Question) -> None:
    """Адресат не ответил или отказался: вопрос видят все специалисты темы."""
    already = {e.pk for e in recipients(question)}
    question.open_to_topic = True
    question.escalated_at = question.escalated_at or timezone.now()
    question.save(update_fields=["open_to_topic", "escalated_at"])
    for expert in recipients(question):
        if expert.pk not in already:
            mail.new_question(expert, question)


def decline(question: Question, expert: Expert) -> None:
    question.declined_by.add(expert)
    if question.status == S.OPEN and question.expert_id == expert.pk and not question.open_to_topic:
        open_to_topic(question)


def publish_answer(question: Question, expert: Expert, text: str) -> Answer:
    """Новый ответ сразу на сайте. Повторное сохранение той же формы правит ответ, а не создаёт второй."""
    now = timezone.now()
    with transaction.atomic():
        question = Question.objects.select_for_update().get(pk=question.pk)
        answer, created = Answer.objects.get_or_create(question=question, expert=expert, defaults={"text": text})
        if not created and answer.text != text:
            answer.text, answer.updated_at = text, now
            answer.save(update_fields=["text", "updated_at"])
        if question.status in (S.OPEN, S.CLOSED):
            question.status = S.ANSWERED
        question.published_at = question.published_at or now
        question.save(update_fields=["status", "published_at"])
    if created and expert.is_active:
        tell_asker(answer)
    return answer


def tell_asker(answer: Answer) -> None:
    if answer.question.status == S.ANSWERED and mail.asker_answered(answer):
        answer.asker_notified_at = timezone.now()
        answer.save(update_fields=["asker_notified_at"])


# --- статьи ---------------------------------------------------------------------------------

def submit_article(article: Article) -> None:
    """Кнопка «Отправить»: у доверенного автора — сразу на сайт, у остальных — редакции."""
    if article.expert.is_trusted:
        publish_article(article, notify_author=False)
        return
    if article.status != Article.Status.PUBLISHED:
        article.status = Article.Status.REVIEW
    article.submitted_at = timezone.now()
    article.editor_note = ""
    article.save()
    mail.editor_article(article)


def publish_article(article: Article, *, notify_author: bool = True) -> None:
    now = timezone.now()
    if article.has_revision:
        article.title, article.text = article.new_title or article.title, article.new_text
        article.new_title = article.new_text = ""
    if article.published_at:
        article.revised_at = now
    else:
        article.published_at = now
    article.status = Article.Status.PUBLISHED
    article.editor_note = ""
    article.submitted_at = None
    article.save()
    if notify_author and article.expert.is_active:
        mail.article_published(article)


def return_article(article: Article) -> None:
    """Вернуть автору. Опубликованная статья остаётся на сайте со старым текстом, возвращаются только правки."""
    if article.status != Article.Status.PUBLISHED:
        article.status = Article.Status.RETURNED
    article.submitted_at = None
    article.save()
    mail.article_returned(article)


# --- регулярная работа ----------------------------------------------------------------------

def tick(say=lambda text: None) -> dict:
    """Раз в час: повторить сорвавшееся, напомнить, открыть вопрос теме, закрыть старое, стереть личные данные."""
    from . import moderation

    now = timezone.now()
    done = {"moderated": moderation.moderate_pending(), "notified": 0, "reminded": 0, "escalated": 0, "closed": 0,
            "purged": 0}

    for q in Question.objects.filter(status=S.OPEN, notified_at=None).select_related("topic", "expert"):
        done["notified"] += bool(notify(q))

    for a in Answer.objects.visible().filter(asker_notified_at=None, question__status=S.ANSWERED,
                                             created_at__gte=now - timedelta(days=3)) \
            .exclude(question__email="").select_related("question", "expert"):
        tell_asker(a)

    for q in Question.objects.filter(status=S.OPEN, reminded_at=None, opened_at__lt=now - REMIND_AFTER) \
            .select_related("topic", "expert"):
        for expert in recipients(q):
            mail.reminder(expert, q)
        q.reminded_at = now
        q.save(update_fields=["reminded_at"])
        done["reminded"] += 1

    for q in Question.objects.filter(status=S.OPEN, reminded_at__lt=now - ESCALATE_AFTER, escalated_at=None) \
            .select_related("topic", "expert"):
        open_to_topic(q)
        mail.editor_unanswered(q)
        done["escalated"] += 1

    for q in Question.objects.filter(status=S.OPEN, opened_at__lt=now - CLOSE_AFTER):
        q.status = S.CLOSED
        q.save(update_fields=["status"])
        mail.asker_closed(q)
        done["closed"] += 1

    Question.objects.filter(status=S.UNCONFIRMED, created_at__lt=now - UNCONFIRMED_TTL).delete()
    Question.objects.filter(status=S.REJECTED, created_at__lt=now - PERSONAL_DATA_TTL).delete()
    done["purged"] = (Question.objects.filter(status__in=[S.ANSWERED, S.CLOSED, S.HIDDEN])
                      .filter(Q(published_at__lt=now - PERSONAL_DATA_TTL)
                              | Q(published_at=None, created_at__lt=now - CLOSE_AFTER - PERSONAL_DATA_TTL))
                      .exclude(email="", text="", ip_hash="").update(email="", text="", ip_hash=""))
    say("Эксперты: " + ", ".join(f"{k} {v}" for k, v in done.items()))
    return done
