from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from . import google


class DriveAccount(models.Model):
    """A user's consent for KahDuke to reach their Google Drive.

    The refresh token is stored encrypted (see google.seal). Access tokens
    last an hour and are refreshed as needed.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="google_drive"
    )
    google_id = models.CharField(max_length=64, blank=True)
    email = models.EmailField(blank=True)
    scopes = models.TextField(blank=True, help_text="Space-separated, as granted.")
    refresh_token = models.TextField(blank=True)
    access_token = models.TextField(blank=True)
    access_expires = models.DateTimeField(null=True, blank=True)
    connected_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user} ({self.email})"

    @property
    def can_pick_files(self):
        """drive.file: read and write files picked in Google's picker."""
        return google.SCOPE_FILES in self.scopes.split()

    @property
    def can_read_all(self):
        return google.SCOPE_READ in self.scopes.split()

    @property
    def can_write(self):
        return self.can_pick_files

    def remember(self, tokens):
        """Store a token response from Google."""
        if tokens.get("refresh_token"):
            self.refresh_token = google.seal(tokens["refresh_token"])
        if tokens.get("scope"):
            self.scopes = tokens["scope"]
        if tokens.get("sub"):
            self.google_id = tokens["sub"]
        if tokens.get("email"):
            self.email = tokens["email"]
        self.access_token = google.seal(tokens["access_token"])
        self.access_expires = timezone.now() + timedelta(
            seconds=int(tokens.get("expires_in", 3600))
        )

    def token(self):
        """A working access token, refreshed if it's about to expire."""
        soon = timezone.now() + timedelta(seconds=60)
        if self.access_token and self.access_expires and self.access_expires > soon:
            token = google.unseal(self.access_token)
            if token:
                return token
        refresh_token = google.unseal(self.refresh_token)
        if not refresh_token:
            raise google.DriveError("Connect Google Drive again.", status=401)
        self.remember(google.refresh(refresh_token))
        self.save(update_fields=["access_token", "access_expires", "scopes"])
        return google.unseal(self.access_token)


class DriveFile(models.Model):
    """Which Drive file a kwiz or kwizlet came from (or was saved to)."""

    # Exactly one of these is set.
    kwiz = models.OneToOneField(
        "kwizzes.Kwiz",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="drive_file",
    )
    kwizlet = models.OneToOneField(
        "kwizlets.Kwizlet",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="drive_file",
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="drive_files"
    )
    file_id = models.CharField(max_length=200)
    name = models.CharField(max_length=300)
    mime_type = models.CharField(max_length=100, blank=True)
    web_url = models.URLField(max_length=500, blank=True)
    # Drive's version number when we last pulled or saved. Saving refuses to
    # overwrite a file whose version has moved on since.
    version = models.CharField(max_length=40, blank=True)
    synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["owner", "file_id"], name="one_kwiz_per_drive_file"
            ),
            models.CheckConstraint(
                condition=models.Q(kwiz__isnull=False, kwizlet__isnull=True)
                | models.Q(kwiz__isnull=True, kwizlet__isnull=False),
                name="drive_file_has_kwiz_or_kwizlet",
            ),
        ]

    def __str__(self):
        return f"{self.document} ↔ Drive:{self.name}"

    @property
    def document(self):
        """The linked kwiz or kwizlet."""
        return self.kwiz or self.kwizlet

    @property
    def is_google_doc(self):
        return self.mime_type == google.GOOGLE_DOC

    def remember(self, meta):
        self.name = meta.get("name", self.name)
        self.mime_type = meta.get("mimeType", self.mime_type)
        self.web_url = meta.get("webViewLink", self.web_url)
        self.version = str(meta.get("version", ""))
        self.synced_at = timezone.now()
