from django.conf import settings
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import cache_page, never_cache

from .models import Author, Page


def page(request, slug):
    if slug == "about":  # одна страница — один адрес
        return redirect("core-about", permanent=True)
    obj = get_object_or_404(Page, slug=slug)
    return render(request, "core/page.html", {"page": obj})


def about(request):
    return render(request, "core/about.html", {
        "page": Page.objects.filter(slug="about").first(),
        "authors": Author.objects.filter(is_active=True),
    })


def author(request, slug):
    obj = get_object_or_404(Author, slug=slug)
    if not obj.is_active and not request.user.is_staff:
        raise Http404
    from news.models import Article

    articles = list(Article.objects.published().filter(author=obj).order_by("-published_at")[:10])
    return render(request, "core/author.html", {"author": obj, "is_preview": not obj.is_active,
                                                "articles": articles,
                                                # ни рассказа о себе, ни материалов — на странице одно имя: noindex
                                                "is_thin": not obj.bio and not articles})


def dmca(request):
    return render(request, "core/dmca.html")


def corrections(request):
    return render(request, "core/corrections.html")


def healthz(request):
    """Проверка здоровья для Render: отвечает на любом хосте, без редиректа."""
    return HttpResponse("ok", content_type="text/plain")


def crawl_traps() -> list[str]:
    """Адреса, которых у сайта бесконечно много, а страница за ними одна: закрыты в robots.txt.

    Это не содержание (оно всё открыто), а формы. Ссылка «Войти» на каждой странице своя — с ?next=<адрес
    страницы>, то есть адресов входа столько же, сколько страниц на сайте; у каждой карточки своя форма
    «Обновить данные» и «Сообщить об ошибке». Все они и так noindex, но поисковик тратит на них обход,
    которого у молодого сайта мало. Сюда же — адреса, которые принимают только POST (отправка комментария
    и жалобы, «показать контакты» объявления): краулер берёт их из action формы и получает 405.
    Пути берём из urls.py на каждом языке — переименуют адрес, правило не отстанет.
    """
    from django.urls import reverse
    from django.utils import translation

    paths = ["/cdn-cgi/"]  # служебные адреса Cloudflare: защита e-mail подставляет ссылки /cdn-cgi/l/email-protection
    for code, _name in settings.LANGUAGES:
        with translation.override(code):
            paths += [reverse("lenta:login"), reverse("lenta:register"), reverse("lenta:cabinet")]
            paths.append(reverse("directory:index") + "*/update/")
            # /comments/article/<id>/, /comments/listing/<id>/, /comments/report/<id>/ — в разделе только POST
            paths.append(reverse("comments:report", args=[0]).split("report/")[0])
            paths.append(reverse("classifieds:index") + "*/contacts/")
    paths.append("/*/oshibka/")  # «сообщить об ошибке»: рестораны, музыка, кино, кружки — на обоих языках
    return list(dict.fromkeys(paths))


def robots_txt(request):
    lines = [
        "User-agent: *",
        "Disallow: /admin/",
        "Disallow: /api/",
        *(f"Disallow: {path}" for path in crawl_traps()),
        "",
        f"Sitemap: {settings.SITE_URL}/sitemap.xml",
        f"Sitemap: {settings.SITE_URL}/news-sitemap.xml",
    ]
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain; charset=utf-8")


def favicon(request):
    """/favicon.ico: браузеры, мессенджеры и боты запрашивают его по привычке, что бы ни стояло в <link rel="icon">.
    Без него каждый такой запрос — 404 и целая страница ошибки в ответ."""
    from django.contrib.staticfiles import finders

    path = finders.find("img/favicon.ico")
    if not path:
        raise Http404
    with open(path, "rb") as f:
        response = HttpResponse(f.read(), content_type="image/x-icon")
    response["Cache-Control"] = "public, max-age=86400"
    return response


@cache_page(3600)
def llms_txt(request):
    """Путеводитель для ИИ-помощников (llmstxt.org): только открытые для поиска разделы, см. core/llms.py."""
    from .llms import build

    return HttpResponse(build(), content_type="text/plain; charset=utf-8")


def mcp_registry_auth(request):
    """Подтверждение домена для официального реестра MCP (mcp-publisher login http): строка из окружения."""
    if not settings.MCP_REGISTRY_AUTH:
        raise Http404
    return HttpResponse(settings.MCP_REGISTRY_AUTH + "\n", content_type="text/plain; charset=utf-8")


def search(request):
    """Поиск по сайту. Страница результатов закрыта noindex (бесконечные вариации запросов)."""
    from . import search as site_search
    from .i18n import current_language

    query = request.GET.get("q", "")
    found = site_search.search(query, current_language())
    return render(request, "core/search.html", {"found": found, "query": found.query})


@never_cache
def csrf_failure(request, reason=""):
    """Форма открыта до входа на сайт (вход меняет защитный код) или cookie выключены: просим открыть заново."""
    back = request.META.get("HTTP_REFERER", "")
    if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()},
                                           require_https=request.is_secure()):
        back = "/"
    return render(request, "403_csrf.html", {"back": back}, status=403)
