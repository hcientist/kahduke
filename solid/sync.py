"""Moving kwizzes between KahDuke and a Solid pod."""

from urllib.parse import quote

from django.db import transaction
from django.utils import timezone

from kwizzes import markdown
from kwizzes.editing import save_kwiz
from kwizzes.models import Kwiz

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
    kwiz = save_kwiz(Kwiz(owner=account.user), markdown.parse(text), account.user)
    return PodFile.objects.create(
        kwiz=kwiz, owner=account.user, url=url, etag=etag, synced_at=timezone.now()
    ).kwiz


@transaction.atomic
def pull(account, link):
    text, etag = oidc.read(account.key, account.token(), link.url)
    data = markdown.match_existing(link.kwiz, markdown.parse(text))
    save_kwiz(link.kwiz, data, account.user)
    link.etag = etag
    link.synced_at = timezone.now()
    link.save(update_fields=["etag", "synced_at"])
    return link.kwiz


def push(account, link):
    link.etag = oidc.write(
        account.key, account.token(), link.url, markdown.render(link.kwiz), link.etag
    )
    link.synced_at = timezone.now()
    link.save(update_fields=["etag", "synced_at"])
    return link


def push_new(account, kwiz, file_name=""):
    name = file_name.strip().replace("/", "-") or markdown.filename(kwiz)
    if not name.lower().endswith(".md"):
        name += ".md"
    url = account.folder + quote(name)
    etag = oidc.write(
        account.key, account.token(), url, markdown.render(kwiz), create=True
    )
    return PodFile.objects.create(
        kwiz=kwiz, owner=account.user, url=url, etag=etag, synced_at=timezone.now()
    )
