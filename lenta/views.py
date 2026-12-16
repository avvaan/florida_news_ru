from __future__ import annotations

import logging
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import get_user_model, login, logout, update_session_auth_hash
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
from core import honeypot
from directory.views import ip_hash
from immigration import accounts
from inbox.conf import email_ready
from news.models import Article, Region

from . import auth, moderation, rating
from . import feed as feed_mod
from .forms import (
    CodeForm,
    CommentForm,
    EmailAddForm,
    LoginForm,
    PasswordLoginForm,
    PostForm,
    ProfileForm,
    RecoverForm,
    RegisterForm,
    SetLoginForm,
    SetupForm,
)
from .models import Like, Post, PostComment, PostImage, Profile, Status

log = logging.getLogger(__name__)

SESSION_EMAIL = "lenta_login_email"
SESSION_NEXT = "lenta_login_next"
SESSION_EMAIL_SHOWN = "lenta_login_email_shown"  # на странице кода: адрес целиком или замаскированный
SESSION_CODE_LOGIN_AT = "lenta_code_login_at"  # вход по коду: 15 минут можно сменить пароль без старого
SESSION_ADD_EMAIL = "lenta_add_email"  # адрес, который участник подтверждает кодом в кабинете
FRESH_CODE_LOGIN = 15 * 60
BLOGS_PER_PAGE = 24
TABS = ("posts", "comments", "replies", "rating", "profile")


# --- Помощники -------------------------------------------------------------------

def profile_of(user) -> Profile | None:
    if not user.is_authenticated:
        return None
    return Profile.objects.filter(user=user).first()


def needs_setup(user) -> bool:
    """Участнику ленты без профиля — на «как вас подписывать». Специалисту раздела «Эксперты» лента не нужна."""
    from experts.models import Expert

    return profile_of(user) is None and not Expert.objects.filter(user=user).exists()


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
        "email_ready": email_ready(),
    })


@require_POST
def post_create(request):
    if response := need_profile(request):
        return response
    profile = profile_of(request.user)
    form = PostForm(request.POST, request.FILES)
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
        PostImage.objects.bulk_create([PostImage(post=post, order=n, data=data)
                                       for n, data in enumerate(form.image_bytes)])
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
        "author__lenta_profile", "region").prefetch_related(feed_mod.images_prefetch())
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
        if kind == "post":
            moderation.drop_images(target)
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
        if not needs_setup(request.user):
            return redirect("experts:cabinet")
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
        context.update(access_context(request, profile))
    return render(request, "lenta/cabinet.html", context)


def need_current_password(request) -> bool:
    """Старый пароль спрашиваем, если он есть и участник не входил только что по коду из письма."""
    fresh = request.session.get(SESSION_CODE_LOGIN_AT, 0) > timezone.now().timestamp() - FRESH_CODE_LOGIN
    return request.user.has_usable_password() and not fresh


def access_context(request, profile, login_form=None, email_form=None, code_form=None) -> dict:
    user = request.user
    pending = request.session.get(SESSION_ADD_EMAIL)
    return {
        "login_form": login_form or SetLoginForm(user=user, need_current=need_current_password(request),
                                                  initial={"login": profile.login or ""}),
        "email_form": email_form or EmailAddForm(),
        "code_form": code_form or (CodeForm() if pending else None),
        "pending_email": pending,
        "email_login": user.username.startswith(accounts.READER_PREFIX),
        "email_ready": email_ready(),
    }


def _cabinet_profile(request, profile, **forms):
    context = {"profile": profile, "tab": "profile", "unread": unread_replies(request.user, profile),
               "form": ProfileForm(instance=profile)}
    context.update(access_context(request, profile, **forms))
    return render(request, "lenta/cabinet.html", context)


@require_POST
def cabinet_login(request):
    """Кабинет: задать или сменить логин и пароль."""
    if not request.user.is_authenticated:
        return redirect("lenta:login")
    profile = profile_of(request.user)
    if profile is None or profile.is_bot or request.user.is_staff:
        raise Http404
    form = SetLoginForm(request.POST, user=request.user, need_current=need_current_password(request))
    if not form.is_valid():
        return _cabinet_profile(request, profile, login_form=form)
    user = request.user
    try:
        with transaction.atomic():
            profile.login = form.cleaned_data["login"]
            profile.save(update_fields=["login"])
            user.set_password(form.cleaned_data["password1"])
            user.save(update_fields=["password"])
    except IntegrityError:
        form.add_error("login", _("Этот логин занят. Выберите другой."))
        return _cabinet_profile(request, profile, login_form=form)
    update_session_auth_hash(request, user)  # остаёмся в системе на этом устройстве
    request.session.pop(SESSION_CODE_LOGIN_AT, None)
    messages.success(request, _("Сохранено: теперь можно входить по логину %(login)s и паролю.")
                     % {"login": profile.login})
    return redirect(reverse("lenta:cabinet-tab", args=["profile"]) + "#vhod")


@require_POST
def cabinet_email(request):
    """Кабинет: привязать e-mail для восстановления пароля — шлём код на новый адрес."""
    if not request.user.is_authenticated:
        return redirect("lenta:login")
    profile = profile_of(request.user)
    if profile is None or request.user.username.startswith(accounts.READER_PREFIX):
        raise Http404
    form = EmailAddForm(request.POST)
    if form.is_valid():
        email = accounts.normalize(form.cleaned_data["email"])
        User = get_user_model()
        taken = User.objects.filter(username=f"{accounts.READER_PREFIX}{email}").exists() or \
            User.objects.filter(email__iexact=email).exclude(pk=request.user.pk).exists()
        if taken:
            form.add_error("email", _("Этот e-mail уже привязан к другой учётной записи. Войдите по коду "
                                      "на этот адрес, чтобы пользоваться той учётной записью."))
        elif not email_ready():
            form.add_error(None, _("Отправка писем пока не работает. Попробуйте позже."))
        elif accounts.too_many_codes(email, request):
            form.add_error(None, _("Слишком много запросов кода. Попробуйте через 15 минут."))
        else:
            try:
                accounts.send_code(email, request, where=_("в ленту и блоги TutFlorida"))
            except Exception:  # noqa: BLE001
                log.exception("Код входа не отправлен")
                form.add_error(None, _("Не получилось отправить письмо. Попробуйте позже."))
            else:
                request.session[SESSION_ADD_EMAIL] = email
                messages.success(request, _("Код отправлен на %(email)s.") % {"email": email})
                return redirect(reverse("lenta:cabinet-tab", args=["profile"]) + "#email")
    return _cabinet_profile(request, profile, email_form=form)


@require_POST
def cabinet_email_code(request):
    if not request.user.is_authenticated:
        return redirect("lenta:login")
    profile = profile_of(request.user)
    email = request.session.get(SESSION_ADD_EMAIL)
    if profile is None or not email:
        return redirect("lenta:cabinet-tab", tab="profile")
    form = CodeForm(request.POST)
    if form.is_valid() and accounts.check_code(email, form.cleaned_data["code"]):
        User = get_user_model()
        if User.objects.filter(email__iexact=email).exclude(pk=request.user.pk).exists():
            form.add_error("code", _("Этот e-mail уже привязан к другой учётной записи."))
        else:
            request.user.email = email
            request.user.save(update_fields=["email"])
            request.session.pop(SESSION_ADD_EMAIL, None)
            messages.success(request, _("E-mail подтверждён: на него придёт код, если забудете пароль."))
            return redirect(reverse("lenta:cabinet-tab", args=["profile"]) + "#email")
    elif form.is_valid():
        form.add_error("code", _("Код неверный или устарел. Запросите новый."))
    return _cabinet_profile(request, profile, code_form=form)


# --- Вход ------------------------------------------------------------------------

@never_cache
def login_start(request):
    """Вход: по логину и паролю или по коду на e-mail (если почта настроена)."""
    nxt = safe_next(request, reverse("lenta:feed"))
    if request.user.is_authenticated:
        return redirect(nxt)
    mail_ok = email_ready()
    method = (request.POST.get("method") or ("email" if "email" in request.POST else "password")) \
        if request.method == "POST" else ""
    pw_form = PasswordLoginForm(request.POST if method == "password" else None, prefix="pw")
    form = LoginForm(request.POST if method == "email" else None)
    if method == "password" and pw_form.is_valid():
        login_value = pw_form.cleaned_data["login"]
        if auth.locked(login_value, request):
            pw_form.add_error(None, _("Слишком много неудачных попыток. Попробуйте через 15 минут "
                                      "или войдите по коду на e-mail."))
        else:
            user = auth.check(login_value, pw_form.cleaned_data["password"])
            if user is None:
                auth.failed(login_value, request)
                pw_form.add_error(None, _("Неверный логин или пароль."))
            else:
                auth.forget_fails(login_value)
                login(request, user, backend="django.contrib.auth.backends.ModelBackend")
                if needs_setup(user):
                    return redirect(f"{reverse('lenta:setup')}?next={nxt}")
                return redirect(nxt)
    elif method == "email" and not mail_ok:
        form.add_error(None, _("Вход по коду пока не работает. Войдите по логину и паролю."))
    elif method == "email" and form.is_valid():
        email = accounts.normalize(form.cleaned_data["email"])
        request.session[SESSION_NEXT] = nxt
        request.session[SESSION_EMAIL_SHOWN] = email
        if honeypot.tripped(form):  # ловушка для ботов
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
                log.exception("Код входа не отправлен")
                form.add_error(None, _("Не получилось отправить письмо. Попробуйте позже."))
            else:
                request.session[SESSION_EMAIL] = email
                return redirect("lenta:login-code")
    return render(request, "lenta/login.html", {"form": form, "pw_form": pw_form, "next": nxt,
                                                "email_ready": mail_ok, "method": method or "password"})


@never_cache
def register(request):
    """Регистрация по логину и паролю: сразу с именем, без письма."""
    nxt = safe_next(request, reverse("lenta:feed"))
    if request.user.is_authenticated:
        return redirect(nxt)
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if honeypot.tripped(form):  # ловушка для ботов: делаем вид, что всё прошло
            return redirect("lenta:feed")
        if not auth.signups_left(request):
            form.add_error(None, _("С этого адреса сегодня уже регистрировались несколько раз. Попробуйте завтра."))
        else:
            login_value = form.cleaned_data["login"]
            try:
                with transaction.atomic():
                    user = get_user_model().objects.create_user(f"{auth.LOGIN_PREFIX}{login_value}"[:150])
                    user.set_password(form.cleaned_data["password1"])
                    user.save()
                    profile = form.save(commit=False)
                    profile.user, profile.login, profile.ip_hash = user, login_value, ip_hash(request)
                    profile.save()
            except IntegrityError:
                form.add_error("login", _("Этот логин занят. Выберите другой."))
            else:
                auth.signed_up(request)
                login(request, user, backend="django.contrib.auth.backends.ModelBackend")
                messages.success(request, _("Добро пожаловать в ленту, %(name)s! Чтобы не потерять доступ, "
                                            "добавьте e-mail в кабинете.") % {"name": profile.name})
                return redirect(nxt)
    return render(request, "lenta/register.html", {"form": form, "next": nxt})


@never_cache
def recover(request):
    """Забыли пароль: код на привязанный e-mail → вход → новый пароль в кабинете."""
    if request.user.is_authenticated:
        return redirect("lenta:cabinet-tab", tab="profile")
    mail_ok = email_ready()
    form = RecoverForm(request.POST or None)
    if request.method == "POST" and form.is_valid() and mail_ok:
        value = form.cleaned_data["login"].strip()
        request.session[SESSION_NEXT] = reverse("lenta:cabinet-tab", args=["profile"]) + "#vhod"
        if "@" in value:
            email = accounts.normalize(value)
            profile = Profile.objects.filter(user__email__iexact=email, login__isnull=False).first()
        else:
            profile = Profile.objects.filter(login=auth.normalize(value)).select_related("user").first()
            email = accounts.normalize(profile.user.email) if profile and profile.user.email else ""
        request.session[SESSION_EMAIL_SHOWN] = auth.mask_email(email) if email else _("ваш e-mail")
        bad = (honeypot.tripped(form) or profile is None or not email or profile.is_bot
               or accounts.is_staff_email(email))
        if bad:
            # Отвечаем как всем: по ответу нельзя узнать, есть ли такой логин и привязан ли e-mail.
            request.session[SESSION_EMAIL] = "-"
            return redirect("lenta:login-code")
        if accounts.too_many_codes(email, request):
            form.add_error(None, _("Слишком много запросов кода. Попробуйте через 15 минут."))
        else:
            try:
                accounts.send_code(email, request, where=_("в ленту и блоги TutFlorida"))
            except Exception:  # noqa: BLE001
                log.exception("Код входа не отправлен")
                form.add_error(None, _("Не получилось отправить письмо. Попробуйте позже."))
            else:
                request.session[SESSION_EMAIL] = email
                return redirect("lenta:login-code")
    return render(request, "lenta/recover.html", {"form": form, "email_ready": mail_ok})


@never_cache
def login_code(request):
    email = request.session.get(SESSION_EMAIL)
    if not email:
        return redirect("lenta:login")
    form = CodeForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if email != "-" and accounts.check_code(email, form.cleaned_data["code"]):
            user = accounts.user_for(email)
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            nxt = request.session.pop(SESSION_NEXT, None) or reverse("lenta:feed")
            request.session.pop(SESSION_EMAIL, None)
            request.session.pop(SESSION_EMAIL_SHOWN, None)
            request.session[SESSION_CODE_LOGIN_AT] = timezone.now().timestamp()
            if needs_setup(user):
                return redirect(f"{reverse('lenta:setup')}?next={nxt}")
            return redirect(nxt)
        form.add_error("code", _("Код неверный или устарел. Запросите новый."))
    return render(request, "lenta/code.html", {"form": form, "email": request.session.get(SESSION_EMAIL_SHOWN, email)})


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
    nxt = safe_next(request, reverse("lenta:feed"))
    logout(request)
    return redirect(nxt)

