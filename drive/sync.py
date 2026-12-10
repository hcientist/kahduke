"""Moving kwizzes and kwizlets between KahDuke and Google Drive."""

from django.db import transaction

from kwizlets import documents

from . import google
from .models import DriveFile


def _usable(meta):
    if meta.get("trashed"):
        raise google.DriveError(f"“{meta['name']}” is in the Drive trash.")
    kind = meta.get("mimeType", "")
    if kind != google.GOOGLE_DOC and not (
        kind == google.MARKDOWN or meta["name"].lower().endswith(".md")
    ):
        raise google.DriveError(
            f"“{meta['name']}” isn't a Markdown file or a Google Doc."
        )
    return meta


@transaction.atomic
def import_file(account, file_id):
    """Make a new kwiz or kwizlet from a Drive file and link the two."""
    token = account.token()
    meta = _usable(google.metadata(token, file_id))
    document = documents.create(google.read(token, meta), account.user)
    link = DriveFile(
        owner=account.user, file_id=file_id, **documents.link_kwargs(document)
    )
    link.remember(meta)
    link.save()
    return document


@transaction.atomic
def pull(account, link):
    """Replace the kwiz or kwizlet with the file's current contents."""
    token = account.token()
    meta = _usable(google.metadata(token, link.file_id))
    documents.update(link.document, google.read(token, meta), account.user)
    link.remember(meta)
    link.save()
    return link.document


def push(account, link):
    """Save the kwiz or kwizlet over its Drive file, unless the file
    changed since."""
    if not account.can_write:
        raise google.DriveError(
            "KahDuke can only read your Drive. Connect it with “Files you "
            "pick” to save files there."
        )
    if link.is_google_doc:
        raise google.DriveError(
            "KahDuke reads Google Docs but doesn't write them, so the Doc "
            "keeps its formatting. Save to a new .md file instead."
        )
    token = account.token()
    current = google.metadata(token, link.file_id)
    if link.version and str(current.get("version", "")) != link.version:
        raise google.DriveError(
            f"“{current['name']}” changed in Drive since KahDuke last synced it. "
            "Pull it first, or save to a new file."
        )
    link.remember(google.update(token, link.file_id, documents.render(link.document)))
    link.save()
    return link


def push_new(account, document, file_name=""):
    """Save a kwiz or kwizlet as a new Markdown file in My Drive, and link
    them."""
    if not account.can_write:
        raise google.DriveError(
            "KahDuke can only read your Drive. Connect it with “Files you "
            "pick” to save files there."
        )
    name = file_name.strip().replace("/", "-") or documents.filename(document)
    if not name.lower().endswith(".md"):
        name += ".md"
    meta = google.create(account.token(), name, documents.render(document))
    link = DriveFile(
        owner=account.user, file_id=meta["id"], **documents.link_kwargs(document)
    )
    link.remember(meta)
    link.save()
    return link
