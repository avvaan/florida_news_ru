from django.urls import path

from . import views

app_name = "newsletter"

urlpatterns = [
    path("", views.subscribe, name="subscribe"),
    path("klyuch/", views.form_key, name="key"),
    path("podtverdit/<uuid:token>/", views.confirm, name="confirm"),
    path("otpisatsya/<uuid:token>/", views.unsubscribe, name="unsubscribe"),
]
