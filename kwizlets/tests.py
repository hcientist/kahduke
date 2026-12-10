import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from kwizzes.models import Kwiz

from .models import Card, Kwizlet, parse_cards


def management(prefix="cards", total=0, initial=0):
    return {
        f"{prefix}-TOTAL_FORMS": str(total),
        f"{prefix}-INITIAL_FORMS": str(initial),
        f"{prefix}-MIN_NUM_FORMS": "0",
        f"{prefix}-MAX_NUM_FORMS": "1000",
    }


def make_kwizlet(n=4, **kwargs):
    kwizlet = Kwizlet.objects.create(title=kwargs.pop("title", "Cells"), **kwargs)
    for i in range(n):
        Card.objects.create(
            kwizlet=kwizlet, position=i, term=f"term {i}", definition=f"def {i}"
        )
    return kwizlet


class ParseCardsTests(TestCase):
    def test_separators(self):
        text = (
            "mitochondria\tpowerhouse of the cell\n"
            "ribosome - makes proteins\n"
            "nucleus – holds the DNA - mostly\n"
            "\n"
            "cell wall: plants have one\n"
            "chloroplast, does photosynthesis\n"
            "no separator here\n"
            "half-life - time to decay by half\n"
        )
        self.assertEqual(
            parse_cards(text),
            [
                ("mitochondria", "powerhouse of the cell"),
                ("ribosome", "makes proteins"),
                ("nucleus", "holds the DNA - mostly"),
                ("cell wall", "plants have one"),
                ("chloroplast", "does photosynthesis"),
                # A hyphen inside a word isn't a separator.
                ("half-life", "time to decay by half"),
            ],
        )

    def test_tab_wins_over_other_separators(self):
        self.assertEqual(parse_cards("a: b\tc - d"), [("a: b", "c - d")])


class EditTests(TestCase):
    def test_create_anonymously_with_rows_and_paste(self):
        data = {
            "title": "Cells",
            "description": "",
            "visibility": "private",
            "paste": "ribosome - makes proteins\nnucleus - holds the DNA",
            **management(total=3),
            "cards-0-term": "mitochondria",
            "cards-0-definition": "powerhouse of the cell",
            # Rows 1 and 2 left blank: skipped.
            "cards-1-term": "",
            "cards-1-definition": "",
            "cards-2-term": "",
            "cards-2-definition": "",
        }
        response = self.client.post(reverse("kwizlets:create"), data)
        kwizlet = Kwizlet.objects.get()
        # Pasting goes back to the editor so the new rows can be checked.
        self.assertRedirects(response, reverse("kwizlets:edit", args=[kwizlet.pk]))
        self.assertEqual(
            list(kwizlet.ordered_cards().values_list("term", "position")),
            [("mitochondria", 0), ("ribosome", 1), ("nucleus", 2)],
        )
        self.assertIsNone(kwizlet.owner)
        # This browser can edit it; another can't even see it.
        self.assertEqual(self.client.get(kwizlet.get_absolute_url()).status_code, 200)
        other = self.client_class()
        self.assertEqual(other.get(kwizlet.get_absolute_url()).status_code, 404)
        self.assertEqual(
            other.get(reverse("kwizlets:edit", args=[kwizlet.pk])).status_code, 404
        )

    def test_half_filled_row_is_an_error(self):
        data = {
            "title": "Cells",
            "visibility": "private",
            **management(total=1),
            "cards-0-term": "mitochondria",
            "cards-0-definition": "",
        }
        response = self.client.post(reverse("kwizlets:create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Kwizlet.objects.exists())

    def test_paste_with_no_cards_is_an_error(self):
        data = {
            "title": "x",
            "visibility": "private",
            "paste": "just words",
            **management(),
        }
        response = self.client.post(reverse("kwizlets:create"), data)
        self.assertContains(response, "No cards found")
        self.assertFalse(Kwizlet.objects.exists())

    def test_edit_removes_and_renumbers(self):
        kwizlet = make_kwizlet(3)
        session = self.client.session
        session["kwizlet_edit_tokens"] = [kwizlet.edit_token]
        session.save()
        cards = list(kwizlet.ordered_cards())
        data = {
            "title": "Cells 2",
            "visibility": "public",
            **management(total=3, initial=3),
        }
        for i, card in enumerate(cards):
            data |= {
                f"cards-{i}-id": card.pk,
                f"cards-{i}-term": card.term,
                f"cards-{i}-definition": card.definition,
            }
        data["cards-0-DELETE"] = "on"
        data["cards-2-term"] = "changed"
        response = self.client.post(reverse("kwizlets:edit", args=[kwizlet.pk]), data)
        self.assertRedirects(response, kwizlet.get_absolute_url())
        kwizlet.refresh_from_db()
        self.assertEqual((kwizlet.title, kwizlet.is_public), ("Cells 2", True))
        self.assertEqual(
            list(kwizlet.ordered_cards().values_list("term", "position")),
            [("term 1", 0), ("changed", 1)],
        )

    def test_edit_link_grants_access(self):
        kwizlet = make_kwizlet()
        response = self.client.get(
            reverse("kwizlets:edit_by_token", args=[kwizlet.edit_token])
        )
        self.assertRedirects(response, reverse("kwizlets:edit", args=[kwizlet.pk]))

    def test_signing_in_claims_anonymous_kwizlets(self):
        kwizlet = make_kwizlet()
        self.client.get(reverse("kwizlets:edit_by_token", args=[kwizlet.edit_token]))
        user = get_user_model().objects.create_user(
            username="ada", email="ada@example.com", password="pw-ada-123"
        )
        self.client.post(
            reverse("account_login"), {"login": "ada", "password": "pw-ada-123"}
        )
        kwizlet.refresh_from_db()
        self.assertEqual(kwizlet.owner, user)


class PagesTests(TestCase):
    def test_index_shows_mine_and_public(self):
        public = make_kwizlet(title="Public deck", visibility="public")
        make_kwizlet(title="Someone's private deck")
        response = self.client.get(reverse("kwizlets:index"))
        self.assertContains(response, "Public deck")
        self.assertNotContains(response, "Someone's private deck")
        response = self.client.get(reverse("kwizlets:index"), {"q": "nothing"})
        self.assertNotContains(response, public.title)

    def test_study_pages(self):
        kwizlet = make_kwizlet(3, visibility="public")
        for mode in ("cards", "test", "match"):
            response = self.client.get(
                reverse("kwizlets:study", args=[kwizlet.pk, mode])
            )
            self.assertEqual(response.status_code, 200)
        cards = json.loads(
            response.content.decode()
            .split('id="cards" type="application/json">')[1]
            .split("</script>")[0]
        )
        self.assertEqual([c["term"] for c in cards], ["term 0", "term 1", "term 2"])
        self.assertEqual(
            self.client.get(
                reverse("kwizlets:study", args=[kwizlet.pk, "nope"])
            ).status_code,
            404,
        )

    def test_match_needs_two_cards(self):
        kwizlet = make_kwizlet(1, visibility="public")
        response = self.client.get(kwizlet.get_absolute_url())
        self.assertContains(response, 'data-testid="mode-test"')
        self.assertNotContains(response, 'data-testid="mode-match"')

    def test_private_study_page_is_hidden(self):
        kwizlet = make_kwizlet()
        response = self.client.get(
            reverse("kwizlets:study", args=[kwizlet.pk, "cards"])
        )
        self.assertEqual(response.status_code, 404)


class CopyAndKwizTests(TestCase):
    def test_copy(self):
        kwizlet = make_kwizlet(3, visibility="public")
        response = self.client.post(reverse("kwizlets:copy", args=[kwizlet.pk]))
        copy = Kwizlet.objects.exclude(pk=kwizlet.pk).get()
        self.assertRedirects(response, reverse("kwizlets:edit", args=[copy.pk]))
        self.assertEqual(copy.copied_from, kwizlet)
        self.assertEqual(copy.cards.count(), 3)
        self.assertFalse(copy.is_public)

    def test_turn_into_a_kwiz(self):
        kwizlet = make_kwizlet(5, visibility="public")
        response = self.client.post(reverse("kwizlets:to_kwiz", args=[kwizlet.pk]))
        kwiz = Kwiz.objects.get(title="Cells")
        self.assertRedirects(response, reverse("kwizzes:edit", args=[kwiz.pk]))
        self.assertEqual(kwiz.playability_errors(), [])
        slots = list(kwiz.ordered_slots().prefetch_related("kwestion__choices"))
        self.assertEqual(len(slots), 5)
        for i, slot in enumerate(slots):
            self.assertEqual(slot.kwestion.prompt, f"def {i}")
            choices = list(slot.kwestion.choices.all())
            self.assertEqual(len(choices), 4)
            right = [c.body for c in choices if c.correctness == 1]
            self.assertEqual(right, [f"term {i}"])

    def test_kwiz_asking_with_terms(self):
        kwizlet = make_kwizlet(2, visibility="public")
        self.client.post(
            reverse("kwizlets:to_kwiz", args=[kwizlet.pk]), {"ask": "term"}
        )
        slot = Kwiz.objects.get(title="Cells").ordered_slots().first()
        self.assertEqual(slot.kwestion.prompt, "term 0")
        self.assertEqual(slot.kwestion.choices.count(), 2)

    def test_kwiz_needs_two_cards(self):
        kwizlet = make_kwizlet(1, visibility="public")
        self.client.post(reverse("kwizlets:to_kwiz", args=[kwizlet.pk]))
        self.assertFalse(Kwiz.objects.filter(title="Cells").exists())

    def test_delete(self):
        kwizlet = make_kwizlet()
        self.client.get(reverse("kwizlets:edit_by_token", args=[kwizlet.edit_token]))
        self.client.post(reverse("kwizlets:delete", args=[kwizlet.pk]))
        self.assertFalse(Kwizlet.objects.exists())
        self.assertFalse(Card.objects.exists())


KWIZLET_MD = """---
kind: kwizlet
visibility: public
---

# Cell parts

The bits inside a cell.

- Mitochondria - Makes energy for the cell
- Ribosome :: Builds proteins - one amino acid at a time
- Half-life - Time to decay by half
- Nucleus: Holds the DNA<br>and runs the cell
"""


class MarkdownTests(TestCase):
    def test_parse(self):
        from .markdown import is_kwizlet, parse

        self.assertTrue(is_kwizlet(KWIZLET_MD))
        self.assertFalse(is_kwizlet("# A kwiz\n\n## Q\n- [x] a\n"))
        data = parse(KWIZLET_MD)
        self.assertEqual(
            (data["title"], data["description"], data["visibility"]),
            ("Cell parts", "The bits inside a cell.", "public"),
        )
        self.assertEqual(
            data["cards"],
            [
                ("Mitochondria", "Makes energy for the cell"),
                ("Ribosome", "Builds proteins - one amino acid at a time"),
                ("Half-life", "Time to decay by half"),
                ("Nucleus", "Holds the DNA\nand runs the cell"),
            ],
        )

    def test_round_trip_with_awkward_cards(self):
        from .markdown import parse, render, save

        kwizlet = Kwizlet.objects.create(title="Awkward", description="Two\nlines")
        awkward = [
            ("a - b", "c"),
            ("ratio: 1:2", "half - ish"),
            ("x :: y", "z"),
            ("multi\nline", "def\nwith lines"),
            ("comma, term", "plain"),
        ]
        for i, (t, d) in enumerate(awkward):
            Card.objects.create(kwizlet=kwizlet, position=i, term=t, definition=d)
        text = render(kwizlet)
        data = parse(text)
        self.assertEqual(data["cards"], awkward)
        self.assertEqual(data["description"], "Two\nlines")
        copy = save(Kwizlet(), data)
        self.assertEqual(render(copy), text)

    def test_errors(self):
        from kwizzes.markdown import MarkdownError

        from .markdown import parse

        with self.assertRaises(MarkdownError) as caught:
            parse("---\nkind: kwizlet\ncolour: red\n---\n\n- no separator\n")
        errors = "\n".join(caught.exception.errors)
        self.assertIn("unknown setting", errors)
        self.assertIn("needs a separator", errors)
        self.assertIn("needs a title", errors)

    def test_download(self):
        kwizlet = make_kwizlet(2, visibility="public")
        response = self.client.get(
            reverse("kwizlets:export", args=[kwizlet.pk]) + "?download"
        )
        self.assertEqual(
            response["Content-Disposition"], 'attachment; filename="cells.md"'
        )
        self.assertIn("- term 0 - def 0", response.content.decode())


class DocumentTests(TestCase):
    def test_create_picks_the_kind(self):
        from .documents import create

        user = get_user_model().objects.create_user(
            username="ada", email="ada@example.com", password="pw"
        )
        kwizlet = create(KWIZLET_MD, user)
        self.assertIsInstance(kwizlet, Kwizlet)
        self.assertEqual((kwizlet.owner, kwizlet.cards.count()), (user, 4))
        kwiz = create("# A kwiz\n\n## Q\n- [x] a\n- [ ] b\n", user)
        self.assertIsInstance(kwiz, Kwiz)

    def test_update_refuses_a_change_of_kind(self):
        from kwizzes.markdown import MarkdownError

        from .documents import update

        kwizlet = make_kwizlet()
        with self.assertRaises(MarkdownError):
            update(kwizlet, "# A kwiz\n\n## Q\n- [x] a\n", None)

    def test_document_field(self):
        from django import forms

        from .documents import DocumentField

        kwiz = Kwiz.objects.create(title="K")
        kwizlet = make_kwizlet()

        class Form(forms.Form):
            kwiz = DocumentField()

        def clean(value):
            form = Form({"kwiz": value})
            form.fields["kwiz"].offer(
                Kwiz.objects.filter(pk=kwiz.pk), Kwizlet.objects.all()
            )
            return form.cleaned_data["kwiz"] if form.is_valid() else None

        self.assertEqual(clean(f"kwizlet:{kwizlet.pk}"), kwizlet)
        self.assertEqual(clean(f"kwiz:{kwiz.pk}"), kwiz)
        self.assertEqual(clean(str(kwiz.pk)), kwiz)
        self.assertIsNone(clean("kwiz:999999"))
        self.assertIsNone(clean("other:1"))
