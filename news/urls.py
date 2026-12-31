from django.urls import path
from django.views.decorators.cache import cache_page

from . import feeds, views

app_name = "news"

urlpatterns = [
    path("", views.front, name="home"),
    path("news/", views.archive, name="archive"),
    path("news/<slug:slug>/", views.article_view, name="article"),
    path("region/", views.to_home),
    path("region/<slug:slug>/", views.region_view, name="region"),
    path("topic/", views.to_home),
    path("topic/<slug:slug>/", views.topic_view, name="topic"),
    path("business/", views.business_view, name="business"),
    path("business/<slug:kind>/", views.business_view, name="business-kind"),
    path("tag/", views.to_home),
    path("tag/<slug:slug>/", views.tag_view, name="tag"),
    # Ленты кэшируются на 15 минут: их опрашивают читалки и агрегаторы, а заметки выходят дважды в день.
    path("rss/", cache_page(900)(feeds.LatestFeed()), name="rss"),
    path("rss/region/<slug:slug>/", cache_page(900)(feeds.RegionFeed()), name="rss-region"),
    path("rss/topic/<slug:slug>/", cache_page(900)(feeds.TopicFeed()), name="rss-topic"),
]
