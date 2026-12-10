import secrets

from allauth.socialaccount.models import SocialAccount
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from kwizlets.documents import DocumentField
from kwizlets.models import Kwizlet
from kwizzes.markdown import MarkdownError
from kwizzes.models import Kwiz

from . import google, sync
from .models import DriveAccount, DriveFile

OAUTH_STATE = "google_drive_oauth_state"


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


def _enabled():
    if not google.enabled():
        raise Http404


def _account(request):
    account = DriveAccount.objects.filter(user=request.user).first()
    if account is None:
        messages.error(request, "Connect Google Drive first.")
    return account


def _link(request, pk):
    return get_object_or_404(
        DriveFile.objects.select_related("kwiz", "kwizlet"),
        Q(kwiz__owner=request.user) | Q(kwizlet__owner=request.user),
        pk=pk,
        owner=request.user,
    )


def _unlinked_kwizzes(user):
    return Kwiz.objects.filter(owner=user, drive_file__isnull=True)


def _unlinked_kwizlets(user):
    return Kwizlet.objects.filter(owner=user, drive_file__isnull=True)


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
    _enabled()
    account = DriveAccount.objects.filter(user=request.user).first()
    links = {
        f.file_id: f for f in request.user.drive_files.select_related("kwiz", "kwizlet")
    }
    files, error = [], ""
    if account:
        try:
            files = google.markdown_files(
                account.token(), include_docs=not account.can_read_all
            )
        except google.DriveError as e:
            error = str(e)
    rows = [
        {
            "meta": f,
            "link": links.get(f["id"]),
            "changed": f["id"] in links
            and links[f["id"]].version != str(f.get("version", "")),
        }
        for f in files
    ]
    return render(
        request,
        "drive/home.html",
        {
            "account": account,
            "rows": rows,
            "error": error,
            "picker": google.picker_enabled() and account and account.can_pick_files,
            "push_form": PushNewForm(
                kwizzes=_unlinked_kwizzes(request.user),
                kwizlets=_unlinked_kwizlets(request.user),
            ),
        },
    )


@login_required
def connect(request):
    """Ask Google for Drive access: ?access=files (default) or ?access=read."""
    _enabled()
    access = request.GET.get("access", "files")
    if access not in google.ACCESS_SCOPES:
        raise Http404
    state = secrets.token_urlsafe(24)
    request.session[OAUTH_STATE] = state
    hint = ""
    if account := DriveAccount.objects.filter(user=request.user).first():
        hint = account.email
    elif google_login := SocialAccount.objects.filter(
        user=request.user, provider="google"
    ).first():
        hint = google_login.extra_data.get("email", "")
    redirect_uri = request.build_absolute_uri(reverse("drive:callback"))
    return redirect(google.authorize_url(state, redirect_uri, access, hint))


@login_required
def callback(request):
    _enabled()
    expected = request.session.pop(OAUTH_STATE, None)
    state = request.GET.get("state", "")
    code = request.GET.get("code", "")
    if request.GET.get("error"):
        messages.warning(request, "Google Drive wasn't connected.")
        return redirect("drive:home")
    if not code or not expected or not secrets.compare_digest(state, expected):
        messages.error(request, "That Google sign-in didn't come from here. Try again.")
        return redirect("drive:home")
    try:
        tokens = google.exchange_code(
            code, request.build_absolute_uri(reverse("drive:callback"))
        )
    except google.DriveError as e:
        messages.error(request, str(e))
        return redirect("drive:home")
    account = DriveAccount.objects.filter(user=request.user).first()
    if account and account.google_id and account.google_id != tokens["sub"]:
        # A different Google account: start over rather than mix the two.
        google.revoke(google.unseal(account.refresh_token))
        account.delete()
        account = None
    account = account or DriveAccount(user=request.user)
    account.remember(tokens)
    if not (account.can_pick_files or account.can_read_all):
        messages.error(
            request,
            "Google didn't grant Drive access. Tick the Drive box on Google's "
            "consent screen.",
        )
        return redirect("drive:home")
    account.save()
    messages.success(request, f"Connected Google Drive for {account.email}.")
    return redirect("drive:home")


@login_required
@never_cache
def picker_token(request):
    """What Google's file picker needs, fetched only when it opens."""
    _enabled()
    account = DriveAccount.objects.filter(user=request.user).first()
    if not (google.picker_enabled() and account and account.can_pick_files):
        raise Http404
    try:
        token = account.token()
    except google.DriveError as e:
        return JsonResponse({"error": str(e)}, status=400)
    conf = google.conf()
    return JsonResponse(
        {"token": token, "api_key": conf["API_KEY"], "app_id": conf["APP_ID"]}
    )


@login_required
@require_POST
def import_files(request):
    _enabled()
    account = _account(request)
    if account is None:
        return redirect("drive:home")
    file_ids = [f for f in request.POST.getlist("file_id") if f][:20]
    taken = set(
        request.user.drive_files.filter(file_id__in=file_ids).values_list(
            "file_id", flat=True
        )
    )
    imported = []
    for file_id in file_ids:
        if file_id in taken:
            messages.info(request, "One of those files is already in KahDuke.")
            continue
        try:
            imported.append(sync.import_file(account, file_id))
        except (google.DriveError, MarkdownError) as e:
            _report(request, e)
    if len(imported) == 1:
        messages.success(request, f"Imported “{imported[0].title}” from Drive.")
        return redirect(imported[0])
    if imported:
        titles = ", ".join(f"“{k.title}”" for k in imported)
        messages.success(request, f"Imported {titles} from Drive.")
    return redirect("drive:home")


@login_required
@require_POST
def push_new(request):
    _enabled()
    account = _account(request)
    if account is None:
        return redirect("drive:home")
    form = PushNewForm(
        request.POST,
        kwizzes=_unlinked_kwizzes(request.user),
        kwizlets=_unlinked_kwizlets(request.user),
    )
    if not form.is_valid():
        messages.error(
            request, "Pick one of your kwizzes or kwizlets that isn't in Drive yet."
        )
        return redirect("drive:home")
    kwiz = form.cleaned_data["kwiz"]
    try:
        link = sync.push_new(account, kwiz, form.cleaned_data["file_name"])
    except google.DriveError as e:
        _report(request, e)
        return redirect("drive:home")
    messages.success(request, f"Saved “{kwiz.title}” to Drive as {link.name}.")
    return redirect(kwiz)


@login_required
@require_POST
def pull(request, pk):
    _enabled()
    link = _link(request, pk)
    account = _account(request)
    if account:
        try:
            sync.pull(account, link)
        except (google.DriveError, MarkdownError) as e:
            _report(request, e, link.name)
        else:
            messages.success(
                request, f"Updated “{link.document.title}” from {link.name}."
            )
    return redirect(link.document)


@login_required
@require_POST
def push(request, pk):
    _enabled()
    link = _link(request, pk)
    account = _account(request)
    if account:
        try:
            sync.push(account, link)
        except google.DriveError as e:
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
        f"“{link.document.title}” is no longer linked to Drive. The file stays.",
    )
    return redirect(link.document)


@login_required
@require_POST
def disconnect(request):
    account = DriveAccount.objects.filter(user=request.user).first()
    if account:
        google.revoke(google.unseal(account.refresh_token))
        account.delete()
        messages.success(
            request,
            "Disconnected Google Drive. Your kwizzes and Drive files stay as they are.",
        )
    return redirect("drive:home")
