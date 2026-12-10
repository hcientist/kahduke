"""A form field for a repo, branch and folder, rendered as the picker.

    class LinkForm(forms.Form):
        location = GitHubLocationField()

`cleaned_data["location"]` is a GitHubLocation. Pasting a GitHub URL into
the repo box fills in the branch and folder too, with or without JS.

A form with its own three fields can use the picker without this field:
wrap them in <github-location-picker endpoint="..."> and mark the inputs
with data-github-part="repo" / "branch" / "path" (and optionally "write"
on a "may commit" checkbox). See README.md.
"""

from dataclasses import dataclass

from django import forms
from django.urls import reverse_lazy

from .client import REPO_NAME, parse_url

PARTS = (("repo", "Repo"), ("branch", "Branch"), ("path", "Folder"))


@dataclass(frozen=True)
class GitHubLocation:
    repo: str
    branch: str = ""  # "" is the repo's default branch
    path: str = ""  # "" is the whole repo

    def __str__(self):
        where = f"{self.repo}@{self.branch}" if self.branch else self.repo
        return f"{where}/{self.path}" if self.path else where


class GitHubLocationWidget(forms.MultiWidget):
    template_name = "github_picker/widget.html"

    def __init__(self, attrs=None, endpoint=None):
        # Where the JSON views live; the app's own URLs by default.
        self.endpoint = endpoint or reverse_lazy("github_picker:repos")
        placeholders = {
            "repo": "owner/name, or paste a GitHub link",
            "branch": "the default branch",
            "path": "the whole repo",
        }
        widgets = [
            forms.TextInput(
                attrs={
                    "data-github-part": part,
                    "placeholder": placeholders[part],
                    "autocomplete": "off",
                    "spellcheck": "false",
                }
            )
            for part, _ in PARTS
        ]
        super().__init__(widgets, attrs)

    def decompress(self, value):
        if isinstance(value, GitHubLocation):
            return [value.repo, value.branch, value.path]
        return ["", "", ""]

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        context["widget"]["endpoint"] = str(self.endpoint)
        for sub, (_, label) in zip(context["widget"]["subwidgets"], PARTS, strict=True):
            sub["label"] = label
        return context

    class Media:
        js = ["github_picker/picker.js"]
        css = {"all": ["github_picker/picker.css"]}


class GitHubLocationField(forms.MultiValueField):
    widget = GitHubLocationWidget

    def __init__(self, **kwargs):
        fields = (
            forms.CharField(max_length=200),
            forms.CharField(max_length=255, required=False),
            forms.CharField(max_length=500, required=False),
        )
        super().__init__(fields, require_all_fields=False, **kwargs)

    def compress(self, values):
        if not values or not values[0]:
            return None
        repo, branch, path = (list(values) + ["", ""])[:3]
        repo = repo.strip()
        if parsed := parse_url(repo):
            repo = parsed[0]
            branch = branch or parsed[1]
            path = path or parsed[2]
        if not REPO_NAME.match(repo):
            raise forms.ValidationError("Use owner/name, like octocat/hello-world.")
        path = "/".join(p for p in (path or "").strip().split("/") if p)
        if any(p in (".", "..") for p in path.split("/")):
            raise forms.ValidationError("That folder isn't a plain path.")
        return GitHubLocation(repo, (branch or "").strip(), path)
