"""Solid sign-in and pod sync, with the network faked at solid.oidc.

The whole flow also ran end to end against a real Community Solid Server
(see the PR); these tests pin down the decisions KahDuke makes itself.
"""

from unittest import mock
from urllib.parse import parse_qs, urlparse

import jwt
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from kwizzes.models import Kwiz

from . import oidc, sync
from .crypto import seal, unseal
from .models import PodFile, SolidAccount

User = get_user_model()

ISSUER = "https://pod.example/"
WEBID = "https://pod.example/ada/profile/card#me"
CONFIG = {
    "issuer": ISSUER,
    "authorization_endpoint": "https://pod.example/.oidc/auth",
    "token_endpoint": "https://pod.example/.oidc/token",
    "jwks_uri": "https://pod.example/.oidc/jwks",
    "registration_endpoint": "https://pod.example/.oidc/reg",
}
KWIZ_MD = "# Sorting\n\n## Which sort is stable?\n- [ ] Quicksort\n- [x] Merge sort\n"


def profile(issuers=(ISSUER,), storage=("https://pod.example/ada/",), name="Ada"):
    p = mock.Mock(spec=oidc.Profile)
    p.webid, p.issuers, p.storage, p.name = WEBID, list(issuers), list(storage), name
    return p


class DpopTests(TestCase):
    def test_proof_is_bound_to_the_request_and_token(self):
        key = oidc.new_key()
        proof = oidc.dpop_proof(key, "PUT", "https://pod.example/a.md?x=1", "tok")
        header = jwt.get_unverified_header(proof)
        self.assertEqual(header["typ"], "dpop+jwt")
        claims = jwt.decode(
            proof,
            jwt.PyJWK(header["jwk"]).key,
            algorithms=["ES256"],
        )
        self.assertEqual(
            (claims["htm"], claims["htu"]), ("PUT", "https://pod.example/a.md")
        )
        self.assertIn("ath", claims)

    def test_find_issuer(self):
        self.assertEqual(oidc.find_issuer("pod.example"), "https://pod.example")
        with mock.patch.object(oidc, "profile", return_value=profile()):
            self.assertEqual(oidc.find_issuer(WEBID), ISSUER)
        with (
            mock.patch.object(oidc, "profile", return_value=profile(issuers=())),
            self.assertRaises(oidc.SolidError),
        ):
            oidc.find_issuer(WEBID)


class ExchangeTests(TestCase):
    """The id_token's WebID counts only if that WebID trusts the issuer."""

    def setUp(self):
        patcher = mock.patch.object(
            oidc,
            "_token_request",
            return_value={"id_token": "x", "access_token": "a", "token_type": "DPoP"},
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        for target, value in (
            ("PyJWKClient", mock.Mock()),
            ("decode", mock.Mock(return_value={"webid": WEBID, "nonce": "n"})),
        ):
            p = mock.patch.object(oidc.jwt, target, value)
            p.start()
            self.addCleanup(p.stop)

    def exchange(self):
        return oidc.exchange(
            CONFIG, "key", "cid", "", "code", "cb", {"verifier": "v", "nonce": "n"}
        )

    def test_accepted_when_the_profile_names_the_issuer(self):
        with mock.patch.object(oidc, "profile", return_value=profile()):
            _, _, found = self.exchange()
        self.assertEqual(found.webid, WEBID)

    def test_rejected_when_the_profile_names_another_issuer(self):
        with (
            mock.patch.object(
                oidc, "profile", return_value=profile(issuers=["https://evil.example/"])
            ),
            self.assertRaisesRegex(oidc.SolidError, "doesn't name"),
        ):
            self.exchange()

    def test_rejected_on_a_replayed_nonce(self):
        oidc.jwt.decode.return_value = {"webid": WEBID, "nonce": "other"}
        with self.assertRaisesRegex(oidc.SolidError, "wasn't issued for this sign-in"):
            self.exchange()


class SignInTests(TestCase):
    def setUp(self):
        for name, value in (
            ("discover", mock.Mock(return_value=CONFIG)),
            ("register", mock.Mock(return_value=("dyn-client", "dyn-secret"))),
        ):
            p = mock.patch.object(oidc, name, value)
            p.start()
            self.addCleanup(p.stop)

    def start(self, **extra):
        response = self.client.post(
            reverse("solid_login"), {"provider": "pod.example", **extra}
        )
        return parse_qs(urlparse(response["Location"]).query)

    def finish(self, query, found=None):
        tokens = {
            "access_token": "access-1",
            "refresh_token": "refresh-1",
            "expires_in": 300,
            "token_type": "DPoP",
        }
        with mock.patch.object(
            oidc, "exchange", return_value=(tokens, {}, found or profile())
        ) as exchange:
            response = self.client.get(
                reverse("solid_callback"),
                {"code": "c", "state": query["state"][0]},
            )
        return response, exchange

    def test_sign_in_page_lists_solid(self):
        self.assertContains(self.client.get(reverse("account_login")), "Solid")

    def test_client_id_document(self):
        data = self.client.get(reverse("solid_client_id")).json()
        self.assertEqual(
            data["client_id"], "http://testserver/accounts/solid/client-id.jsonld"
        )
        self.assertIn(
            "http://testserver/accounts/solid/login/callback/", data["redirect_uris"]
        )
        self.assertIn("offline_access", data["scope"])

    def test_authorization_request(self):
        query = self.start()
        self.assertEqual(query["scope"], ["openid webid offline_access"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        # On plain http (tests, dev) KahDuke registers dynamically.
        self.assertEqual(query["client_id"], ["dyn-client"])

    @override_settings(
        SOLID={
            "ENABLED": True,
            "DEFAULT_PROVIDER": "",
            "CLIENT_REGISTRATION": "document",
        }
    )
    def test_client_id_document_on_https(self):
        query = self.start()
        self.assertEqual(
            query["client_id"], ["http://testserver/accounts/solid/client-id.jsonld"]
        )

    def test_new_user_gives_an_email_then_keeps_pod_access(self):
        response, exchange = self.finish(self.start())
        self.assertEqual(exchange.call_args.args[2], "dyn-client")
        self.assertRedirects(
            response, reverse("socialaccount_signup"), fetch_redirect_response=False
        )
        self.client.post(
            reverse("socialaccount_signup"),
            {"email": "ada@example.com", "username": "ada"},
        )
        user = User.objects.get()
        self.assertEqual((user.username, user.display_name), ("ada", "Ada"))
        self.assertEqual(SocialAccount.objects.get().uid, WEBID)
        account = SolidAccount.objects.get()
        self.assertEqual(account.user, user)
        self.assertEqual(account.folder, "https://pod.example/ada/kahduke/")
        self.assertEqual(unseal(account.refresh_token), "refresh-1")
        self.assertNotIn("refresh-1", account.refresh_token)
        self.assertEqual(unseal(account.client_secret), "dyn-secret")

    def test_connect_to_an_existing_account(self):
        user = User.objects.create_user(
            username="ada", email="ada@example.com", password="pw"
        )
        self.client.force_login(user)
        self.finish(self.start(process="connect"))
        self.assertEqual(SolidAccount.objects.get().user, user)
        self.assertEqual(SocialAccount.objects.get().user, user)

    def test_storage_is_guessed_when_the_profile_has_none(self):
        user = User.objects.create_user(
            username="ada", email="ada@example.com", password="pw"
        )
        self.client.force_login(user)
        self.finish(self.start(process="connect"), profile(storage=()))
        self.assertEqual(SolidAccount.objects.get().storage, "https://pod.example/ada/")

    def test_callback_checks_state(self):
        self.start()
        response = self.client.get(
            reverse("solid_callback"), {"code": "c", "state": "nope"}
        )
        self.assertRedirects(
            response, reverse("account_login"), fetch_redirect_response=False
        )
        self.assertFalse(User.objects.exists())

    def test_bad_provider_shows_an_error(self):
        oidc.discover.side_effect = oidc.SolidError("not a Solid identity provider")
        response = self.client.post(reverse("solid_login"), {"provider": "example.com"})
        self.assertContains(response, "not a Solid identity provider")


class PodTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="ada", email="ada@example.com", password="pw"
        )
        self.client.force_login(self.user)
        self.account = SolidAccount.objects.create(
            user=self.user,
            webid=WEBID,
            issuer=ISSUER,
            token_endpoint=CONFIG["token_endpoint"],
            client_id="cid",
            storage="https://pod.example/ada/",
            folder="https://pod.example/ada/kahduke/",
            dpop_key=seal(oidc.new_key()),
            refresh_token=seal("refresh-1"),
        )
        self.files = {"https://pod.example/ada/kahduke/sorting.md": [KWIZ_MD, '"e1"']}

        def read(key, token, url):
            text, etag = self.files[url]
            return text, etag

        def write(key, token, url, text, etag="", create=False):
            if create and url in self.files:
                raise oidc.SolidError("exists", status=412)
            if etag and self.files[url][1] != etag:
                raise oidc.SolidError("changed in your pod", status=412)
            new = f'"e{len(self.files) + len(text)}"'
            self.files[url] = [text, new]
            return new

        def listing(key, token, folder):
            return [(u, u.rsplit("/", 1)[1], "") for u in self.files]

        self.refresh = mock.Mock(
            return_value={
                "access_token": "access-2",
                "expires_in": 300,
                "token_type": "DPoP",
            }
        )
        for name, fn in (
            ("read", read),
            ("write", write),
            ("list_markdown", listing),
            ("refresh", self.refresh),
        ):
            p = mock.patch.object(oidc, name, side_effect=fn)
            p.start()
            self.addCleanup(p.stop)

    def test_home_lists_files(self):
        self.assertContains(self.client.get(reverse("pod:home")), "sorting.md")

    def test_token_refresh_uses_the_stored_refresh_token(self):
        self.assertEqual(self.account.token(), "access-2")
        self.assertEqual(self.refresh.call_args.args[4], "refresh-1")

    def test_import_pull_push(self):
        url = "https://pod.example/ada/kahduke/sorting.md"
        self.client.post(reverse("pod:import"), {"url": url})
        link = PodFile.objects.get()
        self.assertEqual((link.kwiz.title, link.etag), ("Sorting", '"e1"'))
        self.files[url] = [KWIZ_MD.replace("Merge sort", "Mergesort"), '"e2"']
        self.client.post(reverse("pod:pull", args=[link.pk]))
        link.refresh_from_db()
        self.assertEqual(link.etag, '"e2"')
        self.assertTrue(
            link.kwiz.slots.get().kwestion.choices.filter(body="Mergesort").exists()
        )
        link.kwiz.title = "Sorting, edited"
        link.kwiz.save()
        self.client.post(reverse("pod:push", args=[link.pk]))
        self.assertIn("# Sorting, edited", self.files[url][0])

    def test_kwizlets_import_pull_push_and_save_new(self):
        from kwizlets.models import Kwizlet
        from kwizlets.tests import KWIZLET_MD

        url = "https://pod.example/ada/kahduke/cells.md"
        self.files[url] = [KWIZLET_MD, '"c1"']
        self.client.post(reverse("pod:import"), {"url": url})
        link = PodFile.objects.get()
        self.assertEqual(link.kwizlet.title, "Cell parts")
        self.files[url] = [KWIZLET_MD.replace("Ribosome", "Ribosomes"), '"c2"']
        self.client.post(reverse("pod:pull", args=[link.pk]))
        self.assertTrue(link.kwizlet.cards.filter(term="Ribosomes").exists())
        self.client.post(reverse("pod:push", args=[link.pk]))
        self.assertIn("- Ribosomes - Builds proteins", self.files[url][0])

        deck = Kwizlet.objects.create(owner=self.user, title="Flags")
        self.client.post(reverse("pod:push_new"), {"kwiz": f"kwizlet:{deck.pk}"})
        self.assertEqual(deck.pod_file.url, "https://pod.example/ada/kahduke/flags.md")

    def test_someone_elses_kwizlet_cannot_be_saved(self):
        from kwizlets.models import Kwizlet

        deck = Kwizlet.objects.create(title="Not mine")
        self.client.post(reverse("pod:push_new"), {"kwiz": f"kwizlet:{deck.pk}"})
        self.assertFalse(PodFile.objects.exists())

    def test_push_refuses_to_overwrite_newer_changes(self):
        url = "https://pod.example/ada/kahduke/sorting.md"
        self.client.post(reverse("pod:import"), {"url": url})
        link = PodFile.objects.get()
        self.files[url][1] = '"someone-else"'
        response = self.client.post(reverse("pod:push", args=[link.pk]), follow=True)
        self.assertContains(response, "changed in your pod")
        self.assertEqual(self.files[url][0], KWIZ_MD)

    def test_only_files_in_the_kahduke_folder(self):
        with self.assertRaises(oidc.SolidError):
            sync.import_file(self.account, "https://pod.example/ada/private/diary.md")
        response = self.client.post(
            reverse("pod:import"),
            {"url": "https://pod.example/ada/private/diary.md"},
            follow=True,
        )
        self.assertContains(response, "only opens .md files in its pod folder")

    def test_save_a_new_file(self):
        kwiz = Kwiz.objects.create(owner=self.user, title="She's a Witch!")
        self.client.post(reverse("pod:push_new"), {"kwiz": kwiz.pk})
        self.assertIn("https://pod.example/ada/kahduke/shes-a-witch.md", self.files)
        self.assertEqual(
            kwiz.pod_file.url, "https://pod.example/ada/kahduke/shes-a-witch.md"
        )

    def test_save_new_never_overwrites(self):
        kwiz = Kwiz.objects.create(owner=self.user, title="Sorting")
        response = self.client.post(
            reverse("pod:push_new"), {"kwiz": kwiz.pk}, follow=True
        )
        self.assertContains(response, "already a file with that name")
        self.assertEqual(
            self.files["https://pod.example/ada/kahduke/sorting.md"][0], KWIZ_MD
        )

    def test_other_users_links_are_off_limits(self):
        self.client.post(
            reverse("pod:import"), {"url": "https://pod.example/ada/kahduke/sorting.md"}
        )
        link = PodFile.objects.get()
        eve = User.objects.create_user(
            username="eve", email="eve@example.com", password="pw"
        )
        self.client.force_login(eve)
        self.assertEqual(
            self.client.post(reverse("pod:push", args=[link.pk])).status_code, 404
        )

    def test_disconnect(self):
        self.client.post(reverse("pod:disconnect"))
        self.assertFalse(SolidAccount.objects.exists())
