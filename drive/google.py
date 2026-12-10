"""The few Google calls KahDuke makes: OAuth for Drive access, and Drive v3.

Signing in with Google is allauth's job and asks only for a name and email.
Drive access is a second, optional consent, so nobody grants it just to sign
in. Two levels are on offer:

- "files" (drive.file): read and write only the files the user picks in
  Google's file picker, plus the files KahDuke itself creates. Google treats
  this scope as non-sensitive, so it needs no security review.
- "read" (drive.readonly): read every file, so KahDuke can list all of the
  user's Markdown files without the picker. Google calls this a restricted
  scope: until the Google Cloud project passes Google's review, only the
  project's test users can grant it.
"""

import base64
import hashlib
import json
import time
from urllib.parse import urlencode

import jwt
import requests
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
FILES_URL = "https://www.googleapis.com/drive/v3/files"
UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"

SCOPE_FILES = "https://www.googleapis.com/auth/drive.file"
SCOPE_READ = "https://www.googleapis.com/auth/drive.readonly"
ACCESS_SCOPES = {"files": SCOPE_FILES, "read": SCOPE_READ}

GOOGLE_DOC = "application/vnd.google-apps.document"
MARKDOWN = "text/markdown"
FILE_FIELDS = "id,name,mimeType,version,webViewLink,modifiedTime,trashed"
TIMEOUT = 20


class DriveError(Exception):
    def __init__(self, message, status=None):
        self.status = status
        super().__init__(message)


def conf():
    return settings.GOOGLE_DRIVE


def enabled():
    return bool(conf()["CLIENT_ID"] and conf()["CLIENT_SECRET"])


def picker_enabled():
    return enabled() and bool(conf()["API_KEY"] and conf()["APP_ID"])


# --- refresh tokens are stored encrypted ---------------------------------


def _fernet():
    digest = hashlib.sha256(f"kahduke-drive:{settings.SECRET_KEY}".encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def seal(text):
    return _fernet().encrypt(text.encode()).decode() if text else ""


def unseal(text):
    try:
        return _fernet().decrypt(text.encode()).decode() if text else ""
    except InvalidToken:
        # SECRET_KEY changed: the user has to connect Drive again.
        return ""


# --- OAuth -------------------------------------------------------------------


def authorize_url(state, redirect_uri, access, login_hint=""):
    params = {
        "client_id": conf()["CLIENT_ID"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": f"openid email {ACCESS_SCOPES[access]}",
        "state": state,
        # A refresh token, so KahDuke can reach Drive later without asking.
        "access_type": "offline",
        "prompt": "consent",
        # Keep scopes granted earlier (the other access level, say).
        "include_granted_scopes": "true",
    }
    if login_hint:
        params["login_hint"] = login_hint
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


def _token_request(data):
    try:
        response = requests.post(TOKEN_URL, data=data, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise DriveError(f"Couldn't reach Google: {e}") from e
    body = response.json() if response.content else {}
    if response.status_code != 200:
        if body.get("error") == "invalid_grant":
            raise DriveError(
                "Google no longer accepts KahDuke's access to your Drive. "
                "Connect Google Drive again.",
                status=401,
            )
        raise DriveError(
            f"Google refused: {body.get('error_description') or body.get('error')}",
            status=response.status_code,
        )
    return body


def exchange_code(code, redirect_uri):
    """Trade an authorization code for tokens.

    Returns the token response, plus the Google account's `sub` and `email`
    from its id_token. The id_token came straight from Google's token
    endpoint over TLS, so OpenID Connect lets us skip checking its signature.
    """
    body = _token_request(
        {
            "code": code,
            "client_id": conf()["CLIENT_ID"],
            "client_secret": conf()["CLIENT_SECRET"],
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
    )
    claims = {}
    if body.get("id_token"):
        claims = jwt.decode(body["id_token"], options={"verify_signature": False})
    body["sub"] = claims.get("sub", "")
    body["email"] = claims.get("email", "")
    return body


def refresh(refresh_token):
    return _token_request(
        {
            "refresh_token": refresh_token,
            "client_id": conf()["CLIENT_ID"],
            "client_secret": conf()["CLIENT_SECRET"],
            "grant_type": "refresh_token",
        }
    )


def revoke(token):
    try:
        requests.post(REVOKE_URL, data={"token": token}, timeout=TIMEOUT)
    except requests.RequestException:
        pass  # Best effort: the user can also remove access in their account.


# --- Drive -------------------------------------------------------------------


def _call(method, url, token, **kwargs):
    headers = kwargs.pop("headers", {}) | {"Authorization": f"Bearer {token}"}
    try:
        response = requests.request(
            method, url, headers=headers, timeout=TIMEOUT, **kwargs
        )
    except requests.RequestException as e:
        raise DriveError(f"Couldn't reach Google Drive: {e}") from e
    if response.status_code == 404:
        raise DriveError(
            "Google Drive can't find that file, or KahDuke isn't allowed to "
            "open it. Pick it again with Choose from Drive.",
            status=404,
        )
    if response.status_code in (401, 403):
        try:
            message = response.json()["error"]["message"]
        except ValueError, KeyError, TypeError:
            message = response.text[:200]
        raise DriveError(
            f"Google Drive refused: {message}", status=response.status_code
        )
    if response.status_code >= 400:
        raise DriveError(
            f"Google Drive answered {response.status_code}.",
            status=response.status_code,
        )
    return response


def markdown_files(token, include_docs=False):
    """The Markdown files this token can see, newest first.

    With drive.file that's the ones picked or created through KahDuke; with
    drive.readonly, all of them. Google Docs are listed only when asked,
    since with drive.readonly that would be every Doc the user has.
    """
    kinds = [f"mimeType='{MARKDOWN}'", "name contains '.md'"]
    if include_docs:
        kinds.append(f"mimeType='{GOOGLE_DOC}'")
    query = f"({' or '.join(kinds)}) and trashed=false"
    files, page = [], None
    while True:
        params = {
            "q": query,
            "fields": f"nextPageToken,files({FILE_FIELDS})",
            "orderBy": "modifiedTime desc",
            "pageSize": 100,
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
        if page:
            params["pageToken"] = page
        body = _call("GET", FILES_URL, token, params=params).json()
        files += [
            f
            for f in body.get("files", [])
            if f["mimeType"] == GOOGLE_DOC
            or f["name"].lower().endswith(".md")
            or f["mimeType"] == MARKDOWN
        ]
        page = body.get("nextPageToken")
        if not page or len(files) >= 500:
            return files


def metadata(token, file_id):
    return _call(
        "GET",
        f"{FILES_URL}/{file_id}",
        token,
        params={"fields": FILE_FIELDS, "supportsAllDrives": "true"},
    ).json()


def read(token, meta):
    """A file's text. Google Docs come back converted to Markdown."""
    if meta["mimeType"] == GOOGLE_DOC:
        response = _call(
            "GET",
            f"{FILES_URL}/{meta['id']}/export",
            token,
            params={"mimeType": MARKDOWN},
        )
    else:
        response = _call(
            "GET",
            f"{FILES_URL}/{meta['id']}",
            token,
            params={"alt": "media", "supportsAllDrives": "true"},
        )
    return response.content.decode("utf-8-sig")


def update(token, file_id, text):
    """Replace a Markdown file's contents. Returns its new metadata."""
    return _call(
        "PATCH",
        f"{UPLOAD_URL}/{file_id}",
        token,
        params={
            "uploadType": "media",
            "fields": FILE_FIELDS,
            "supportsAllDrives": "true",
        },
        headers={"Content-Type": f"{MARKDOWN}; charset=utf-8"},
        data=text.encode(),
    ).json()


def create(token, name, text):
    """Create a Markdown file in the root of My Drive. Returns its metadata."""
    boundary = f"kahduke{int(time.time() * 1000)}"
    meta = json.dumps({"name": name, "mimeType": MARKDOWN})
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
        f"{meta}\r\n--{boundary}\r\nContent-Type: {MARKDOWN}; charset=UTF-8\r\n\r\n"
        f"{text}\r\n--{boundary}--\r\n"
    )
    return _call(
        "POST",
        UPLOAD_URL,
        token,
        params={"uploadType": "multipart", "fields": FILE_FIELDS},
        headers={"Content-Type": f"multipart/related; boundary={boundary}"},
        data=body.encode(),
    ).json()
