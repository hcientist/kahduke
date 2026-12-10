from django.urls import path

from . import views

app_name = "kwizlets"

urlpatterns = [
    path("", views.index, name="index"),
    path("new/", views.edit, name="create"),
    path("edit/<str:token>/", views.edit_by_token, name="edit_by_token"),
    path("<int:pk>/", views.detail, name="detail"),
    path("<int:pk>/edit/", views.edit, name="edit"),
    path("<int:pk>/markdown/", views.export_markdown, name="export"),
    path("<int:pk>/copy/", views.copy, name="copy"),
    path("<int:pk>/kwiz/", views.to_kwiz, name="to_kwiz"),
    path("<int:pk>/delete/", views.delete, name="delete"),
    path("<int:pk>/<slug:mode>/", views.study, name="study"),
]
