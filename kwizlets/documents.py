"""Kwizzes and kwizlets, as files: what the GitHub, Google Drive and Solid
syncs use, so they handle either kind the same way. A file is a kwizlet if
its frontmatter says `kind: kwizlet`; otherwise it's a kwiz."""

from django import forms

from kwizzes import markdown as kwiz_markdown
from kwizzes.editing import save_kwiz
from kwizzes.models import Kwiz

from . import markdown as kwizlet_markdown
from .models import Kwizlet


def is_kwizlet(document):
    return isinstance(document, Kwizlet)


def render(document):
    if is_kwizlet(document):
        return kwizlet_markdown.render(document)
    return kwiz_markdown.render(document)


def filename(document):
    if is_kwizlet(document):
        return kwizlet_markdown.filename(document)
    return kwiz_markdown.filename(document)


def create(text, user):
    """A new kwiz or kwizlet, owned by `user`, from a file's text."""
    if kwizlet_markdown.is_kwizlet(text):
        return kwizlet_markdown.save(Kwizlet(owner=user), kwizlet_markdown.parse(text))
    return save_kwiz(Kwiz(owner=user), kwiz_markdown.parse(text), user)


def update(document, text, user):
    """Replace a linked kwiz or kwizlet with a file's text. The file has to
    still be the same kind."""
    if is_kwizlet(document):
        if not kwizlet_markdown.is_kwizlet(text):
            raise kwiz_markdown.MarkdownError(
                ["That file is no longer a kwizlet (it lacks “kind: kwizlet”)."]
            )
        return kwizlet_markdown.save(document, kwizlet_markdown.parse(text))
    if kwizlet_markdown.is_kwizlet(text):
        raise kwiz_markdown.MarkdownError(
            ["That file is now a kwizlet, but it's linked to a kwiz."]
        )
    data = kwiz_markdown.match_existing(document, kwiz_markdown.parse(text))
    return save_kwiz(document, data, user)


def link_kwargs(document):
    """The link model field for this document: kwiz=… or kwizlet=…."""
    return {"kwizlet" if is_kwizlet(document) else "kwiz": document}


class DocumentField(forms.ChoiceField):
    """Pick one of a user's kwizzes or kwizlets. Values are "kwiz:<pk>" or
    "kwizlet:<pk>"; a bare pk means a kwiz. Cleans to the object."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("label", "Kwiz or kwizlet")
        super().__init__(*args, **kwargs)
        self.kwizzes = Kwiz.objects.none()
        self.kwizlets = Kwizlet.objects.none()

    def offer(self, kwizzes, kwizlets):
        if kwizzes is None:
            kwizzes = Kwiz.objects.none()
        if kwizlets is None:
            kwizlets = Kwizlet.objects.none()
        self.kwizzes, self.kwizlets = kwizzes, kwizlets
        groups = []
        if kwizzes:
            groups.append(("Kwizzes", [(f"kwiz:{k.pk}", k.title) for k in kwizzes]))
        if kwizlets:
            groups.append(
                ("Kwizlets", [(f"kwizlet:{k.pk}", k.title) for k in kwizlets])
            )
        self.choices = groups

    def valid_value(self, value):
        return True  # checked against the querysets in clean()

    def clean(self, value):
        value = super().clean(value)
        kind, _, pk = value.rpartition(":")
        queryset = self.kwizlets if kind == "kwizlet" else self.kwizzes
        if kind not in ("", "kwiz", "kwizlet") or not pk.isdigit():
            raise forms.ValidationError("Pick one of the listed kwizzes or kwizlets.")
        document = queryset.filter(pk=int(pk)).first()
        if document is None:
            raise forms.ValidationError("Pick one of the listed kwizzes or kwizlets.")
        return document
