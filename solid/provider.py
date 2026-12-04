"""Solid as an allauth provider, so a WebID is a social account like a
GitHub or Google login. The OAuth dance itself is in solid.views, because
Solid-OIDC's issuer is whatever the user's WebID names, and its tokens are
DPoP-bound; allauth's OAuth2 machinery assumes neither."""

from urllib.parse import urlencode, urlsplit

from allauth.socialaccount.providers.base import Provider, ProviderAccount
from django.urls import reverse


class SolidAccount(ProviderAccount):
    def to_str(self):
        return self.account.extra_data.get("name") or self.account.uid


class SolidProvider(Provider):
    id = "solid"
    name = "Solid"
    account_class = SolidAccount

    def get_login_url(self, request, **kwargs):
        params = {k: v for k, v in kwargs.items() if k in ("process", "next") and v}
        url = reverse("solid_login")
        return f"{url}?{urlencode(params)}" if params else url

    def extract_uid(self, data):
        return data["webid"]

    def extract_extra_data(self, data):
        return {
            "webid": data["webid"],
            "name": data.get("name", ""),
            "issuer": data["issuer"],
        }

    def extract_common_fields(self, data):
        # https://pod.example/ada/profile/card#me -> "ada"
        path = [p for p in urlsplit(data["webid"]).path.split("/") if p]
        username = (
            path[0]
            if path and path[0] != "profile"
            else urlsplit(data["webid"]).hostname
        )
        return {
            "email": None,
            "username": (username or "")[:30] or None,
            "display_name": (data.get("name") or "")[:60],
        }

    def extract_email_addresses(self, data):
        return []


provider_classes = [SolidProvider]
