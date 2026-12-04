from django.urls import path

from . import pod_views as views

app_name = "pod"

urlpatterns = [
    path("", views.home, name="home"),
    path("import/", views.import_file, name="import"),
    path("push-new/", views.push_new, name="push_new"),
    path("disconnect/", views.disconnect, name="disconnect"),
    path("linked/<int:pk>/pull/", views.pull, name="pull"),
    path("linked/<int:pk>/push/", views.push, name="push"),
    path("linked/<int:pk>/unlink/", views.unlink, name="unlink"),
]
