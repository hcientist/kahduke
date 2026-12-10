from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from games.models import GameSession, Player, Response

from . import markdown
from .access import KWIZ_TOKENS
from .editing import save_kwiz
from .models import Kwiz

User = get_user_model()

SAMPLE = """---
visibility: public   # anyone can host it
reveal: counts
---

# Sorting warm-up

A few kwestions on sorting.

Second paragraph.

## Which sort is stable?
Think about equal keys.
![diagram](https://example.com/sorts.png)
{points=2000 time=30 reveal=full}

- [ ] Quicksort
- [x] Merge sort
- [ ] Selection sort {points=100}

## How fast is heapsort?
{scoring=scale}

- [1] O(n log n)
- [0.5] O(n^2) ![](https://example.com/n2.png)
- [ ] O(1)
"""


class ParseTests(TestCase):
    def test_full_sample(self):
        data = markdown.parse(SAMPLE)
        self.assertEqual(data.title, "Sorting warm-up")
        self.assertEqual(
            data.description, "A few kwestions on sorting.\n\nSecond paragraph."
        )
        self.assertEqual(data.visibility, "public")
        self.assertEqual(data.reveal_mode, "counts")
        first, second = data.slots
        self.assertEqual(first.reveal_mode, "full")
        self.assertEqual(
            first.kwestion.prompt, "Which sort is stable?\nThink about equal keys."
        )
        self.assertEqual(first.kwestion.media_url, "https://example.com/sorts.png")
        self.assertEqual(first.kwestion.default_points, 2000)
        self.assertEqual(first.kwestion.default_time_limit_sec, 30)
        self.assertEqual(
            [(c.body, c.correctness, c.points) for c in first.kwestion.choices],
            [
                ("Quicksort", 0, None),
                ("Merge sort", 1, None),
                ("Selection sort", 0, 100),
            ],
        )
        self.assertEqual(second.kwestion.scoring_mode, "scale")
        self.assertEqual(second.kwestion.choices[1].correctness, 0.5)
        self.assertEqual(second.kwestion.choices[1].body, "O(n^2)")
        self.assertEqual(
            second.kwestion.choices[1].media_url, "https://example.com/n2.png"
        )

    def test_partial_credit_implies_scale(self):
        data = markdown.parse("# T\n## Q\n- [0.25] a\n- [x] b\n")
        self.assertEqual(data.slots[0].kwestion.scoring_mode, "scale")

    def test_errors_name_the_line(self):
        with self.assertRaises(markdown.MarkdownError) as ctx:
            markdown.parse(
                "# T\n## Q\n{points=lots colour=red}\n- [x] a\nstray\n## Empty\n"
            )
        errors = "\n".join(ctx.exception.errors)
        self.assertIn("Kwestion on line 2: points must be a whole number", errors)
        self.assertIn("Line 3: unknown setting “colour”", errors)
        self.assertIn("Line 5: text after the answer choices", errors)
        self.assertIn("Kwestion on line 6: add at least one", errors)

    def test_missing_title(self):
        with self.assertRaises(markdown.MarkdownError):
            markdown.parse("## Q\n- [x] a\n")

    def test_schema_limits_are_reported(self):
        with self.assertRaises(markdown.MarkdownError) as ctx:
            markdown.parse("# T\n## Q\n{time=1}\n- [x] a\n")
        self.assertIn("Kwestion 1 (default_time_limit_sec)", ctx.exception.errors[0])

    def test_players_setting(self):
        data = markdown.parse("---\nplayers: shapes\n---\n# T\n## Q\n- [x] a\n")
        self.assertEqual(data.player_screen, "shapes")
        self.assertEqual(markdown.parse("# T\n## Q\n- [x] a\n").player_screen, "full")
        kwiz = save_kwiz(Kwiz(), data, AnonymousUser())
        self.assertIn("players: shapes\n", markdown.render(kwiz))
        with self.assertRaises(markdown.MarkdownError):
            markdown.parse("---\nplayers: everything\n---\n# T\n## Q\n- [x] a\n")

    def test_peer_instruction(self):
        text = (
            "---\npeer: on\n---\n# T\n"
            "## Q1\n- [x] a\n- [ ] b\n"
            "## Q1, rephrased\n{revote}\n- [x] a\n- [ ] b\n"
            "## Q2\n{peer=off points=500}\n- [x] a\n"
        )
        data = markdown.parse(text)
        self.assertTrue(data.peer_instruction)
        self.assertEqual(
            [(s.peer_instruction, s.is_revote) for s in data.slots],
            [(None, False), (None, True), (False, False)],
        )
        kwiz = save_kwiz(Kwiz(), data, AnonymousUser())
        self.assertEqual(len(kwiz.stops()), 2)
        rendered = markdown.render(kwiz)
        self.assertIn("peer: on\n", rendered)
        self.assertIn("{revote}\n", rendered)
        self.assertIn("{points=500 peer=off}\n", rendered)
        self.assertEqual(markdown.parse(rendered), data)
        self.assertFalse(markdown.parse("# T\n## Q\n- [x] a\n").peer_instruction)
        with self.assertRaises(markdown.MarkdownError) as ctx:
            markdown.parse("# T\n## Q\n{peer=maybe}\n- [x] a\n")
        self.assertIn("peer is on or off", ctx.exception.errors[0])

    def test_round_trip(self):
        kwiz = save_kwiz(Kwiz(), markdown.parse(SAMPLE), AnonymousUser())
        text = markdown.render(kwiz)
        self.assertEqual(markdown.parse(text), markdown.parse(SAMPLE))
        self.assertEqual(markdown.render(kwiz), text)


class ViewTests(TestCase):
    def setUp(self):
        # Start without the demo kwiz that migration 0003 seeds.
        Kwiz.objects.all().delete()

    def test_import_creates_an_anonymous_kwiz(self):
        response = self.client.post(reverse("kwizzes:import"), {"markdown": SAMPLE})
        kwiz = Kwiz.objects.get()
        self.assertRedirects(response, kwiz.get_absolute_url())
        self.assertIsNone(kwiz.owner)
        self.assertIn(kwiz.edit_token, self.client.session[KWIZ_TOKENS])
        self.assertEqual(kwiz.slots.count(), 2)

    def test_upload_and_owner(self):
        user = User.objects.create_user(username="ada", password="pw")
        self.client.force_login(user)
        upload = SimpleUploadedFile(
            "k.md", SAMPLE.encode(), content_type="text/markdown"
        )
        self.client.post(reverse("kwizzes:import"), {"file": upload})
        self.assertEqual(Kwiz.objects.get().owner, user)

    def test_bad_markdown_shows_errors(self):
        response = self.client.post(reverse("kwizzes:import"), {"markdown": "## Q\n"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "title")
        self.assertFalse(Kwiz.objects.exists())

    def test_export_needs_view_access(self):
        kwiz = save_kwiz(
            Kwiz(),
            markdown.parse(SAMPLE.replace("public", "private", 1)),
            AnonymousUser(),
        )
        url = reverse("kwizzes:export", args=[kwiz.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        kwiz.visibility = "public"
        kwiz.save()
        response = self.client.get(url + "?download")
        self.assertEqual(
            response["Content-Disposition"], 'attachment; filename="sorting-warm-up.md"'
        )
        self.assertContains(response, "## Which sort is stable?")

    def test_reimport_keeps_responses(self):
        self.client.post(reverse("kwizzes:import"), {"markdown": SAMPLE})
        kwiz = Kwiz.objects.get()
        slot = kwiz.ordered_slots().first()
        game = GameSession.objects.create(kwiz=kwiz)
        player = Player.objects.create(game_session=game, nickname="p")
        Response.objects.create(
            player=player,
            kwiz_kwestion=slot,
            answer_choice=slot.kwestion.choices.get(position=1),
            response_ms=100,
            points_awarded=1500,
        )
        edited = SAMPLE.replace("Merge sort", "Merge sort (stable!)")
        url = reverse("kwizzes:reimport", args=[kwiz.pk])
        self.assertContains(self.client.get(url), "## Which sort is stable?")
        self.client.post(url, {"markdown": edited})
        self.assertEqual(Response.objects.count(), 1)
        slot.refresh_from_db()
        self.assertEqual(
            slot.kwestion.choices.get(position=1).body, "Merge sort (stable!)"
        )

    def test_reimport_needs_edit_access(self):
        kwiz = save_kwiz(Kwiz(), markdown.parse(SAMPLE), AnonymousUser())
        response = self.client.post(
            reverse("kwizzes:reimport", args=[kwiz.pk]), {"markdown": SAMPLE}
        )
        self.assertEqual(response.status_code, 404)


class DemoKwizTests(TestCase):
    """The demo kwizzes seeded by migrations 0003 and 0004, and their
    Markdown twins in examples/."""

    def assert_matches_example(self, title, file_name):
        kwiz = Kwiz.objects.get(title=title, owner=None)
        path = settings.BASE_DIR / "examples" / file_name
        self.assertEqual(markdown.render(kwiz), path.read_text())
        self.assertEqual(markdown.parse(path.read_text()).title, title)
        self.assertEqual(kwiz.playability_errors(), [])
        self.assertTrue(kwiz.is_public)

    def test_bridge_of_death(self):
        self.assert_matches_example("The Bridge of Death", "bridge-of-death.md")

    def test_shes_a_witch(self):
        self.assert_matches_example("She's a Witch!", "shes-a-witch.md")

    def test_filename_drops_apostrophes(self):
        kwiz = Kwiz.objects.get(title="She's a Witch!")
        self.assertEqual(markdown.filename(kwiz), "shes-a-witch.md")
