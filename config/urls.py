from django.conf import settings
from django.conf.urls.i18n import i18n_patterns
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.sitemaps.views import sitemap
from django.shortcuts import render
from django.urls import include, path, re_path
from django.views.static import serve
from django.views.decorators.cache import cache_page

from agents import views as agent_views
from core import views as core_views
from news import views as news_views
from news.sitemaps import SITEMAPS, google_news_entries
from stats import views as stats_views


def news_sitemap(request):
    return render(
        request, "news/news_sitemap.xml", {"entries": google_news_entries()},
        content_type="application/xml; charset=utf-8",
    )


urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("api.urls")),
    path("sitemap.xml", cache_page(600)(sitemap), {"sitemaps": SITEMAPS},
         name="django.contrib.sitemaps.views.sitemap"),
    path("news-sitemap.xml", cache_page(300)(news_sitemap), name="news_sitemap"),
    path("robots.txt", core_views.robots_txt),
    path("favicon.ico", core_views.favicon),
    path("llms.txt", core_views.llms_txt, name="llms-txt"),
    # Публичный MCP-сервер для ИИ-агентов (agents/mcp.py) — вне /api/, без общего кода с закрытым Agent API.
    path("mcp", agent_views.mcp_endpoint, name="mcp"),
    path("mcp/", agent_views.mcp_endpoint),
    path(".well-known/mcp-registry-auth", core_views.mcp_registry_auth),
    # Вопрос обычным языком (по образцу NLWeb): ответ только по материалам сайта, со сносками (agents/ask.py).
    path("ask", agent_views.ask_endpoint, name="ask"),
    path("ask/", agent_views.ask_endpoint),
    path("healthz", core_views.healthz),
    path("stats/hit/", stats_views.hit, name="stats-hit"),
]

# Страницы для читателей: по-русски без префикса, по-украински — под /uk/.
urlpatterns += i18n_patterns(
    path("p/<slug:slug>/", core_views.page, name="core-page"),
    path("about/", core_views.about, name="core-about"),
    path("author/", news_views.to_home),  # списка авторов нет (он на «О проекте»): 301 на главную
    path("author/<slug:slug>/", core_views.author, name="core-author"),
    path("guides/", include("guides.urls")),
    path("chto-posetit/", include("places.urls")),
    path("links/", include("directory.urls")),
    path("afisha/", include("events.urls")),
    path("obyavleniya/", include("classifieds.urls")),
    path("comments/", include("comments.urls")),
    path("otpiska/", include("outreach.urls")),
    path("rassylka/", include("newsletter.urls")),
    path("dmca/", core_views.dmca, name="core-dmca"),
    path("corrections/", core_views.corrections, name="core-corrections"),
    path("poisk/", core_views.search, name="core-search"),
    path("deti/", include("kids.urls")),
    path("zhivaya-muzyka/", include("livemusic.urls")),
    path("gde-poest/", include("food.urls")),
    path("chto-posmotret/", include("cinema.urls")),
    path("immigration/", include("immigration.urls")),
    path("", include("experts.urls")),  # раньше ленты: /kabinet/ekspert/ иначе поймает /kabinet/<tab>/
    path("", include("lenta.urls")),
    path("", include("hubs.urls")),
    path("", include("news.urls")),
    prefix_default_language=False,
)

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
elif settings.SERVE_MEDIA:
    # Картинки рекламы на небольшом сайте без CDN: Django отдаёт их сам.
    urlpatterns += [re_path(r"^media/(?P<path>.*)$", serve, {"document_root": settings.MEDIA_ROOT})]
