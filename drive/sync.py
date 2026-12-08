"""Moving kwizzes between KahDuke and Google Drive."""

from django.db import transaction

from kwizzes import markdown
from kwizzes.editing import save_kwiz
from kwizzes.models import Kwiz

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
    """Make a new kwiz from a Drive file and link the two."""
    token = account.token()
    meta = _usable(google.metadata(token, file_id))
    data = markdown.parse(google.read(token, meta))
    kwiz = save_kwiz(Kwiz(owner=account.user), data, account.user)
    link = DriveFile(kwiz=kwiz, owner=account.user, file_id=file_id)
    link.remember(meta)
    link.save()
    return kwiz


@transaction.atomic
def pull(account, link):
    """Replace the kwiz with the file's current contents."""
    token = account.token()
    meta = _usable(google.metadata(token, link.file_id))
    data = markdown.match_existing(link.kwiz, markdown.parse(google.read(token, meta)))
    save_kwiz(link.kwiz, data, account.user)
    link.remember(meta)
    link.save()
    return link.kwiz


def push(account, link):
    """Save the kwiz over its Drive file, unless the file changed since."""
    if not account.can_write:
        raise google.DriveError(
            "KahDuke can only read your Drive. Connect it with “Files you "
            "pick” to save kwizzes there."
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
    link.remember(google.update(token, link.file_id, markdown.render(link.kwiz)))
    link.save()
    return link


def push_new(account, kwiz, file_name=""):
    """Save a kwiz as a new Markdown file in My Drive, and link them."""
    if not account.can_write:
        raise google.DriveError(
            "KahDuke can only read your Drive. Connect it with “Files you "
            "pick” to save kwizzes there."
        )
    name = file_name.strip().replace("/", "-") or markdown.filename(kwiz)
    if not name.lower().endswith(".md"):
        name += ".md"
    meta = google.create(account.token(), name, markdown.render(kwiz))
    link = DriveFile(kwiz=kwiz, owner=account.user, file_id=meta["id"])
    link.remember(meta)
    link.save()
    return link
