import secrets
from urllib.parse import urljoin

from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.helpers import complete_social_login
from django import forms
from django.conf import settings
from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from . import oidc
from .crypto import seal

FLOW = "solid_flow"
PENDING = "solid_pending"


class SolidLoginForm(forms.Form):
    provider = forms.CharField(
        label="Your pod provider or WebID",
        max_length=500,
        help_text="For example pod.mhciael.com, or https://pod.mhciael.com/you/profile/card#me",
    )


def _callback_uri(request):
    return request.build_absolute_uri(reverse("solid_callback"))


def _client_id_document_url(request):
    return request.build_absolute_uri(reverse("solid_client_id"))


def _use_client_id_document(request):
    """Identity providers fetch the Client ID Document, so it must be on a
    public https URL. Elsewhere (a dev server), register dynamically."""
    mode = settings.SOLID["CLIENT_REGISTRATION"]
    if mode in ("document", "dynamic"):
        return mode == "document"
    return request.is_secure()


def client_id_document(request):
    """https://solidproject.org/TR/oidc#clientids-document"""
    me = _client_id_document_url(request)
    return JsonResponse(
        {
            "@context": ["https://www.w3.org/ns/solid/oidc-context.jsonld"],
            "client_id": me,
            "client_name": "KahDuke",
            "client_uri": request.build_absolute_uri("/"),
            "logo_uri": request.build_absolute_uri(
                f"{settings.STATIC_URL}img/favicon.svg"
            ),
            "redirect_uris": [_callback_uri(request)],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "scope": oidc.SCOPE,
            "token_endpoint_auth_method": "none",
            "default_max_age": 3600,
            "require_auth_time": True,
        },
        content_type="application/ld+json",
    )


def login(request):
    """Ask which pod provider to sign in with, then send the user there."""
    initial = {"provider": settings.SOLID["DEFAULT_PROVIDER"]}
    form = SolidLoginForm(request.POST or None, initial=initial)
    process = request.POST.get("process") or request.GET.get("process", "login")
    next_url = request.POST.get("next") or request.GET.get("next", "")
    if request.method == "POST" and form.is_valid():
        try:
            issuer = oidc.find_issuer(form.cleaned_data["provider"])
            config = oidc.discover(issuer)
            if _use_client_id_document(request):
                client_id, client_secret = _client_id_document_url(request), ""
            else:
                client_id, client_secret = oidc.register(config, _callback_uri(request))
        except oidc.SolidError as e:
            form.add_error("provider", str(e))
        else:
            url, flow = oidc.start(config, client_id, _callback_uri(request))
            if not url_has_allowed_host_and_scheme(
                next_url, allowed_hosts={request.get_host()}
            ):
                next_url = ""
            request.session[FLOW] = flow | {
                "issuer": config["issuer"],
                "client_id": client_id,
                "client_secret": seal(client_secret),
                "key": seal(oidc.new_key()),
                "process": "connect" if process == "connect" else "login",
                "next": next_url,
            }
            return redirect(url)
    return render(
        request,
        "solid/login.html",
        {"form": form, "process": process, "next": next_url},
    )


def callback(request):
    from .crypto import unseal

    flow = request.session.pop(FLOW, None)
    state = request.GET.get("state", "")
    if request.GET.get("error"):
        messages.warning(request, "Signing in with Solid was cancelled.")
        return redirect("account_login")
    if not flow or not secrets.compare_digest(state, flow["state"]):
        messages.error(request, "That Solid sign-in didn't come from here. Try again.")
        return redirect("account_login")
    key = unseal(flow["key"])
    try:
        config = oidc.discover(flow["issuer"])
        tokens, _, found = oidc.exchange(
            config,
            key,
            flow["client_id"],
            unseal(flow["client_secret"]),
            request.GET.get("code", ""),
            _callback_uri(request),
            flow,
        )
    except oidc.SolidError as e:
        messages.error(request, str(e))
        return redirect("account_login")

    webid = found.webid
    storage = found.storage[0] if found.storage else _guess_storage(webid)
    if not storage.endswith("/"):
        storage += "/"
    request.session[PENDING] = {
        "webid": webid,
        "issuer": config["issuer"],
        "token_endpoint": config["token_endpoint"],
        "client_id": flow["client_id"],
        "client_secret": flow["client_secret"],
        "storage": storage,
        "key": flow["key"],
        "refresh_token": seal(tokens.get("refresh_token", "")),
        "access_token": seal(tokens["access_token"]),
        "expires_in": int(tokens.get("expires_in", 300)),
    }
    provider = get_adapter().get_provider(request, "solid")
    sociallogin = provider.sociallogin_from_response(
        request, {"webid": webid, "name": found.name, "issuer": config["issuer"]}
    )
    sociallogin.state = {"process": flow["process"]}
    if flow["next"]:
        sociallogin.state["next"] = flow["next"]
    return complete_social_login(request, sociallogin)


def _guess_storage(webid):
    """Most pod servers keep the profile in <pod>/profile/card."""
    document = webid.split("#")[0]
    if "/profile/" in document:
        return document.split("/profile/")[0] + "/"
    return urljoin(document, "/")
