from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from kwizlets.documents import DocumentField
from kwizlets.models import Kwizlet
from kwizzes.markdown import MarkdownError
from kwizzes.models import Kwiz

from . import oidc, sync
from .models import PodFile, SolidAccount


class PushNewForm(forms.Form):
    kwiz = DocumentField()
    file_name = forms.CharField(
        required=False,
        max_length=200,
        label="File name",
        help_text="Leave blank to name it after the title.",
    )

    def __init__(self, *args, kwizzes, kwizlets=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["kwiz"].offer(kwizzes, kwizlets)


def _account(request):
    account = SolidAccount.objects.filter(user=request.user).first()
    if account is None:
        messages.error(request, "Connect your Solid pod first.")
    return account


def _link(request, pk):
    return get_object_or_404(
        PodFile.objects.select_related("kwiz", "kwizlet"),
        Q(kwiz__owner=request.user) | Q(kwizlet__owner=request.user),
        pk=pk,
        owner=request.user,
    )


def _unlinked_kwizzes(user):
    return Kwiz.objects.filter(owner=user, pod_file__isnull=True)


def _unlinked_kwizlets(user):
    return Kwizlet.objects.filter(owner=user, pod_file__isnull=True)


def _report(request, error, name=""):
    where = f"{name}: " if name else ""
    if isinstance(error, MarkdownError):
        messages.error(request, f"{where}that file isn't a valid kwiz or kwizlet.")
        for problem in error.errors[:8]:
            messages.error(request, problem)
    else:
        messages.error(request, f"{where}{error}")


@login_required
def home(request):
    account = SolidAccount.objects.filter(user=request.user).first()
    links = {f.url: f for f in request.user.pod_files.select_related("kwiz", "kwizlet")}
    rows, error = [], ""
    if account:
        try:
            files = sync.list_files(account)
        except oidc.SolidError as e:
            error, files = str(e), []
        rows = [
            {"url": url, "name": name, "link": links.get(url)} for url, name, _ in files
        ]
    return render(
        request,
        "solid/pod.html",
        {
            "account": account,
            "rows": rows,
            "error": error,
            "push_form": PushNewForm(
                kwizzes=_unlinked_kwizzes(request.user),
                kwizlets=_unlinked_kwizlets(request.user),
            ),
        },
    )


@login_required
@require_POST
def import_file(request):
    account = _account(request)
    if account is None:
        return redirect("pod:home")
    url = request.POST.get("url", "")
    if request.user.pod_files.filter(url=url).exists():
        messages.info(request, "That file is already in KahDuke.")
        return redirect("pod:home")
    try:
        kwiz = sync.import_file(account, url)
    except (oidc.SolidError, MarkdownError) as e:
        _report(request, e, url.rsplit("/", 1)[-1])
        return redirect("pod:home")
    messages.success(request, f"Imported “{kwiz.title}” from your pod.")
    return redirect(kwiz)


@login_required
@require_POST
def push_new(request):
    account = _account(request)
    if account is None:
        return redirect("pod:home")
    form = PushNewForm(
        request.POST,
        kwizzes=_unlinked_kwizzes(request.user),
        kwizlets=_unlinked_kwizlets(request.user),
    )
    if not form.is_valid():
        messages.error(
            request, "Pick one of your kwizzes or kwizlets that isn't in your pod yet."
        )
        return redirect("pod:home")
    kwiz = form.cleaned_data["kwiz"]
    try:
        link = sync.push_new(account, kwiz, form.cleaned_data["file_name"])
    except oidc.SolidError as e:
        if e.status == 412:
            e = oidc.SolidError(
                "There's already a file with that name in your pod's kahduke folder."
            )
        _report(request, e)
        return redirect("pod:home")
    messages.success(request, f"Saved “{kwiz.title}” to your pod as {link.name}.")
    return redirect(kwiz)


@login_required
@require_POST
def pull(request, pk):
    link = _link(request, pk)
    if account := _account(request):
        try:
            sync.pull(account, link)
        except (oidc.SolidError, MarkdownError) as e:
            _report(request, e, link.name)
        else:
            messages.success(
                request, f"Updated “{link.document.title}” from {link.name}."
            )
    return redirect(link.document)


@login_required
@require_POST
def push(request, pk):
    link = _link(request, pk)
    if account := _account(request):
        try:
            sync.push(account, link)
        except oidc.SolidError as e:
            _report(request, e, link.name)
        else:
            messages.success(request, f"Saved “{link.document.title}” to {link.name}.")
    return redirect(link.document)


@login_required
@require_POST
def unlink(request, pk):
    link = _link(request, pk)
    link.delete()
    messages.success(
        request,
        f"“{link.document.title}” is no longer linked to your pod. The file stays.",
    )
    return redirect(link.document)


@login_required
@require_POST
def disconnect(request):
    SolidAccount.objects.filter(user=request.user).delete()
    messages.success(
        request,
        "KahDuke forgot its access to your pod. Your kwizzes and pod files stay "
        "as they are. To stop it for good, also remove KahDuke in your pod "
        "provider's account settings.",
    )
    return redirect("pod:home")
