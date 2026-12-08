"""Kwizlets as Markdown, so they can live in GitHub, Google Drive or a Solid
pod next to kwizzes. The format:

    ---
    kind: kwizlet
    visibility: public          # private (default) | public
    ---

    # Cell parts

    Any paragraphs here become the description.

    - Mitochondria - Makes energy for the cell
    - Ribosome :: Builds proteins
    - Nucleus: Holds the DNA

`kind: kwizlet` is what tells a kwizlet file from a kwiz. Each list item is a
card. The term and definition split at the first tab, " :: ", dash with
spaces around it, ":" or "," (the same rules as pasting cards in the
editor; " :: " goes first so either side may contain a dash). `<br>` is a
line break inside a card.
"""

import re

from django.db import transaction

from kwizzes.markdown import MarkdownError

from .models import Card, Kwizlet, split_card

KEYS = {"kind", "title", "description", "visibility"}
ITEM = re.compile(r"^\s*[-*+]\s+(.*)$")
FRONTMATTER = re.compile(r"\A\s*---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)


def is_kwizlet(text):
    """Whether Markdown text declares itself a kwizlet."""
    match = FRONTMATTER.match(text)
    if not match:
        return False
    for line in match.group(1).splitlines():
        key, _, value = line.split(" #", 1)[0].partition(":")
        if key.strip().lower() == "kind":
            return value.strip().strip("\"'").lower() == "kwizlet"
    return False


def _unescape(text):
    return re.sub(r"<br\s*/?>", "\n", text).strip()


def parse(text):
    """Returns {"title", "description", "visibility", "cards": [(t, d)]}."""
    errors = []
    settings = {}
    body = text
    if match := FRONTMATTER.match(text):
        body = text[match.end() :]
        for lineno, line in enumerate(match.group(1).splitlines(), start=2):
            line = line.split(" #", 1)[0].strip()
            if not line:
                continue
            key, sep, value = line.partition(":")
            key = key.strip().lower()
            if not sep or key not in KEYS:
                errors.append(
                    f"Line {lineno}: unknown setting “{line}”. "
                    f"Use {', '.join(sorted(KEYS))}."
                )
            else:
                settings[key] = value.strip().strip("\"'")
    title = settings.get("title", "")
    description = [settings["description"]] if settings.get("description") else []
    cards = []
    offset = text.count("\n", 0, len(text) - len(body))
    for lineno, line in enumerate(body.splitlines(), start=offset + 1):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("# ") and not title and not cards:
            title = stripped[2:].strip()
        elif item := ITEM.match(line):
            card = split_card(item.group(1))
            if card is None:
                errors.append(
                    f"Line {lineno}: “{item.group(1)[:40]}” needs a separator "
                    "between the term and the definition, such as “ - ”."
                )
            else:
                cards.append(tuple(_unescape(side) for side in card))
        elif not cards:
            description.append(stripped)
        else:
            errors.append(
                f"Line {lineno}: after the cards, only more cards can follow."
            )
    if not title:
        errors.append("The kwizlet needs a title: a “# ” heading.")
    visibility = settings.get("visibility", "private").lower()
    if visibility not in Kwizlet.Visibility.values:
        errors.append(f"Visibility must be private or public, not “{visibility}”.")
    if errors:
        raise MarkdownError(errors)
    return {
        "title": title[:200],
        "description": "\n".join(description),
        "visibility": visibility,
        "cards": cards,
    }


def _escape(text):
    return text.strip().replace("\t", " ").replace("\r\n", "\n").replace("\n", "<br>")


def card_line(term, definition):
    """One card as a list item that parses back to the same card."""
    term, definition = _escape(term), _escape(definition)
    for sep in (" - ", " :: ", "\t"):
        line = f"{term}{sep}{definition}"
        if split_card(line) == (term, definition):
            return f"- {line}"
    return f"- {term} :: {definition}"


def render(kwizlet):
    out = ["---", "kind: kwizlet", f"visibility: {kwizlet.visibility}", "---", ""]
    out += [f"# {kwizlet.title}", ""]
    if kwizlet.description.strip():
        out += [kwizlet.description.strip(), ""]
    out += [card_line(c.term, c.definition) for c in kwizlet.ordered_cards()]
    return "\n".join(out).rstrip() + "\n"


def filename(kwizlet):
    title = re.sub(r"['’]", "", kwizlet.title.lower())
    slug = re.sub(r"[^a-z0-9]+", "-", title).strip("-")
    return f"{slug or 'kwizlet'}.md"


@transaction.atomic
def save(kwizlet, data):
    """Replace a kwizlet's title, description, visibility and cards."""
    kwizlet.title = data["title"]
    kwizlet.description = data["description"]
    kwizlet.visibility = data["visibility"]
    kwizlet.save()
    kwizlet.cards.all().delete()
    Card.objects.bulk_create(
        Card(kwizlet=kwizlet, position=i, term=t, definition=d)
        for i, (t, d) in enumerate(data["cards"])
    )
    return kwizlet
