"""Included by allauth under accounts/ (it imports every provider's urls)."""

from django.urls import path

from . import views

urlpatterns = [
    path("solid/login/", views.login, name="solid_login"),
    path("solid/login/callback/", views.callback, name="solid_callback"),
    path("solid/client-id.jsonld", views.client_id_document, name="solid_client_id"),
]
