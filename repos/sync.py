"""Moving kwizzes and kwizlets between KahDuke and a linked GitHub repo."""

import logging

from django.db import transaction
from django.utils import timezone

from kwizlets import documents
from kwizzes import markdown

from . import github
from .models import Installation, LinkedFile, Repo

log = logging.getLogger(__name__)


def list_files(repo):
    return github.markdown_files(repo.full_name, repo.branch, repo.path, repo.token())


def _read(repo, file_path):
    return github.read_file(repo.full_name, repo.branch, file_path, repo.token())


@transaction.atomic
def import_file(repo, file_path, user):
    """Make a new kwiz or kwizlet from a repo file and link the two.
    Returns the kwiz or kwizlet."""
    text, sha = _read(repo, file_path)
    document = documents.create(text, user)
    LinkedFile.objects.create(
        repo=repo,
        file_path=file_path,
        sha=sha,
        synced_at=timezone.now(),
        **documents.link_kwargs(document),
    )
    return document


@transaction.atomic
def pull(link, user):
    """Replace the kwiz or kwizlet with the file's current contents."""
    text, sha = _read(link.repo, link.file_path)
    documents.update(link.document, text, user)
    link.sha = sha
    link.synced_at = timezone.now()
    link.save(update_fields=["sha", "synced_at"])
    return link.document


def push(link):
    """Commit the kwiz or kwizlet to its file. GitHub rejects it if the file
    changed."""
    repo = link.repo
    token = repo.token(write=True)
    verb = "Update" if link.sha else "Add"
    document = link.document
    kind = "kwizlet" if documents.is_kwizlet(document) else "kwiz"
    link.sha = github.write_file(
        repo.full_name,
        repo.branch,
        link.file_path,
        documents.render(document),
        f"{verb} {kind} “{document.title}” from KahDuke",
        sha=link.sha,
        token=token,
    )
    link.synced_at = timezone.now()
    if link.pk:
        link.save(update_fields=["sha", "synced_at"])
    else:
        link.save()
    return link


def push_new(repo, document, file_name=""):
    """Link a kwiz or kwizlet to a new file in the repo's folder and commit
    it."""
    name = file_name.strip().strip("/") or documents.filename(document)
    if not name.lower().endswith(".md"):
        name += ".md"
    file_path = f"{repo.path}/{name}" if repo.path else name
    link = LinkedFile(repo=repo, file_path=file_path, **documents.link_kwargs(document))
    push(link)  # saves the link only once GitHub has the file
    return link


def on_push(payload):
    """Webhook: pull every linked kwiz or kwizlet whose file this push added
    or changed.

    Returns how many were updated. A file that no longer parses is logged
    and skipped; its kwiz or kwizlet keeps its last good version.
    """
    ref = payload.get("ref", "")
    if not ref.startswith("refs/heads/"):
        return 0
    branch = ref.removeprefix("refs/heads/")
    full_name = payload.get("repository", {}).get("full_name", "")
    installation_id = payload.get("installation", {}).get("id")
    changed = set()
    for commit in payload.get("commits", []):
        changed.update(commit.get("added", []))
        changed.update(commit.get("modified", []))
    links = LinkedFile.objects.filter(
        repo__in=Repo.objects.filter(
            full_name__iexact=full_name,
            branch=branch,
            installation__installation_id=installation_id,
        ),
        file_path__in=changed,
    ).select_related("repo__installation", "kwiz__owner", "kwizlet__owner")
    updated = 0
    for link in links:
        try:
            pull(link, link.document.owner)
        except (github.GitHubError, markdown.MarkdownError) as e:
            log.warning("Webhook pull of %s failed: %s", link, e)
        else:
            updated += 1
    return updated


def remember_installations(user, found):
    """Record the installations GitHub listed for `user` (from
    /user/installations, asked with the user's own token) as the ones they
    may use, replacing any earlier list. Returns them."""
    mine = []
    for data in found:
        installation, _ = Installation.objects.update_or_create(
            installation_id=data["id"],
            defaults={
                "account_login": data["account"]["login"],
                "account_type": data["account"].get("type", ""),
            },
        )
        mine.append(installation)
    user.github_installations.set(mine)
    return mine
