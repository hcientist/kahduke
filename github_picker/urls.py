from django.urls import path

from . import views

app_name = "github_picker"

urlpatterns = [
    path("repos/", views.repos, name="repos"),
    path("branches/", views.branches, name="branches"),
    path("tree/", views.tree, name="tree"),
]
