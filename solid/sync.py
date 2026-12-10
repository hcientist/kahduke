"""Moving kwizzes and kwizlets between KahDuke and a Solid pod."""

from urllib.parse import quote

from django.db import transaction
from django.utils import timezone

from kwizlets import documents

from . import oidc
from .models import PodFile


def list_files(account):
    return oidc.list_markdown(account.key, account.token(), account.folder)


def _in_folder(account, url):
    if not url.startswith(account.folder) or not url.lower().endswith(".md"):
        raise oidc.SolidError("KahDuke only opens .md files in its pod folder.")
    return url


@transaction.atomic
def import_file(account, url):
    _in_folder(account, url)
    text, etag = oidc.read(account.key, account.token(), url)
    document = documents.create(text, account.user)
    PodFile.objects.create(
        owner=account.user,
        url=url,
        etag=etag,
        synced_at=timezone.now(),
        **documents.link_kwargs(document),
    )
    return document


@transaction.atomic
def pull(account, link):
    text, etag = oidc.read(account.key, account.token(), link.url)
    documents.update(link.document, text, account.user)
    link.etag = etag
    link.synced_at = timezone.now()
    link.save(update_fields=["etag", "synced_at"])
    return link.document


def push(account, link):
    link.etag = oidc.write(
        account.key,
        account.token(),
        link.url,
        documents.render(link.document),
        link.etag,
    )
    link.synced_at = timezone.now()
    link.save(update_fields=["etag", "synced_at"])
    return link


def push_new(account, document, file_name=""):
    name = file_name.strip().replace("/", "-") or documents.filename(document)
    if not name.lower().endswith(".md"):
        name += ".md"
    url = account.folder + quote(name)
    etag = oidc.write(
        account.key, account.token(), url, documents.render(document), create=True
    )
    return PodFile.objects.create(
        owner=account.user,
        url=url,
        etag=etag,
        synced_at=timezone.now(),
        **documents.link_kwargs(document),
    )
