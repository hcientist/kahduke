"""Settings, read from `settings.GITHUB_PICKER` (a dict) over these defaults.

    GITHUB_PICKER = {
        # callable(request, full_name) -> token string, "" for anonymous.
        # full_name is None when searching. Called for every GitHub call.
        "TOKEN": "myproject.github.token_for",
        # callable(request) -> iterable of dicts with full_name, and
        # optionally private, can_write, description: the repos to offer
        # before the user types anything.
        "REPOS": "myproject.github.repos_for",
        # callable(request) -> bool: who may use the endpoints at all.
        "PERMISSION": "github_picker.conf.signed_in",
        "SEARCH": True,  # also search GitHub's public repos as people type
        "CACHE_SECONDS": 60,  # serve repeats from the cache without asking
        "FILE_EXTENSIONS": [".md"],  # the files the folder counts include
        "IGNORE_FILES": ["readme.md"],
        "USER_AGENT": "django-github-picker",
    }

Callables may be given as dotted paths.
"""

from django.conf import settings
from django.utils.module_loading import import_string


def signed_in(request):
    return request.user.is_authenticated


DEFAULTS = {
    "TOKEN": None,
    "REPOS": None,
    "PERMISSION": signed_in,
    "SEARCH": True,
    "CACHE_SECONDS": 60,
    "FILE_EXTENSIONS": [".md"],
    "IGNORE_FILES": ["readme.md"],
    "USER_AGENT": "django-github-picker",
}
CALLABLES = {"TOKEN", "REPOS", "PERMISSION"}


def get(name):
    value = {**DEFAULTS, **getattr(settings, "GITHUB_PICKER", {})}[name]
    if name in CALLABLES and isinstance(value, str):
        value = import_string(value)
    return value


def token(request, full_name=None):
    provider = get("TOKEN")
    return (provider(request, full_name) if provider else "") or ""
