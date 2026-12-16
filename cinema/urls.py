from django.urls import path

from . import views

app_name = "cinema"

# Одна страница со списком фильмов и кинотеатров (как «Живая музыка»). Адреса dobavit, kinoteatr и film
# зарезервированы под будущие страницы (models.RESERVED_SLUGS).
urlpatterns = [
    path("", views.film_list, name="list"),
    path("dobavit/", views.submit, name="submit"),
    path("dobavit/spasibo/", views.submit_done, name="submit-done"),
    path("film/<slug:slug>/oshibka/", views.report_film, name="report-film"),
    path("kinoteatr/<slug:slug>/oshibka/", views.report_cinema, name="report-cinema"),
]
