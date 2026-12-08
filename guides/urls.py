from django.urls import path

from . import views

app_name = "guides"

urlpatterns = [
    path("", views.guide_list, name="list"),
    path("kalkulyator-vizita-k-vrachu/", views.visit_cost, name="visit-cost"),
    path("<slug:slug>/", views.guide_detail, name="detail"),
]
