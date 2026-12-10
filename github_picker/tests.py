from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings

from . import client
from .forms import GitHubLocation, GitHubLocationField

User = get_user_model()

TREE = {
    "truncated": False,
    "tree": [
        {"path": "README.md", "type": "blob"},
        {"path": "intro.md", "type": "blob"},
        {"path": "week1", "type": "tree"},
        {"path": "week1/sorting.md", "type": "blob"},
        {"path": "week1/notes.txt", "type": "blob"},
        {"path": "week1/extra", "type": "tree"},
        {"path": "week1/extra/heaps.MD", "type": "blob"},
        {"path": "images", "type": "tree"},
        {"path": "images/a.png", "type": "blob"},
    ],
}


def fake_github(routes):
    """Patch client._send to answer from `routes`: url fragment -> data."""
    calls = []

    def send(url, token="", etag=""):
        calls.append((url, token, etag))
        for fragment, data in routes.items():
            if fragment in url:
                if isinstance(data, Exception):
                    raise data
                return 200, f'"{fragment}"', data
        raise AssertionError(f"unexpected GitHub call: {url}")

    patcher = mock.patch.object(client, "_send", side_effect=send)
    return patcher, calls


class ClientTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_tree_counts_matching_files_per_folder(self):
        patcher, _ = fake_github({"/git/trees/main": TREE})
        with patcher:
            tree = client.tree("o/r", "main")
        counts = {f["path"]: f["count"] for f in tree["folders"]}
        self.assertEqual(counts, {"": 3, "images": 0, "week1": 2, "week1/extra": 1})
        self.assertEqual(
            tree["files"], ["intro.md", "week1/extra/heaps.MD", "week1/sorting.md"]
        )

    def test_search_kinds(self):
        repo = {"full_name": "o/kwizzes", "private": False, "default_branch": "main"}
        patcher, calls = fake_github(
            {"/users/o/repos": [repo], "/search/repositories": {"items": [repo]}}
        )
        with patcher:
            self.assertEqual(client.search_repos("o/")[0]["full_name"], "o/kwizzes")
            client.search_repos("o/kw")
            client.search_repos("kwiz")
        self.assertIn("/users/o/repos?sort=updated", calls[0][0])
        self.assertIn("q=kw%20in%3Aname%20user%3Ao", calls[1][0])
        self.assertIn("q=kwiz%20in%3Aname", calls[2][0])

    def test_repeats_come_from_the_cache(self):
        with mock.patch.object(client, "_send", return_value=(200, "", 1)) as send:
            client.get("/x", "t")
            client.get("/x", "t")
        self.assertEqual(send.call_count, 1)

    @override_settings(GITHUB_PICKER={"CACHE_SECONDS": 0})
    def test_stale_copies_are_revalidated_with_their_etag(self):
        responses = [(200, '"v1"', {"n": 1}), (304, '"v1"', None)]
        with mock.patch.object(client, "_send", side_effect=responses) as send:
            self.assertEqual(client.get("/x", "t"), {"n": 1})
            self.assertEqual(client.get("/x", "t"), {"n": 1})
        self.assertEqual(send.call_args.args, ("https://api.github.com/x", "t", '"v1"'))

    def test_tokens_dont_share_cache(self):
        with mock.patch.object(
            client, "_send", side_effect=[(200, "", 1), (200, "", 2)]
        ):
            self.assertEqual(client.get("/x", "alice"), 1)
            self.assertEqual(client.get("/x", "bob"), 2)

    def test_parse_url(self):
        self.assertEqual(
            client.parse_url("https://github.com/o/r/tree/dev/a/b/"),
            ("o/r", "dev", "a/b"),
        )
        self.assertEqual(client.parse_url("github.com/o/r.git"), ("o/r", "", ""))
        self.assertIsNone(client.parse_url("o/r"))


def yours(request):
    return [{"full_name": "me/kwizzes", "can_write": True, "private": True}]


def token_for(request, full_name=None):
    return f"token-for-{full_name or 'search'}"


@override_settings(
    GITHUB_PICKER={
        "REPOS": "github_picker.tests.yours",
        "TOKEN": "github_picker.tests.token_for",
    }
)
class ViewTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client.force_login(User.objects.create_user("dana"))

    def test_signed_out_is_refused(self):
        self.client.logout()
        self.assertEqual(self.client.get("/github-picker/repos/").status_code, 403)

    def test_repos_lists_yours_then_search_results(self):
        found = {
            "items": [
                {"full_name": "me/kwizzes", "default_branch": "main"},
                {"full_name": "else/kwizzes", "default_branch": "main"},
            ]
        }
        patcher, calls = fake_github({"/search/repositories": found})
        with patcher:
            data = self.client.get("/github-picker/repos/", {"q": "kwiz"}).json()
        self.assertEqual(
            [(r["full_name"], r["yours"]) for r in data["repos"]],
            [("me/kwizzes", True), ("else/kwizzes", False)],
        )
        self.assertEqual(calls[0][1], "token-for-search")

        with fake_github({})[0]:
            # Nothing typed: only yours, no search.
            data = self.client.get("/github-picker/repos/").json()
        self.assertEqual(len(data["repos"]), 1)

    def test_branches_put_the_default_first(self):
        patcher, calls = fake_github(
            {
                "/branches": [{"name": "dev"}, {"name": "main"}],
                "/repos/me/kwizzes": {
                    "full_name": "me/kwizzes",
                    "default_branch": "main",
                    "permissions": {"push": True},
                },
            }
        )
        with patcher:
            data = self.client.get(
                "/github-picker/branches/", {"repo": "https://github.com/me/kwizzes"}
            ).json()
        self.assertEqual(data["branches"], ["main", "dev"])
        self.assertEqual(data["default"], "main")
        self.assertTrue(data["repo"]["yours"])
        self.assertTrue(data["repo"]["can_write"])
        self.assertEqual(calls[0][1], "token-for-me/kwizzes")

    def test_tree_defaults_to_the_default_branch(self):
        patcher, _ = fake_github(
            {
                "/git/trees/trunk": TREE,
                "/repos/o/r": {"full_name": "o/r", "default_branch": "trunk"},
            }
        )
        with patcher:
            data = self.client.get("/github-picker/tree/", {"repo": "o/r"}).json()
        self.assertEqual(data["branch"], "trunk")
        self.assertEqual(len(data["files"]), 3)

    def test_errors(self):
        response = self.client.get("/github-picker/tree/", {"repo": "nope"})
        self.assertEqual(response.status_code, 400)
        patcher, _ = fake_github(
            {"/repos/o/gone": client.GitHubError("Not there.", status=404)}
        )
        with patcher:
            response = self.client.get("/github-picker/branches/", {"repo": "o/gone"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"error": "Not there."})


class FieldTests(SimpleTestCase):
    def test_clean(self):
        field = GitHubLocationField()
        self.assertEqual(
            field.clean(["o/r", "", "a//b/"]), GitHubLocation("o/r", "", "a/b")
        )
        self.assertEqual(
            field.clean(["https://github.com/o/r/tree/dev/week1", "", ""]),
            GitHubLocation("o/r", "dev", "week1"),
        )
        with self.assertRaises(ValidationError):
            field.clean(["not a repo", "", ""])
        with self.assertRaises(ValidationError):
            field.clean(["o/r", "", "../etc"])

    def test_renders_the_component(self):
        html = GitHubLocationField().widget.render(
            "where", GitHubLocation("o/r", "dev")
        )
        self.assertIn(
            '<github-location-picker class="github-picker" endpoint="/github-picker/repos/">',
            html,
        )
        self.assertIn('data-github-part="branch"', html)
        self.assertIn('value="dev"', html)
