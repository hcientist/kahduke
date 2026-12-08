from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from . import oidc
from .crypto import seal, unseal


class SolidAccount(models.Model):
    """A user's Solid pod, and KahDuke's sign-in with its identity provider.

    The DPoP key, refresh token and access token are stored encrypted.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="solid_pod"
    )
    webid = models.URLField(max_length=500, unique=True)
    issuer = models.URLField(max_length=500)
    token_endpoint = models.URLField(max_length=500)
    client_id = models.CharField(max_length=500)
    client_secret = models.TextField(blank=True)
    storage = models.URLField(max_length=500, help_text="The pod's root.")
    folder = models.URLField(max_length=500, help_text="Where kwizzes go.")
    dpop_key = models.TextField()
    refresh_token = models.TextField(blank=True)
    access_token = models.TextField(blank=True)
    access_expires = models.DateTimeField(null=True, blank=True)
    connected_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.webid

    @property
    def key(self):
        return unseal(self.dpop_key)

    def remember(self, tokens):
        if tokens.get("refresh_token"):
            self.refresh_token = seal(tokens["refresh_token"])
        self.access_token = seal(tokens["access_token"])
        self.access_expires = timezone.now() + timedelta(
            seconds=int(tokens.get("expires_in", 300))
        )

    def token(self):
        """A working access token, refreshed if it's about to expire."""
        soon = timezone.now() + timedelta(seconds=30)
        fresh = self.access_expires and self.access_expires > soon
        if fresh and (token := unseal(self.access_token)):
            return token
        refresh_token = unseal(self.refresh_token)
        if not refresh_token or not self.key:
            raise oidc.SolidError(
                "KahDuke's access to your pod has expired. Sign in with Solid again.",
                status=401,
            )
        tokens = oidc.refresh(
            {"token_endpoint": self.token_endpoint},
            self.key,
            self.client_id,
            unseal(self.client_secret),
            refresh_token,
        )
        self.remember(tokens)
        self.save(update_fields=["refresh_token", "access_token", "access_expires"])
        return unseal(self.access_token)


class PodFile(models.Model):
    """Which file in a pod a kwiz or kwizlet came from (or was saved to)."""

    # Exactly one of these is set.
    kwiz = models.OneToOneField(
        "kwizzes.Kwiz",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="pod_file",
    )
    kwizlet = models.OneToOneField(
        "kwizlets.Kwizlet",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="pod_file",
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="pod_files"
    )
    url = models.URLField(max_length=1000)
    # The ETag we last pulled or saved: saving sends If-Match, so the pod
    # refuses to overwrite a file someone changed since.
    etag = models.CharField(max_length=200, blank=True)
    modified = models.CharField(max_length=40, blank=True)
    synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "url"], name="one_kwiz_per_pod_file"
            ),
            models.CheckConstraint(
                condition=models.Q(kwiz__isnull=False, kwizlet__isnull=True)
                | models.Q(kwiz__isnull=True, kwizlet__isnull=False),
                name="pod_file_has_kwiz_or_kwizlet",
            ),
        ]

    def __str__(self):
        return f"{self.document} ↔ {self.url}"

    @property
    def document(self):
        """The linked kwiz or kwizlet."""
        return self.kwiz or self.kwizlet

    @property
    def name(self):
        return self.url.rstrip("/").rsplit("/", 1)[-1]
