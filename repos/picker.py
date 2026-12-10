"""KahDuke's hooks for the github_picker app (see settings.GITHUB_PICKER).

The picker calls GitHub with an installation token when it can: one scoped
to the repo, if the user's app installation covers its owner, otherwise any
of the user's installations (it can still read public repos, with the app's
rate limit instead of the 60 calls an hour GitHub allows anonymous callers).
"""

from django.core.cache import cache

from . import github

# The picker asks for these on every keystroke.
REPOS_SECONDS = 60


def _installations(request):
    if not request.user.is_authenticated or not github.app_enabled():
        return []
    return list(request.user.github_installations.all())


def token_for(request, full_name=None):
    installations = _installations(request)
    if not installations:
        return ""
    if full_name:
        owner, name = full_name.split("/", 1)
        for installation in installations:
            if installation.account_login.lower() == owner.lower():
                try:
                    return github.installation_token(installation.installation_id, name)
                except github.GitHubError:
                    break  # not in the installation's repos: read it as public
    return github.installation_token(installations[0].installation_id)


def repos_for(request):
    """Every repo the user's installations cover; the app can commit to all
    of them, if the user ticks the box."""
    repos = []
    for installation in _installations(request):
        key = f"picker-repos:{installation.installation_id}"
        names = cache.get(key)
        if names is None:
            try:
                names = github.installation_repos(installation.installation_id)
            except github.GitHubError:
                continue
            cache.set(key, names, REPOS_SECONDS)
        repos += [{"full_name": n, "can_write": True} for n in names]
    return repos
