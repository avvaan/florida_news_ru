from django.urls import path

from . import views

app_name = "newsletter"

urlpatterns = [
    path("", views.subscribe, name="subscribe"),
    path("sent/", views.sent, name="sent"),
    path("confirm/<uuid:token>/", views.confirm, name="confirm"),
    path("manage/<uuid:token>/", views.manage, name="manage"),
    path("unsubscribe/<uuid:token>/", views.unsubscribe, name="unsubscribe"),
    path("webhook/resend/", views.resend_webhook, name="resend-webhook"),
    path("preview/", views.preview, name="preview"),
]
