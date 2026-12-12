from django.urls import path

from . import views

app_name = "outreach"

urlpatterns = [
    path("<uuid:token>/", views.unsubscribe, name="unsubscribe"),
]
