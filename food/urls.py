from django.urls import path

from . import views

app_name = "food"

# Пока одна страница со списком; страницы городов и ресторанов (mesto/<slug>/) — позже, когда наберутся данные.
urlpatterns = [
    path("", views.restaurant_list, name="list"),
    path("dobavit/", views.submit, name="submit"),
    path("dobavit/spasibo/", views.submit_done, name="submit-done"),
    path("mesto/<slug:slug>/oshibka/", views.report, name="report"),
]
