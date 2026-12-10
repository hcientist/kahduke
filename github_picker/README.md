# github_picker

A reusable Django app that helps people choose a GitHub **repo, branch and
folder**, instead of typing `owner/name`, a branch and a path by hand. It
lives in KahDuke for now, imports nothing from the rest of KahDuke, and is
meant to move to its own package once it has settled.

It comes in three layers; use as many as you need.

| Layer | What it is | Who it's for |
| --- | --- | --- |
| `client` | GitHub calls (search repos, branches, folder tree with file counts), cached with ETags | anyone |
| `urls` | JSON endpoints over the client | headless sites: React, Vue, Svelte… |
| `forms` + static | the `<github-location-picker>` web component and a form field that renders it | Django templates, or any frontend |

## Install

```python
INSTALLED_APPS += ["github_picker"]

urlpatterns += [path("github-picker/", include("github_picker.urls"))]

GITHUB_PICKER = {
    # callable(request, full_name) -> token, or "" for anonymous calls.
    # full_name is None for searches. Anonymous calls get 60 an hour per
    # server IP from GitHub, so pass a token whenever you have one.
    "TOKEN": "myproject.github.token_for",
    # callable(request) -> [{"full_name", "private", "can_write", ...}]:
    # repos to offer before the user types (their own, an org's, ...).
    "REPOS": "myproject.github.repos_for",
    # callable(request) -> bool. Default: signed-in users only.
    "PERMISSION": "github_picker.conf.signed_in",
    "SEARCH": True,              # also search public repos as people type
    "CACHE_SECONDS": 60,         # answer repeats without asking GitHub
    "FILE_EXTENSIONS": [".md"],  # what the folder counts count
    "IGNORE_FILES": ["readme.md"],
    "USER_AGENT": "my-site",
}
```

Tokens never reach the browser: the endpoints call GitHub on the server.
Each answer is cached per token and revalidated with its ETag, and GitHub
doesn't count a `304 Not Modified` against the rate limit.

## Headless: the JSON endpoints

All are `GET`, and answer `{"error": "..."}` with a 4xx/502 status on failure.

- `repos/?q=text`: `{"repos": [repo, ...]}`. The `REPOS` matches come first
  (`"yours": true`), then GitHub search results. `owner/` lists an owner's
  repos; `owner/na` searches them; a pasted GitHub URL works too.
- `branches/?repo=owner/name`: `{"repo": repo, "default": "main", "branches": [...]}`,
  default branch first.
- `tree/?repo=owner/name&branch=`: `{"repo", "branch", "folders": [{"path", "count"}],
  "files": [...], "truncated"}`. The root folder is `""`; `count` includes
  subfolders; `branch` defaults to the repo's default.

A repo is `{"full_name", "private", "description", "default_branch",
"can_write", "yours"}`; `can_write` is `null` when GitHub didn't say.

## The web component

```html
<link rel="stylesheet" href="{% static 'github_picker/picker.css' %}">
<script src="{% static 'github_picker/picker.js' %}" defer></script>

<github-location-picker endpoint="{% url 'github_picker:repos' %}">
  <input name="repo" data-github-part="repo">
  <input name="branch" data-github-part="branch">
  <input name="path" data-github-part="path">
  <input type="checkbox" name="can_write" data-github-part="write">  <!-- optional -->
</github-location-picker>
```

It enhances the inputs inside it rather than replacing them, so the form
still submits plain fields and works without JS. It adds:

- a combobox on the repo input (ARIA 1.2 pattern: arrow keys, Enter, Escape);
- the repo's branches as suggestions on the branch input;
- a "Browse folders" button that walks the repo's folders, with breadcrumbs,
  file counts and a preview of the files in each;
- pasting a GitHub link (`github.com/o/r/tree/branch/folder`) into the repo
  box fills in all three;
- the `write` checkbox is disabled for repos `REPOS` didn't offer as
  writable.

It fires `github-location-change` (bubbling) with
`detail = {repo, branch, path, info}`. Custom elements work inside React,
Vue and Svelte too, so a framework app can use the element as is, or call
the endpoints and draw its own UI. Theme it with the `--ghp-*` custom
properties at the top of `picker.css`.

## The form field

```python
from github_picker.forms import GitHubLocationField

class LinkForm(forms.Form):
    where = GitHubLocationField()

form.cleaned_data["where"]  # GitHubLocation(repo="o/r", branch="", path="week1")
```

Include `{{ form.media }}` in the page. Blank `branch` means the default
branch; blank `path` means the whole repo. A pasted URL is split server-side
too.
