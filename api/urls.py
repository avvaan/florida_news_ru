from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework.routers import DefaultRouter

from cinema import api as cinema_api
from immigration import api as immigration_api
from food import api as food_api
from lenta import api as lenta_api
from livemusic import api as livemusic_api

from . import content_views as cv
from . import views

router = DefaultRouter()
router.register("articles", views.ArticleViewSet, basename="article")
router.register("sources", views.SourceViewSet)
router.register("alerts", views.WeatherAlertViewSet)
router.register("ads", views.AdBannerViewSet)
router.register("pages", views.PageViewSet)
router.register("regions", views.RegionViewSet)
router.register("topics", views.TopicViewSet)
router.register("pipeline", views.PipelineViewSet)
router.register("media", cv.MediaViewSet, basename="media")
router.register("events", cv.EventViewSet, basename="event")
router.register("directory/categories", cv.DirectoryCategoryViewSet, basename="directory-category")
router.register("directory/listings", cv.ListingViewSet, basename="listing")
router.register("directory/submissions", cv.SubmissionViewSet, basename="submission")
router.register("guides", cv.GuideViewSet, basename="guide")
router.register("classifieds/categories", cv.AdCategoryViewSet, basename="ad-category")
router.register("classifieds/ads", cv.AdViewSet, basename="classified")
router.register("comments", cv.CommentViewSet, basename="comment")
router.register("tags", cv.TagViewSet, basename="tag")
router.register("authors", cv.AuthorViewSet, basename="author")
router.register("signal-sources", cv.SignalSourceViewSet, basename="signal-source")
router.register("hints", cv.HintViewSet, basename="hint")
router.register("livemusic/venues", livemusic_api.VenueViewSet, basename="venue")
router.register("food/restaurants", food_api.RestaurantViewSet, basename="restaurant")
router.register("cinema/films", cinema_api.FilmViewSet, basename="film")
router.register("cinema/cinemas", cinema_api.CinemaViewSet, basename="cinema")
router.register("cinema/showings", cinema_api.ShowingViewSet, basename="showing")
router.register("lenta/queue", lenta_api.QueuedPostViewSet, basename="lenta-queue")

urlpatterns = [
    path("v1/settings/", views.SettingsView.as_view(), name="api-settings"),
    path("v1/stats/", views.StatsView.as_view(), name="api-stats"),
    path("v1/traffic/", views.TrafficView.as_view(), name="api-traffic"),
    path("v1/covers/", views.CoversView.as_view(), name="api-covers"),
    path("v1/immigration/update/", immigration_api.UpdateView.as_view(), name="api-immigration-update"),
    path("v1/immigration/sources/", immigration_api.SourcesView.as_view(), name="api-immigration-sources"),
    path("v1/cinema/collect/", cinema_api.CollectView.as_view(), name="api-cinema-collect"),
    path("v1/", include(router.urls)),
    path("schema/", SpectacularAPIView.as_view(), name="api-schema"),
    path("docs/", SpectacularSwaggerView.as_view(url_name="api-schema"), name="api-docs"),
]
