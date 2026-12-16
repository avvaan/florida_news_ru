from django.urls import path

from . import cabinet, signup, views

app_name = "experts"

urlpatterns = [
    path("kabinet/ekspert/", cabinet.questions, name="cabinet"),
    path("kabinet/ekspert/vopros/<int:pk>/", cabinet.question, name="cabinet-question"),
    path("kabinet/ekspert/vopros/<int:pk>/ne-moya-tema/", cabinet.decline, name="cabinet-decline"),
    path("kabinet/ekspert/stati/", cabinet.articles, name="cabinet-articles"),
    path("kabinet/ekspert/stati/novaya/", cabinet.article, name="cabinet-article-new"),
    path("kabinet/ekspert/stati/<int:pk>/", cabinet.article, name="cabinet-article"),
    path("kabinet/ekspert/stati/<int:pk>/udalit/", cabinet.article_delete, name="cabinet-article-delete"),
    path("kabinet/ekspert/profil/", cabinet.profile, name="cabinet-profile"),
    path("kabinet/ekspert/statistika/", cabinet.stats, name="cabinet-stats"),

    path("eksperty/", views.index, name="index"),
    path("eksperty/tema/<slug:slug>/", views.topic, name="topic"),
    path("eksperty/voprosy/", views.questions, name="questions"),
    path("eksperty/voprosy/<int:pk>-<slug:slug>/", views.question, name="question"),
    path("eksperty/zadat-vopros/", views.ask, name="ask"),
    path("eksperty/zadat-vopros/kod/", views.ask_code, name="ask-code"),
    path("eksperty/vopros/<uuid:token>/", views.status, name="status"),
    path("eksperty/priglashenie/<str:token>/", views.invite, name="invite"),
    path("eksperty/registratsiya/<str:token>/", signup.start, name="signup"),
    path("eksperty/registratsiya/<str:token>/kod/", signup.confirm, name="signup-code"),
    path("eksperty/klik/", views.click, name="click"),
    path("eksperty/<slug:slug>/", views.expert, name="expert"),
    path("eksperty/<slug:slug>/stati/<int:pk>-<slug:item_slug>/", views.article, name="article"),
]
