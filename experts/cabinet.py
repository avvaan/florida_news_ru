"""Кабинет специалиста: /kabinet/ekspert/. Видит только свои вопросы, статьи, профиль и статистику."""

from __future__ import annotations

from datetime import timedelta
from functools import wraps

from django.contrib import messages
from django.db.models import Count, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import photos, service
from .forms import AnswerForm, ArticleForm, ProfileForm
from .models import Answer, Article, ContactClick, Expert, Question

STATS_DAYS = 30


def expert_required(view):
    @wraps(view)
    @never_cache
    def wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"{reverse('lenta:login')}?next={request.path}")
        expert = Expert.objects.filter(user=request.user).first()
        if expert is None:  # вошёл читателем или администратором: у специалиста свой адрес
            return render(request, "experts/cabinet/wrong_account.html", status=403)
        return view(request, expert, *args, **kwargs)
    return wrapped


def show(request, expert, tab: str, template: str, context: dict, status: int = 200):
    return render(request, template, {"expert": expert, "tab": tab, "new_count": service.new_count(expert),
                                      **context}, status=status)


# --- вопросы ----------------------------------------------------------------------------------

@expert_required
def questions(request, expert):
    answers = expert.answers.select_related("question__topic").order_by("-created_at")[:100]
    return show(request, expert, "questions", "experts/cabinet/questions.html", {
        "inbox": list(service.inbox(expert)), "answers": answers})


def _question_for(expert, pk) -> Question:
    """Вопрос из входящих или тот, на который специалист уже ответил. Чужой — 404."""
    item = service.inbox(expert).filter(pk=pk).first()
    return item or get_object_or_404(
        Question.objects.select_related("topic"), pk=pk, answers__expert=expert,
        status__in=[Question.Status.OPEN, Question.Status.ANSWERED, Question.Status.CLOSED])


@expert_required
def question(request, expert, pk):
    item = _question_for(expert, pk)
    mine = Answer.objects.filter(question=item, expert=expert).first()
    form = AnswerForm(request.POST or None, instance=mine)
    if request.method == "POST" and form.is_valid():
        service.publish_answer(item, expert, form.cleaned_data["text"])
        if expert.is_active:
            messages.success(request, _("Ответ опубликован. Спасибо!"))
        else:
            messages.success(request, _("Ответ сохранён. Он появится на сайте, когда редакция откроет вашу страницу."))
        return redirect("experts:cabinet")
    others = Answer.objects.visible().filter(question=item).exclude(expert=expert).select_related("expert")
    return show(request, expert, "questions", "experts/cabinet/question.html", {
        "item": item, "form": form, "mine": mine, "others": others}, status=400 if form.errors else 200)


@expert_required
@require_POST
def decline(request, expert, pk):
    service.decline(get_object_or_404(service.inbox(expert), pk=pk), expert)
    messages.success(request, _("Хорошо, этот вопрос больше не покажем."))
    return redirect("experts:cabinet")


# --- статьи -------------------------------------------------------------------------------------

@expert_required
def articles(request, expert):
    return show(request, expert, "articles", "experts/cabinet/articles.html", {
        "articles": expert.articles.order_by("-created_at")})


def _store(article: Article, title: str, text: str) -> None:
    """Черновик правим на месте, а опубликованную статью — в отдельных полях, чтобы сайт не менялся до проверки."""
    if article.status == Article.Status.PUBLISHED:
        article.new_title, article.new_text = title, text
    else:
        article.title, article.text = title, text
    article.save()


@expert_required
def article(request, expert, pk=None):
    item = get_object_or_404(Article, pk=pk, expert=expert) if pk else None
    if item and item.status == Article.Status.HIDDEN:
        raise Http404
    locked = item is not None and item.submitted_at is not None  # ждёт редакцию: правка сбила бы проверку
    action = request.POST.get("action", "draft")
    if request.method == "POST" and locked:
        if action == "recall":
            if item.status == Article.Status.REVIEW:
                item.status = Article.Status.DRAFT
            item.submitted_at = None
            item.save()
            messages.success(request, _("Статья снова у вас, можно править."))
        return redirect("experts:cabinet-article", pk=item.pk)
    final = action == "submit"
    initial = {"title": item.edit_title, "text": item.edit_text} if item else None
    form = ArticleForm(request.POST or None, final=final, initial=initial)
    if request.method == "POST" and form.is_valid():
        item = item or Article(expert=expert)
        if item.status == Article.Status.PUBLISHED and not form.cleaned_data["text"]:
            form.add_error("text", _("Текст не может быть пустым."))
        else:
            _store(item, form.cleaned_data["title"], form.cleaned_data["text"])
            if not final:
                messages.success(request, _("Черновик сохранён."))
                return redirect("experts:cabinet-article", pk=item.pk)
            service.submit_article(item)
            messages.success(request, _("Статья опубликована.") if expert.is_trusted else
                             _("Статья ушла редакции. Когда её одобрят, придёт письмо."))
            return redirect("experts:cabinet-articles")
    return show(request, expert, "articles", "experts/cabinet/article.html", {
        "item": item, "form": form, "locked": locked}, status=400 if form.errors else 200)


@expert_required
@require_POST
def article_delete(request, expert, pk):
    """Удалить можно только то, чего читатели ещё не видели."""
    item = get_object_or_404(Article, pk=pk, expert=expert, published_at=None)
    item.delete()
    messages.success(request, _("Черновик удалён."))
    return redirect("experts:cabinet-articles")


# --- профиль ------------------------------------------------------------------------------------

@expert_required
def profile(request, expert):
    from core.images import ImageError

    form = ProfileForm(request.POST or None, request.FILES or None, instance=expert)
    if request.method == "POST" and form.is_valid():
        form.save()
        try:
            if form.photo_bytes:
                photos.replace(expert, form.photo_bytes)
        except ImageError:
            messages.error(request, _("Профиль сохранён, но фото не загрузилось. Попробуйте ещё раз."))
        else:
            messages.success(request, _("Профиль сохранён."))
        return redirect("experts:cabinet-profile")
    return show(request, expert, "profile", "experts/cabinet/profile.html", {"form": form},
                status=400 if form.errors else 200)


# --- статистика ----------------------------------------------------------------------------------

def _paths(obj) -> list[str]:
    """Адреса страницы на русской и украинской версиях сайта — так их пишет счётчик."""
    result = []
    for code in ("ru", "uk"):
        with translation.override(code):
            result.append(obj.get_absolute_url())
    return result


def collect_stats(expert: Expert, days: int = STATS_DAYS) -> dict:
    from stats.models import Hit

    since = timezone.localdate() - timedelta(days=days - 1)
    pages = [("profile", expert, expert.name)]
    pages += [("article", a, a.title) for a in expert.articles.filter(status=Article.Status.PUBLISHED)
              .select_related("expert")]
    pages += [("question", q, q.title) for q in Question.objects.published().filter(answers__expert=expert).distinct()]
    by_path = {path: n for n, (_kind, obj, _title) in enumerate(pages) for path in _paths(obj)}
    views = [0] * len(pages)
    rows = Hit.objects.filter(is_bot=False, date__gte=since, path__in=list(by_path)).values("path") \
        .annotate(n=Count("pk"))
    for row in rows:
        views[by_path[row["path"]]] += row["n"]
    table = [{"kind": kind, "title": title, "url": obj.get_absolute_url(), "views": views[n]}
             for n, (kind, obj, title) in enumerate(pages)]
    clicks = dict(expert.clicks.filter(date__gte=since).values_list("kind").annotate(n=Sum("count")))
    return {
        "total": sum(views), "phone": clicks.get(ContactClick.Kind.PHONE, 0),
        "email": clicks.get(ContactClick.Kind.EMAIL, 0), "site": clicks.get(ContactClick.Kind.SITE, 0),
        "answers": expert.answers.filter(is_hidden=False).count(),
        "pages": sorted(table, key=lambda row: -row["views"]), "days": days,
    }


@expert_required
def stats(request, expert):
    return show(request, expert, "stats", "experts/cabinet/stats.html", {"stats": collect_stats(expert)})
