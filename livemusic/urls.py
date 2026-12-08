from django.urls import path

from . import views

app_name = "livemusic"

# Пока одна страница со списком. Страницы городов (/zhivaya-muzyka/<город>/) и заведений
# (/zhivaya-muzyka/mesto/<slug>/) появятся, когда наберутся данные: адреса dobavit, mesto и жанры
# зарезервированы (models.RESERVED_SLUGS), город с таким адресом создать нельзя.
urlpatterns = [
    path("", views.venue_list, name="list"),
    path("dobavit/", views.submit, name="submit"),
    path("dobavit/spasibo/", views.submit_done, name="submit-done"),
    path("mesto/<slug:slug>/oshibka/", views.report, name="report"),
]
