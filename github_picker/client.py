"""The GitHub REST calls the picker needs, over urllib.

Every response is cached with its ETag. A repeat within CACHE_SECONDS is
answered from the cache; after that the cached copy is revalidated with
If-None-Match, and GitHub doesn't count a 304 against the rate limit.
Cache keys include a hash of the token, so one user's private answers are
never served to another.

Every request goes through `_send`, so tests can patch one function.
"""

import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from django.core.cache import cache

from . import conf

API = "https://api.github.com"
TIMEOUT = 15
REPO_NAME = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")
GITHUB_URL = re.compile(
    r"^(?:https?://)?github\.com/([^/\s]+/[^/\s]+?)(?:\.git)?"
    r"(?:/tree/([^/\s]+)(?:/(\S*))?)?/?$"
)
# How long a cached answer is kept for revalidation.
ETAG_SECONDS = 24 * 60 * 60


class GitHubError(Exception):
    def __init__(self, message, status=None):
        self.status = status
        super().__init__(message)


def parse_url(text):
    """A pasted GitHub URL as (repo, branch, path), or None."""
    if match := GITHUB_URL.match(text.strip()):
        return match.group(1), match.group(2) or "", (match.group(3) or "").strip("/")
    return None


def _send(url, token="", etag=""):
    """GET `url`. Returns (status, etag, data); status 304 has no data."""
    request = urllib.request.Request(url)
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("X-GitHub-Api-Version", "2022-11-28")
    request.add_header("User-Agent", conf.get("USER_AGENT"))
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    if etag:
        request.add_header("If-None-Match", etag)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return (
                response.status,
                response.headers.get("ETag", ""),
                json.load(response),
            )
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return 304, etag, None
        try:
            detail = json.load(e).get("message", "")
        except ValueError:
            detail = ""
        raise GitHubError(_explain(e.code, detail), status=e.code) from e
    except urllib.error.URLError as e:
        raise GitHubError(f"Couldn't reach GitHub: {e.reason}") from e


def _explain(status, detail):
    hints = {
        401: "GitHub didn't accept the credentials.",
        403: "GitHub didn't allow that, or the rate limit ran out. Try again soon.",
        404: "GitHub says that doesn't exist, or it's private.",
        422: "GitHub couldn't make sense of that.",
    }
    message = hints.get(status, f"GitHub answered {status}.")
    return f"{message} ({detail})" if detail else message


def get(path, token=""):
    """GET an API path, through the cache."""
    url = f"{API}{path}"
    key = "github-picker:" + hashlib.sha256(f"{token}\n{url}".encode()).hexdigest()
    fresh = cache.get(f"{key}:fresh")
    if fresh is not None:
        return fresh
    etag, data = cache.get(key) or ("", None)
    status, etag, new = _send(url, token, etag if data is not None else "")
    if status != 304:
        data = new
    cache.set(key, (etag, data), ETAG_SECONDS)
    cache.set(f"{key}:fresh", data, conf.get("CACHE_SECONDS"))
    return data


def _q(text):
    return urllib.parse.quote(text, safe="")


def _repo(item):
    permissions = item.get("permissions") or {}
    return {
        "full_name": item["full_name"],
        "private": item.get("private", False),
        "description": item.get("description") or "",
        "default_branch": item.get("default_branch", ""),
        # Only known for an authenticated caller; None means "can't say".
        "can_write": permissions.get("push") if permissions else None,
    }


def search_repos(text, token="", limit=10):
    """Repos matching what someone has typed: "owner/" lists an owner's
    repos, "owner/na" searches that owner's, anything else searches names."""
    text = text.strip()
    owner, slash, name = text.partition("/")
    if slash and owner and not name:
        data = get(f"/users/{_q(owner)}/repos?sort=updated&per_page={limit}", token)
        return [_repo(r) for r in data]
    query = f"{name} in:name user:{owner}" if slash else f"{text} in:name"
    data = get(f"/search/repositories?q={_q(query)}&per_page={limit}", token)
    return [_repo(r) for r in data.get("items", [])]


def repo(full_name, token=""):
    return _repo(get(f"/repos/{full_name}", token))


def branches(full_name, token=""):
    """Branch names, the first 300."""
    names = []
    for page in (1, 2, 3):
        data = get(f"/repos/{full_name}/branches?per_page=100&page={page}", token)
        names += [b["name"] for b in data]
        if len(data) < 100:
            break
    return names


def tree(full_name, branch, token=""):
    """Every folder on `branch`, each with how many matching files it holds
    (counting subfolders), and the matching files themselves.

    Returns {"folders": [{"path", "count"}], "files": [path], "truncated"}.
    The root folder is "". GitHub truncates the trees of very big repos;
    then the counts cover only what it sent.
    """
    data = get(f"/repos/{full_name}/git/trees/{_q(branch)}?recursive=1", token)
    extensions = tuple(e.lower() for e in conf.get("FILE_EXTENSIONS"))
    ignored = {f.lower() for f in conf.get("IGNORE_FILES")}
    counts = {"": 0}
    files = []
    for item in data.get("tree", []):
        path = item["path"]
        if item["type"] == "tree":
            counts.setdefault(path, 0)
            continue
        name = path.rsplit("/", 1)[-1].lower()
        if item["type"] != "blob" or not name.endswith(extensions) or name in ignored:
            continue
        files.append(path)
        parts = path.split("/")[:-1]
        for depth in range(len(parts) + 1):
            folder = "/".join(parts[:depth])
            counts[folder] = counts.get(folder, 0) + 1
    return {
        "folders": [{"path": p, "count": counts[p]} for p in sorted(counts)],
        "files": sorted(files),
        "truncated": bool(data.get("truncated")),
    }
