"""JSON endpoints over `client`, for the web component or any frontend.

    GET repos/?q=text           {"repos": [repo, ...]}
    GET branches/?repo=o/n      {"repo": repo, "default": "main", "branches": [...]}
    GET tree/?repo=o/n&branch=  {"repo": "o/n", "branch": "main",
                                 "folders": [{"path", "count"}], "files": [...],
                                 "truncated": false}

A repo is {"full_name", "private", "description", "default_branch",
"can_write", "yours"}. `yours` marks the repos the project's REPOS setting
offers; `can_write` is true, false, or null when unknown.

Errors are {"error": message} with a 4xx or 502 status.
"""

from functools import wraps

from django.http import JsonResponse
from django.views.decorators.http import require_GET

from . import client, conf

MAX_QUERY = 100


def _endpoint(view):
    @require_GET
    @wraps(view)
    def wrapper(request):
        if not conf.get("PERMISSION")(request):
            return JsonResponse({"error": "Sign in to browse GitHub."}, status=403)
        try:
            return JsonResponse(view(request))
        except ValueError as e:
            return JsonResponse({"error": str(e)}, status=400)
        except client.GitHubError as e:
            status = e.status if e.status in (403, 404, 422) else 502
            return JsonResponse({"error": str(e)}, status=status)

    return wrapper


def _repo_param(request):
    name = request.GET.get("repo", "").strip()
    if parsed := client.parse_url(name):
        name = parsed[0]
    if not client.REPO_NAME.match(name):
        raise ValueError("Use owner/name, like octocat/hello-world.")
    return name


def _yours(request):
    provider = conf.get("REPOS")
    if provider is None:
        return []
    repos = []
    for item in provider(request):
        repos.append(
            {
                "full_name": item["full_name"],
                "private": item.get("private", False),
                "description": item.get("description", ""),
                "default_branch": item.get("default_branch", ""),
                "can_write": item.get("can_write"),
                "yours": True,
            }
        )
    return repos


@_endpoint
def repos(request):
    text = request.GET.get("q", "").strip()[:MAX_QUERY]
    if parsed := client.parse_url(text):
        text = parsed[0]
    needle = text.lower()
    found = [r for r in _yours(request) if needle in r["full_name"].lower()][:20]
    seen = {r["full_name"].lower() for r in found}
    if conf.get("SEARCH") and len(text) >= 2:
        for item in client.search_repos(text, conf.token(request)):
            if item["full_name"].lower() not in seen:
                seen.add(item["full_name"].lower())
                found.append(item | {"yours": False})
    return {"repos": found}


@_endpoint
def branches(request):
    name = _repo_param(request)
    token = conf.token(request, name)
    info = client.repo(name, token)
    names = client.branches(name, token)
    default = info["default_branch"]
    # The default branch first, then the rest as GitHub lists them.
    names = [default] + [n for n in names if n != default] if default else names
    yours = any(r["full_name"].lower() == name.lower() for r in _yours(request))
    return {"repo": info | {"yours": yours}, "default": default, "branches": names}


@_endpoint
def tree(request):
    name = _repo_param(request)
    token = conf.token(request, name)
    branch = request.GET.get("branch", "").strip()
    if not branch:
        branch = client.repo(name, token)["default_branch"]
    return {"repo": name, "branch": branch} | client.tree(name, branch, token)
