from django.urls import path

from . import views

app_name = "drive"

urlpatterns = [
    path("", views.home, name="home"),
    path("connect/", views.connect, name="connect"),
    path("callback/", views.callback, name="callback"),
    path("picker-token/", views.picker_token, name="picker_token"),
    path("import/", views.import_files, name="import"),
    path("push-new/", views.push_new, name="push_new"),
    path("disconnect/", views.disconnect, name="disconnect"),
    path("linked/<int:pk>/pull/", views.pull, name="pull"),
    path("linked/<int:pk>/push/", views.push, name="push"),
    path("linked/<int:pk>/unlink/", views.unlink, name="unlink"),
]
