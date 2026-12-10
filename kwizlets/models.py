"""Kwizlets: decks of flash cards, each a term and its definition.

They're owned the same way kwizzes are: by an account, or by the browser
that holds the edit token. Studying happens in the browser (static/js
/kwizlet.js), so a deck can be flipped through, tested on, or matched up
without any game running.
"""

import random
import re

from django.conf import settings
from django.db import models, transaction
from django.urls import reverse

from kwizzes.models import AnswerChoice, Kwestion, Kwiz, KwizKwestion, new_token

# A pasted line splits into term and definition at the first tab, else the
# first " :: ", else the first " - " (or en/em dash), else the first ":" or ",".
_SEPARATORS = ["\t", " :: ", re.compile(r"\s+[-–—]\s+"), ":", ","]


def split_card(line):
    """(term, definition) from one line, or None if it has no separator."""
    line = line.strip()
    for sep in _SEPARATORS:
        if isinstance(sep, str):
            parts = line.split(sep, 1)
        else:
            parts = sep.split(line, maxsplit=1)
        if len(parts) == 2 and parts[0].strip() and parts[1].strip():
            return parts[0].strip(), parts[1].strip()
    return None


def parse_cards(text):
    """Turn pasted text (one card per line) into (term, definition) pairs.
    Lines with no separator are skipped."""
    return [card for line in text.splitlines() if (card := split_card(line))]


class Kwizlet(models.Model):
    class Visibility(models.TextChoices):
        PRIVATE = "private", "Private"
        PUBLIC = "public", "Public"

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="kwizlets",
        help_text="Null for an anonymous creator, who edits via edit_token.",
    )
    edit_token = models.CharField(max_length=64, unique=True, default=new_token)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    visibility = models.CharField(
        max_length=10, choices=Visibility, default=Visibility.PRIVATE
    )
    copied_from = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="copies"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("kwizlets:detail", args=[self.pk])

    @property
    def is_public(self):
        return self.visibility == self.Visibility.PUBLIC

    def ordered_cards(self):
        return self.cards.order_by("position", "pk")

    def as_json(self):
        return [
            {"id": c.pk, "term": c.term, "definition": c.definition}
            for c in self.ordered_cards()
        ]

    @transaction.atomic
    def copy(self, owner=None):
        new = Kwizlet.objects.create(
            owner=owner,
            title=self.title,
            description=self.description,
            copied_from=self,
        )
        Card.objects.bulk_create(
            Card(kwizlet=new, position=c.position, term=c.term, definition=c.definition)
            for c in self.ordered_cards()
        )
        return new

    @transaction.atomic
    def to_kwiz(self, owner=None, prompt_with="definition"):
        """A hostable kwiz: one multiple-choice kwestion per card, asking for
        the term from its definition (or the other way round), with up to
        three other cards' answers as the wrong choices."""
        cards = list(self.ordered_cards())
        ask, answer = (
            ("definition", "term")
            if prompt_with == "definition"
            else ("term", "definition")
        )
        kwiz = Kwiz.objects.create(
            owner=owner,
            title=self.title,
            description=f"Made from the kwizlet “{self.title}”.",
        )
        for position, card in enumerate(cards):
            right = getattr(card, answer)
            others = list(
                {getattr(c, answer) for c in cards if getattr(c, answer) != right}
            )
            choices = [right] + random.sample(others, min(3, len(others)))
            random.shuffle(choices)
            kwestion = Kwestion.objects.create(owner=owner, prompt=getattr(card, ask))
            AnswerChoice.objects.bulk_create(
                AnswerChoice(
                    kwestion=kwestion,
                    position=i,
                    body=body[:500],
                    correctness=1 if body == right else 0,
                )
                for i, body in enumerate(choices)
            )
            KwizKwestion.objects.create(kwiz=kwiz, kwestion=kwestion, position=position)
        return kwiz


class Card(models.Model):
    kwizlet = models.ForeignKey(Kwizlet, on_delete=models.CASCADE, related_name="cards")
    position = models.PositiveIntegerField(default=0)
    term = models.TextField()
    definition = models.TextField()

    class Meta:
        ordering = ["position", "pk"]

    def __str__(self):
        return self.term[:60]
