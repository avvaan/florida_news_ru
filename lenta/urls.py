from django.urls import path

from . import views

app_name = "lenta"

urlpatterns = [
    path("lenta/", views.feed, name="feed"),
    path("lenta/novyj-post/", views.post_create, name="post-create"),
    path("lenta/post/<int:pk>/", views.post_detail, name="post"),
    path("lenta/post/<int:pk>/kommentarij/", views.comment_create, name="comment-create"),
    path("lenta/like/<str:kind>/<int:pk>/", views.like, name="like"),
    path("lenta/zhaloba/<str:kind>/<int:pk>/", views.report, name="report"),
    path("lenta/udalit/<str:kind>/<int:pk>/", views.delete, name="delete"),
    path("lenta/vhod/", views.login_start, name="login"),
    path("lenta/vhod/kod/", views.login_code, name="login-code"),
    path("lenta/vhod/profil/", views.setup, name="setup"),
    path("lenta/registraciya/", views.register, name="register"),
    path("lenta/vhod/zabyl-parol/", views.recover, name="recover"),
    path("lenta/vyhod/", views.logout_view, name="logout"),
    path("kabinet/", views.cabinet, name="cabinet"),
    path("kabinet/vhod/parol/", views.cabinet_login, name="cabinet-login"),
    path("kabinet/vhod/email/", views.cabinet_email, name="cabinet-email"),
    path("kabinet/vhod/email/kod/", views.cabinet_email_code, name="cabinet-email-code"),
    path("kabinet/<slug:tab>/", views.cabinet, name="cabinet-tab"),
    path("blogi/", views.blogs, name="blogs"),
    path("blogi/<slug:slug>/", views.blog, name="blog"),
]
