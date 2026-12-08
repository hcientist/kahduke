import json
from datetime import timedelta
from unittest import mock
from urllib.parse import parse_qs, urlparse

import jwt
import requests
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from kwizzes.models import Kwiz

from . import google
from .models import DriveAccount, DriveFile

User = get_user_model()

CONF = {"CLIENT_ID": "cid", "CLIENT_SECRET": "csecret", "API_KEY": "", "APP_ID": ""}

KWIZ_MD = """# Sorting

## Which sort is stable?
- [ ] Quicksort
- [x] Merge sort
"""


def response(status=200, data=None, text=None):
    r = requests.Response()
    r.status_code = status
    if text is not None:
        r._content = text.encode()
    else:
        r._content = json.dumps(data if data is not None else {}).encode()
    return r


class FakeGoogle:
    """Google's token endpoint and a tiny Drive, in memory."""

    def __init__(self):
        self.calls = []
        self.scope = f"openid https://www.googleapis.com/auth/userinfo.email {google.SCOPE_FILES}"
        self.files = {
            "md1": {
                "id": "md1",
                "name": "sorting.md",
                "mimeType": "text/markdown",
                "version": "5",
                "webViewLink": "https://drive.google.com/file/d/md1/view",
                "trashed": False,
                "text": KWIZ_MD,
            },
            "doc1": {
                "id": "doc1",
                "name": "Sorting kwiz",
                "mimeType": google.GOOGLE_DOC,
                "version": "9",
                "webViewLink": "https://docs.google.com/document/d/doc1/edit",
                "trashed": False,
                "text": KWIZ_MD.replace("# Sorting", "# Sorting (from a Doc)"),
            },
        }

    def meta(self, f):
        return {k: v for k, v in f.items() if k != "text"}

    def post(self, url, data=None, **kwargs):
        self.calls.append(("POST", url, data))
        if url == google.TOKEN_URL:
            if data["grant_type"] == "authorization_code":
                if data["code"] != "good-code":
                    return response(400, {"error": "invalid_grant"})
                id_token = jwt.encode(
                    {"sub": "g-123", "email": "ada@gmail.com"}, "x", algorithm="HS256"
                )
                return response(
                    200,
                    {
                        "access_token": "access-1",
                        "refresh_token": "refresh-1",
                        "expires_in": 3599,
                        "scope": self.scope,
                        "id_token": id_token,
                    },
                )
            assert data["refresh_token"] == "refresh-1"
            return response(
                200,
                {"access_token": "access-2", "expires_in": 3599, "scope": self.scope},
            )
        if url == google.REVOKE_URL:
            return response(200)
        raise AssertionError(url)

    def request(self, method, url, headers=None, params=None, data=None, **kwargs):
        self.calls.append((method, url, params))
        assert headers["Authorization"].startswith("Bearer access-")
        path = urlparse(url).path
        params = params or {}
        if method == "GET" and path == "/drive/v3/files":
            return response(200, {"files": [self.meta(f) for f in self.files.values()]})
        if method == "GET" and path.startswith("/drive/v3/files/"):
            file_id, _, export = path.removeprefix("/drive/v3/files/").partition("/")
            f = self.files.get(file_id)
            if f is None:
                return response(404, {"error": {"message": "File not found"}})
            if export or params.get("alt") == "media":
                return response(200, text=f["text"])
            return response(200, self.meta(f))
        if method == "PATCH" and path.startswith("/upload/drive/v3/files/"):
            f = self.files[path.rsplit("/", 1)[1]]
            f["text"] = data.decode()
            f["version"] = str(int(f["version"]) + 1)
            return response(200, self.meta(f))
        if method == "POST" and path == "/upload/drive/v3/files":
            f = {
                "id": "new1",
                "name": json.loads(data.decode().split("\r\n\r\n")[1].split("\r\n")[0])[
                    "name"
                ],
                "mimeType": "text/markdown",
                "version": "1",
                "webViewLink": "https://drive.google.com/file/d/new1/view",
                "trashed": False,
                "text": data.decode(),
            }
            self.files["new1"] = f
            return response(200, self.meta(f))
        raise AssertionError(f"{method} {url}")


@override_settings(GOOGLE_DRIVE=CONF)
class DriveTests(TestCase):
    def setUp(self):
        self.google = FakeGoogle()
        for name in ("post", "request"):
            patcher = mock.patch.object(
                google.requests, name, side_effect=getattr(self.google, name)
            )
            patcher.start()
            self.addCleanup(patcher.stop)
        self.user = User.objects.create_user(username="ada", password="pw")
        self.client.force_login(self.user)

    def connect(self, access="files"):
        response = self.client.get(reverse("drive:connect"), {"access": access})
        query = parse_qs(urlparse(response["Location"]).query)
        return query, self.client.get(
            reverse("drive:callback"),
            {"code": "good-code", "state": query["state"][0]},
        )

    def test_page_offers_both_access_levels(self):
        response = self.client.get(reverse("drive:home"))
        self.assertContains(response, "?access=files")
        self.assertContains(response, "?access=read")

    @override_settings(GOOGLE_DRIVE={**CONF, "CLIENT_ID": ""})
    def test_hidden_until_configured(self):
        self.assertEqual(self.client.get(reverse("drive:home")).status_code, 404)
        self.assertNotContains(self.client.get(reverse("home")), "Google Drive")

    def test_connect_asks_for_offline_drive_file_access(self):
        query, response = self.connect()
        self.assertEqual(query["scope"], [f"openid email {google.SCOPE_FILES}"])
        self.assertEqual(query["access_type"], ["offline"])
        self.assertRedirects(
            response, reverse("drive:home"), fetch_redirect_response=False
        )
        account = DriveAccount.objects.get()
        self.assertEqual((account.email, account.google_id), ("ada@gmail.com", "g-123"))
        self.assertTrue(account.can_write)
        self.assertFalse(account.can_read_all)
        # Tokens are stored encrypted.
        self.assertNotIn("refresh-1", account.refresh_token)
        self.assertEqual(google.unseal(account.refresh_token), "refresh-1")

    def test_read_only_access(self):
        self.google.scope = f"openid email {google.SCOPE_READ}"
        query, _ = self.connect("read")
        self.assertEqual(query["scope"], [f"openid email {google.SCOPE_READ}"])
        account = DriveAccount.objects.get()
        self.assertTrue(account.can_read_all)
        self.assertFalse(account.can_write)

    def test_callback_checks_state(self):
        self.client.get(reverse("drive:connect"))
        self.client.get(reverse("drive:callback"), {"code": "good-code", "state": "x"})
        self.assertFalse(DriveAccount.objects.exists())

    def test_consent_without_drive_is_refused(self):
        self.google.scope = "openid email"
        self.connect()
        self.assertFalse(DriveAccount.objects.exists())

    def test_import_markdown_and_a_google_doc(self):
        self.connect()
        response = self.client.get(reverse("drive:home"))
        self.assertContains(response, "sorting.md")
        self.assertContains(response, "Google Doc")
        self.client.post(reverse("drive:import"), {"file_id": ["md1", "doc1"]})
        titles = set(
            Kwiz.objects.filter(owner=self.user).values_list("title", flat=True)
        )
        self.assertEqual(titles, {"Sorting", "Sorting (from a Doc)"})
        link = DriveFile.objects.get(file_id="md1")
        self.assertEqual((link.owner, link.version), (self.user, "5"))
        self.assertTrue(DriveFile.objects.get(file_id="doc1").is_google_doc)

    def test_pull_and_push(self):
        self.connect()
        self.client.post(reverse("drive:import"), {"file_id": "md1"})
        link = DriveFile.objects.get()
        kwiz = link.kwiz
        self.google.files["md1"]["text"] = KWIZ_MD.replace("Merge sort", "Mergesort")
        self.google.files["md1"]["version"] = "6"
        self.client.post(reverse("drive:pull", args=[link.pk]))
        self.assertTrue(
            kwiz.slots.get().kwestion.choices.filter(body="Mergesort").exists()
        )
        kwiz.title = "Sorting, edited"
        kwiz.save()
        self.client.post(reverse("drive:push", args=[link.pk]))
        self.assertIn("# Sorting, edited", self.google.files["md1"]["text"])
        link.refresh_from_db()
        self.assertEqual(link.version, "7")

    def test_push_refuses_to_overwrite_newer_changes(self):
        self.connect()
        self.client.post(reverse("drive:import"), {"file_id": "md1"})
        link = DriveFile.objects.get()
        self.google.files["md1"]["version"] = "8"
        response = self.client.post(reverse("drive:push", args=[link.pk]), follow=True)
        self.assertContains(response, "changed in Drive")
        self.assertEqual(self.google.files["md1"]["text"], KWIZ_MD)

    def test_google_docs_are_read_only(self):
        self.connect()
        self.client.post(reverse("drive:import"), {"file_id": "doc1"})
        link = DriveFile.objects.get()
        response = self.client.post(reverse("drive:push", args=[link.pk]), follow=True)
        self.assertContains(response, "doesn&#x27;t write them")

    def test_read_only_access_cannot_save(self):
        self.google.scope = f"openid email {google.SCOPE_READ}"
        self.connect("read")
        kwiz = Kwiz.objects.create(owner=self.user, title="Mine")
        response = self.client.post(
            reverse("drive:push_new"), {"kwiz": kwiz.pk}, follow=True
        )
        self.assertContains(response, "can only read your Drive")
        self.assertNotIn("new1", self.google.files)

    def test_save_a_kwiz_as_a_new_file(self):
        self.connect()
        kwiz = Kwiz.objects.create(owner=self.user, title="She's a Witch!")
        self.client.post(reverse("drive:push_new"), {"kwiz": kwiz.pk})
        self.assertEqual(self.google.files["new1"]["name"], "shes-a-witch.md")
        self.assertEqual(kwiz.drive_file.file_id, "new1")

    def test_kwizlets_import_push_and_save_new(self):
        from kwizlets.models import Kwizlet
        from kwizlets.tests import KWIZLET_MD

        self.connect()
        self.google.files["md1"]["text"] = KWIZLET_MD
        self.client.post(reverse("drive:import"), {"file_id": "md1"})
        link = DriveFile.objects.get()
        kwizlet = link.kwizlet
        self.assertIsNone(link.kwiz)
        self.assertEqual((kwizlet.title, kwizlet.cards.count()), ("Cell parts", 4))
        kwizlet.title = "Cell parts, edited"
        kwizlet.save()
        self.client.post(reverse("drive:push", args=[link.pk]))
        self.assertIn("# Cell parts, edited", self.google.files["md1"]["text"])
        self.assertIn("kind: kwizlet", self.google.files["md1"]["text"])
        self.client.post(reverse("drive:pull", args=[link.pk]))
        self.assertEqual(kwizlet.cards.count(), 4)

        deck = Kwizlet.objects.create(owner=self.user, title="Flags")
        page = self.client.get(reverse("drive:home"))
        self.assertContains(page, f'value="kwizlet:{deck.pk}"')
        self.client.post(reverse("drive:push_new"), {"kwiz": f"kwizlet:{deck.pk}"})
        self.assertEqual(deck.drive_file.name, "flags.md")
        self.assertContains(
            self.client.get(deck.get_absolute_url()), "Kept in Google Drive"
        )

    def test_other_users_links_are_off_limits(self):
        self.connect()
        self.client.post(reverse("drive:import"), {"file_id": "md1"})
        link = DriveFile.objects.get()
        other = User.objects.create_user(
            username="eve", email="eve@example.com", password="pw"
        )
        self.client.force_login(other)
        response = self.client.post(reverse("drive:push", args=[link.pk]))
        self.assertEqual(response.status_code, 404)

    def test_expired_access_token_is_refreshed(self):
        self.connect()
        account = DriveAccount.objects.get()
        account.access_expires = timezone.now() - timedelta(minutes=1)
        account.save()
        self.assertEqual(account.token(), "access-2")

    def test_revoked_access_says_to_reconnect(self):
        self.connect()
        account = DriveAccount.objects.get()
        account.access_expires = timezone.now() - timedelta(minutes=1)
        account.refresh_token = google.seal("revoked")
        account.save()
        self.google.post = mock.Mock(
            return_value=response(400, {"error": "invalid_grant"})
        )
        with mock.patch.object(google.requests, "post", self.google.post):
            response_ = self.client.get(reverse("drive:home"))
        self.assertContains(response_, "Connect Google Drive again")

    def test_picker_token(self):
        self.connect()
        url = reverse("drive:picker_token")
        self.assertEqual(self.client.get(url).status_code, 404)
        with self.settings(GOOGLE_DRIVE={**CONF, "API_KEY": "key", "APP_ID": "123"}):
            self.assertContains(
                self.client.get(reverse("drive:home")), "Choose from Drive"
            )
            data = self.client.get(url).json()
        self.assertEqual(data, {"token": "access-1", "api_key": "key", "app_id": "123"})

    def test_disconnect_revokes(self):
        self.connect()
        self.client.post(reverse("drive:disconnect"))
        self.assertFalse(DriveAccount.objects.exists())
        self.assertIn(
            ("POST", google.REVOKE_URL, {"token": "refresh-1"}), self.google.calls
        )
