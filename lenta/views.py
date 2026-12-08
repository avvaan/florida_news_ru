from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from comments.models import Comment as NewsComment
from directory.views import ip_hash
from immigration import accounts
from news.models import Article, Region

from . import feed as feed_mod
from . import moderation, rating
from .forms import CodeForm, CommentForm, LoginForm, PostForm, ProfileForm, SetupForm
from .models import Like, Post, PostComment, Profile, Status

SESSION_EMAIL = "lenta_login_email"
SESSION_NEXT = "lenta_login_next"
BLOGS_PER_PAGE = 24
TABS = ("posts", "comments", "replies", "rating", "profile")


# --- Помощники -------------------------------------------------------------------

def profile_of(user) -> Profile | None:
    if not user.is_authenticated:
        return None
    return Profile.objects.filter(user=user).first()


def safe_next(request, fallback: str) -> str:
    target = request.POST.get("next") or request.GET.get("next") or ""
    if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()},
                                                  require_https=request.is_secure()):
        return target
    return fallback


def need_profile(request):
    """Редирект, если писать нельзя: не вошёл — на вход, нет профиля — на «как вас подписывать»."""
    nxt = safe_next(request, request.META.get("HTTP_REFERER") or reverse("lenta:feed"))
    if not request.user.is_authenticated:
        return redirect(f"{reverse('lenta:login')}?next={nxt}")
    if profile_of(request.user) is None:
        return redirect(f"{reverse('lenta:setup')}?next={nxt}")
    return None


def top_members(limit: int = 5):
    return list(Profile.objects.filter(is_bot=False, rating__gt=0).order_by("-rating", "name")[:limit])


# --- Лента -----------------------------------------------------------------------

@never_cache
def feed(request):
    show = request.GET.get("show", "all")
    show = show if show in feed_mod.SHOW else "all"
    region = Region.objects.filter(slug=request.GET.get("region")).first()
    before = feed_mod.parse_before(request.GET.get("before"))
    items, next_cursor = feed_mod.page(user=request.user, show=show, before=before, region=region)
    profile = profile_of(request.user)
    mine = feed_mod.own_unpublished(request.user) if before is None else []
    return render(request, "lenta/feed.html", {
        "items": items, "next_cursor": next_cursor, "show": show, "region": region, "regions": Region.objects.all(),
        "is_first": before is None, "profile": profile, "form": PostForm(), "mine": mine,
        "mine_fresh": any(p.status == Status.PENDING and timezone.now() - p.created_at < timedelta(minutes=2)
                          for p in mine),
        "top_members": top_members(), "bots": Profile.objects.filter(is_bot=True).order_by("pk"),
        "email_ready": settings.EMAIL_CONFIGURED,
    })


@require_POST
def post_create(request):
    if response := need_profile(request):
        return response
    profile = profile_of(request.user)
    form = PostForm(request.POST)
    if profile.is_banned:
        form.add_error(None, _("Публиковать посты вам сейчас нельзя. Напишите редакции, если это ошибка."))
    elif Post.objects.filter(author=request.user, created_at__gte=timezone.now() - timedelta(hours=24)).count() \
            >= moderation.POSTS_PER_DAY:
        form.add_error(None, _("Не больше %(n)s постов в сутки. Продолжим завтра!") % {"n": moderation.POSTS_PER_DAY})
    if form.is_valid():
        post = form.save(commit=False)
        post.author = request.user
        post.ip_hash = ip_hash(request)
        post.save()
        moderation.start_moderation(post)
        return redirect(f"{reverse('lenta:feed')}#my-posts")
    return render(request, "lenta/post_form_page.html", {"form": form, "profile": profile}, status=400)


def _comments_tree(post: Post, user):
    qs = post.comments.filter(Q(status=Status.APPROVED) | Q(author_id=user.pk if user.is_authenticated else None,
                                                             status__in=[Status.PENDING, Status.REJECTED])) \
        .select_related("author__lenta_profile")
    if user.is_authenticated:
        qs = qs.annotate(liked=Exists(Like.objects.filter(user=user, comment=OuterRef("pk"))))
    comments = list(qs.order_by("created_at"))
    by_parent: dict = {}
    for c in comments:
        by_parent.setdefault(c.parent_id, []).append(c)
    top = by_parent.get(None, [])
    for c in top:  # ответы показываем одним уровнем под комментарием, даже ответы на ответы
        c.thread = []
        stack = list(by_parent.get(c.pk, []))
        while stack:
            r = stack.pop(0)
            c.thread.append(r)
            stack[0:0] = by_parent.get(r.pk, [])
        c.thread.sort(key=lambda r: r.created_at)
    return top, len([c for c in comments if c.status == Status.APPROVED])


@never_cache
def post_detail(request, pk):
    qs = feed_mod.posts_qs(request.user) if request.user.is_authenticated else Post.objects.select_related(
        "author__lenta_profile", "region")
    post = qs.filter(pk=pk).first()
    if post is None or (post.status != Status.APPROVED and post.author_id != request.user.pk
                        and not request.user.is_staff):
        raise Http404
    comments, count = _comments_tree(post, request.user)
    reply_to = request.GET.get("reply")
    reply_to = int(reply_to) if reply_to and reply_to.isdigit() else None
    # «Ответить» на ответ: форма появляется под веткой, в которой он стоит.
    roots = {r.pk: c.pk for c in comments for r in c.thread}
    reply_to = roots.get(reply_to, reply_to)
    return render(request, "lenta/post.html", {
        "post": post, "comments": comments, "comments_total": count, "profile": profile_of(request.user),
        "form": CommentForm(), "reply_to": reply_to,
        "author": getattr(post.author, "lenta_profile", None),
        "fresh_pending": any(c.status == Status.PENDING and c.author_id == request.user.pk
                             and timezone.now() - c.created_at < timedelta(minutes=2)
                             for c in comments + [r for c in comments for r in c.thread]),
    })


@require_POST
def comment_create(request, pk):
    post = get_object_or_404(Post, pk=pk, status=Status.APPROVED)
    if response := need_profile(request):
        return response
    profile = profile_of(request.user)
    form = CommentForm(request.POST)
    recent = PostComment.objects.filter(author=request.user)
    if profile.is_banned:
        form.add_error(None, _("Писать комментарии вам сейчас нельзя. Напишите редакции, если это ошибка."))
    elif recent.filter(created_at__gte=timezone.now() - timedelta(hours=1)).count() >= moderation.COMMENTS_PER_HOUR \
            or recent.filter(created_at__gte=timezone.now() - timedelta(hours=24)).count() >= moderation.COMMENTS_PER_DAY:
        form.add_error(None, _("Слишком много комментариев подряд. Передохните немного."))
    if form.is_valid():
        parent = None
        if pid := form.cleaned_data.get("parent"):
            parent = post.comments.filter(pk=pid, status=Status.APPROVED).first()
        comment = PostComment.objects.create(post=post, author=request.user, parent=parent,
                                             text=form.cleaned_data["text"], ip_hash=ip_hash(request))
        moderation.start_moderation(comment)
        return redirect(f"{post.get_absolute_url()}#c-{comment.pk}")
    return render(request, "lenta/comment_form_page.html", {"form": form, "post": post}, status=400)


MODELS = {"post": Post, "comment": PostComment}


@require_POST
def like(request, kind, pk):
    """Лайк или снятие лайка. Без JavaScript: POST и возврат на ту же страницу к тому же месту."""
    if kind not in (*MODELS, "news"):
        raise Http404
    if not request.user.is_authenticated:
        return redirect(f"{reverse('lenta:login')}?next={safe_next(request, reverse('lenta:feed'))}")
    if kind == "news":
        target = get_object_or_404(Article.objects.published(), pk=pk)
        anchor = f"n-{pk}"
    else:
        target = get_object_or_404(MODELS[kind], pk=pk, status=Status.APPROVED)
        anchor = f"{'p' if kind == 'post' else 'c'}-{pk}"
    field = "article" if kind == "news" else kind
    existing = Like.objects.filter(user=request.user, **{field: target}).first()
    if existing:
        existing.delete()
        delta = -1
    else:
        try:
            with transaction.atomic():
                Like.objects.create(user=request.user, **{field: target})
            delta = 1
        except IntegrityError:  # двойной клик
            delta = 0
    if kind != "news" and delta:
        moderation.bump_likes(target, delta)
        if target.author_id != request.user.pk:
            rating.recalc(target.author)
    return redirect(f"{safe_next(request, reverse('lenta:feed'))}#{anchor}")


@require_POST
def report(request, kind, pk):
    if kind not in MODELS:
        raise Http404
    if not request.user.is_authenticated:
        return redirect(f"{reverse('lenta:login')}?next={safe_next(request, reverse('lenta:feed'))}")
    target = get_object_or_404(MODELS[kind], pk=pk, status=Status.APPROVED)
    moderation.report(target, request.user)
    messages.success(request, _("Спасибо, жалоба принята. Редакция посмотрит."))
    fallback = target.get_absolute_url() if kind == "post" else target.post.get_absolute_url()
    return redirect(safe_next(request, fallback))


@require_POST
def delete(request, kind, pk):
    if kind not in MODELS:
        raise Http404
    target = get_object_or_404(MODELS[kind], pk=pk, author_id=request.user.pk)
    if target.status != Status.DELETED:
        target.status = Status.DELETED
        target.save(update_fields=["status"])
        moderation.after_change(target)
    messages.success(request, _("Удалено."))
    return redirect(safe_next(request, reverse("lenta:cabinet")))


# --- Блоги -----------------------------------------------------------------------

def blogs(request):
    """Страница «Блоги»: карточки блогов участников, у кого есть хотя бы один пост."""
    latest = Post.objects.published().order_by("-created_at")
    qs = (Profile.objects.filter(user__lenta_posts__status=Status.APPROVED).distinct()
          .order_by("is_bot", "-rating", "name"))
    page_obj = Paginator(qs, BLOGS_PER_PAGE).get_page(request.GET.get("page") or 1)
    cards = []
    for p in page_obj.object_list:
        posts = latest.filter(author=p.user)
        cards.append({"profile": p, "count": posts.count(), "last": posts.first()})
    return render(request, "lenta/blogs.html", {"cards": cards, "page_obj": page_obj,
                                                "profile": profile_of(request.user)})


def blog(request, slug):
    owner = get_object_or_404(Profile.objects.select_related("user"), slug=slug)
    posts = feed_mod.posts_qs(request.user).filter(author=owner.user).order_by("-created_at")
    page_obj = Paginator(posts, 15).get_page(request.GET.get("page") or 1)
    for p in page_obj.object_list:
        p.feed_kind = "post"
    stats = rating.breakdown(owner.user)
    return render(request, "lenta/blog.html", {
        "owner": owner, "page_obj": page_obj, "items": page_obj.object_list, "stats": stats,
        "place": rating.place(owner) if not owner.is_bot else None, "profile": profile_of(request.user),
        "is_me": request.user.is_authenticated and owner.user_id == request.user.pk, "form": PostForm(),
    })


# --- Кабинет ---------------------------------------------------------------------

def replies_to(user):
    """Комментарии других к моим постам и ответы на мои комментарии."""
    return (PostComment.objects.filter(status=Status.APPROVED)
            .filter(Q(post__author=user) | Q(parent__author=user)).exclude(author=user)
            .select_related("author__lenta_profile", "post", "parent").order_by("-created_at"))


def unread_replies(user, profile: Profile) -> int:
    return replies_to(user).filter(created_at__gt=profile.replies_seen_at).count()


@never_cache
def cabinet(request, tab="posts"):
    if not request.user.is_authenticated:
        return redirect(f"{reverse('lenta:login')}?next={request.path}")
    profile = profile_of(request.user)
    if profile is None:
        return redirect(f"{reverse('lenta:setup')}?next={request.path}")
    if tab not in TABS:
        raise Http404
    user = request.user
    context = {"profile": profile, "tab": tab, "unread": unread_replies(user, profile)}
    if tab == "posts":
        context["posts"] = Paginator(Post.objects.filter(author=user).exclude(status=Status.DELETED),
                                     20).get_page(request.GET.get("page") or 1)
    elif tab == "comments":
        context["comments"] = list(PostComment.objects.filter(author=user).exclude(status=Status.DELETED)
                                   .select_related("post").order_by("-created_at")[:100])
        context["news_comments"] = list(NewsComment.objects.filter(email__iexact=user.email)
                                        .select_related("article", "listing").order_by("-created_at")[:50]) \
            if user.email else []
    elif tab == "replies":
        seen = profile.replies_seen_at
        replies = list(replies_to(user)[:100])
        for r in replies:
            r.is_new = r.created_at > seen
        context["replies"] = replies
        profile.replies_seen_at = timezone.now()
        profile.save(update_fields=["replies_seen_at"])
        context["unread"] = 0
    elif tab == "rating":
        context.update(stats=rating.breakdown(user), place=rating.place(profile), likes=rating.total_likes(user),
                       members=Profile.objects.filter(is_bot=False).count(), top=top_members(10),
                       points={"post": rating.POINTS_POST, "comment": rating.POINTS_COMMENT,
                               "like": rating.POINTS_LIKE})
    elif tab == "profile":
        form = ProfileForm(request.POST or None, instance=profile)
        if request.method == "POST" and form.is_valid():
            form.save()
            messages.success(request, _("Профиль сохранён."))
            return redirect("lenta:cabinet-tab", tab="profile")
        context["form"] = form
    return render(request, "lenta/cabinet.html", context)


# --- Вход ------------------------------------------------------------------------

@never_cache
def login_start(request):
    nxt = safe_next(request, reverse("lenta:feed"))
    if request.user.is_authenticated:
        return redirect(nxt)
    if not settings.EMAIL_CONFIGURED:
        messages.error(request, _("Вход пока не настроен. Загляните позже."))
        return redirect("lenta:feed")
    form = LoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        email = accounts.normalize(form.cleaned_data["email"])
        request.session[SESSION_NEXT] = nxt
        if form.cleaned_data.get("company"):  # ловушка для ботов
            return redirect("lenta:login-code")
        if accounts.is_staff_email(email):
            # Сотрудники входят через админку; отвечаем как всем, письмо не отправляем.
            request.session[SESSION_EMAIL] = email
            return redirect("lenta:login-code")
        if accounts.too_many_codes(email, request):
            form.add_error(None, _("Слишком много запросов кода. Попробуйте через 15 минут."))
        else:
            try:
                accounts.send_code(email, request, where=_("в ленту и блоги TutFlorida"))
            except Exception:  # noqa: BLE001 — сбой почты не должен давать 500
                form.add_error(None, _("Не получилось отправить письмо. Попробуйте позже."))
            else:
                request.session[SESSION_EMAIL] = email
                return redirect("lenta:login-code")
    return render(request, "lenta/login.html", {"form": form, "next": nxt})


@never_cache
def login_code(request):
    email = request.session.get(SESSION_EMAIL)
    if not email:
        return redirect("lenta:login")
    form = CodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if accounts.check_code(email, form.cleaned_data["code"]):
            user = accounts.user_for(email)
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            nxt = request.session.pop(SESSION_NEXT, None) or reverse("lenta:feed")
            request.session.pop(SESSION_EMAIL, None)
            if profile_of(user) is None:
                return redirect(f"{reverse('lenta:setup')}?next={nxt}")
            return redirect(nxt)
        form.add_error("code", _("Код неверный или устарел. Запросите новый."))
    return render(request, "lenta/code.html", {"form": form, "email": email})


@never_cache
def setup(request):
    """Первый вход: как подписывать посты и как назвать блог."""
    if not request.user.is_authenticated:
        return redirect("lenta:login")
    nxt = safe_next(request, reverse("lenta:feed"))
    if profile_of(request.user):
        return redirect(nxt)
    form = SetupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        profile = form.save(commit=False)
        profile.user = request.user
        profile.ip_hash = ip_hash(request)
        profile.save()
        messages.success(request, _("Добро пожаловать в ленту, %(name)s!") % {"name": profile.name})
        return redirect(nxt)
    return render(request, "lenta/setup.html", {"form": form, "next": nxt})


@require_POST
def logout_view(request):
    logout(request)
    return redirect("lenta:feed")

