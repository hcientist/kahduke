"""Keep the pod access from a Solid sign-in once there's a user to keep it
for: right away when signing in or connecting, or after the signup form when
KahDuke still needs an email address."""

from datetime import timedelta

from allauth.account.signals import user_logged_in, user_signed_up
from allauth.socialaccount.signals import social_account_added
from django.dispatch import receiver
from django.utils import timezone

from .models import SolidAccount
from .views import PENDING


def save_pending(request, user, sociallogin=None):
    if request is None or not user or not user.pk:
        return None
    if sociallogin is not None and sociallogin.account.provider != "solid":
        return None
    pending = request.session.pop(PENDING, None)
    if not pending:
        return None
    if sociallogin is not None and sociallogin.account.uid != pending["webid"]:
        return None
    SolidAccount.objects.filter(user=user).exclude(webid=pending["webid"]).delete()
    account, _ = SolidAccount.objects.update_or_create(
        webid=pending["webid"],
        defaults={
            "user": user,
            "issuer": pending["issuer"],
            "token_endpoint": pending["token_endpoint"],
            "client_id": pending["client_id"],
            "client_secret": pending["client_secret"],
            "storage": pending["storage"],
            "folder": pending["storage"] + "kahduke/",
            "dpop_key": pending["key"],
            "refresh_token": pending["refresh_token"],
            "access_token": pending["access_token"],
            "access_expires": timezone.now() + timedelta(seconds=pending["expires_in"]),
        },
    )
    return account


@receiver(user_logged_in)
def on_login(sender, request, user, sociallogin=None, **kwargs):
    if sociallogin is not None:
        save_pending(request, user, sociallogin)


@receiver(social_account_added)
def on_connect(sender, request, sociallogin, **kwargs):
    save_pending(request, sociallogin.user, sociallogin)


@receiver(user_signed_up)
def on_signup(sender, request, user, sociallogin=None, **kwargs):
    if sociallogin is not None:
        save_pending(request, user, sociallogin)
