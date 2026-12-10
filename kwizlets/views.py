from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from kwizzes.access import (
    KWIZ_TOKENS,
    KWIZLET_TOKENS,
    can_edit_kwizlet,
    can_view_kwizlet,
    remember_token,
    session_tokens,
)

from . import markdown as kwizlet_markdown
from .forms import KwizletForm, card_formset
from .models import Card, Kwizlet, parse_cards

MODES = {
    "cards": "Flashcards",
    "test": "Test",
    "match": "Match",
}


def _viewable(request, pk):
    kwizlet = get_object_or_404(Kwizlet.objects.select_related("owner"), pk=pk)
    if not can_view_kwizlet(request, kwizlet):
        raise Http404
    return kwizlet


def _editable(request, pk):
    kwizlet = get_object_or_404(Kwizlet, pk=pk)
    if not can_edit_kwizlet(request, kwizlet):
        raise Http404
    return kwizlet


def index(request):
    """Your kwizlets (by account or by this browser), then public ones."""
    mine_q = Q(edit_token__in=session_tokens(request.session, KWIZLET_TOKENS))
    if request.user.is_authenticated:
        mine_q |= Q(owner=request.user)
    with_counts = Kwizlet.objects.annotate(card_count=Count("cards"))
    mine = with_counts.filter(mine_q)
    q = request.GET.get("q", "").strip()
    public = (
        with_counts.filter(visibility=Kwizlet.Visibility.PUBLIC)
        .exclude(pk__in=mine.values("pk"))
        .select_related("owner")
    )
    if q:
        public = public.filter(Q(title__icontains=q) | Q(description__icontains=q))
    return render(
        request,
        "kwizlets/index.html",
        {"mine": mine, "public": public[:50], "q": q},
    )


def edit(request, pk=None):
    kwizlet = _editable(request, pk) if pk else Kwizlet()
    FormSet = card_formset(extra=0 if pk else 3)
    form = KwizletForm(request.POST or None, instance=kwizlet)
    formset = FormSet(request.POST or None, instance=kwizlet, prefix="cards")
    if request.method == "POST" and form.is_valid() and formset.is_valid():
        pasted = parse_cards(form.cleaned_data["paste"])
        if form.cleaned_data["paste"].strip() and not pasted:
            form.add_error(
                "paste",
                "No cards found. Put each card on its own line, with a tab, "
                "dash or colon between the term and the definition.",
            )
        else:
            with transaction.atomic():
                kwizlet = form.save(commit=False)
                if kwizlet.owner_id is None and request.user.is_authenticated:
                    kwizlet.owner = request.user
                kwizlet.save()
                # Positions follow the rows' order on the page.
                position = 0
                for row in formset.forms:
                    if row.instance.pk is None and not row.has_changed():
                        continue  # a blank row nobody filled in
                    if row.cleaned_data.get("DELETE"):
                        if row.instance.pk:
                            row.instance.delete()
                        continue
                    card = row.save(commit=False)
                    card.kwizlet = kwizlet
                    card.position = position
                    card.save()
                    position += 1
                Card.objects.bulk_create(
                    Card(kwizlet=kwizlet, position=position + i, term=t, definition=d)
                    for i, (t, d) in enumerate(pasted)
                )
            remember_token(request.session, KWIZLET_TOKENS, kwizlet.edit_token)
            if pasted:
                messages.success(
                    request,
                    f"Added {len(pasted)} card{'' if len(pasted) == 1 else 's'} "
                    "from the pasted text.",
                )
                return redirect("kwizlets:edit", pk=kwizlet.pk)
            messages.success(request, "Saved.")
            return redirect("kwizlets:detail", pk=kwizlet.pk)
    return render(
        request,
        "kwizlets/edit.html",
        {
            "kwizlet": kwizlet if kwizlet.pk else None,
            "form": form,
            "formset": formset,
        },
    )


def edit_by_token(request, token):
    kwizlet = get_object_or_404(Kwizlet, edit_token=token)
    remember_token(request.session, KWIZLET_TOKENS, kwizlet.edit_token)
    return redirect("kwizlets:edit", pk=kwizlet.pk)


def detail(request, pk):
    kwizlet = _viewable(request, pk)
    return render(
        request,
        "kwizlets/detail.html",
        {
            "kwizlet": kwizlet,
            "cards": kwizlet.ordered_cards(),
            "can_edit": can_edit_kwizlet(request, kwizlet),
            "modes": MODES,
            "edit_link": request.build_absolute_uri(
                reverse("kwizlets:edit_by_token", args=[kwizlet.edit_token])
            ),
        },
    )


def study(request, pk, mode):
    if mode not in MODES:
        raise Http404
    kwizlet = _viewable(request, pk)
    return render(
        request,
        "kwizlets/study.html",
        {
            "kwizlet": kwizlet,
            "mode": mode,
            "mode_name": MODES[mode],
            "modes": MODES,
            "cards": kwizlet.as_json(),
        },
    )


def export_markdown(request, pk):
    kwizlet = _viewable(request, pk)
    response = HttpResponse(
        kwizlet_markdown.render(kwizlet), content_type="text/markdown; charset=utf-8"
    )
    if "download" in request.GET:
        name = kwizlet_markdown.filename(kwizlet)
        response["Content-Disposition"] = f'attachment; filename="{name}"'
    return response


@require_POST
def copy(request, pk):
    kwizlet = _viewable(request, pk)
    owner = request.user if request.user.is_authenticated else None
    new = kwizlet.copy(owner=owner)
    remember_token(request.session, KWIZLET_TOKENS, new.edit_token)
    messages.success(
        request, f"Copied “{kwizlet.title}”. This copy is yours to change."
    )
    return redirect("kwizlets:edit", pk=new.pk)


@require_POST
def to_kwiz(request, pk):
    kwizlet = _viewable(request, pk)
    if kwizlet.cards.count() < 2:
        messages.error(request, "A kwiz needs at least two cards to make choices from.")
        return redirect(kwizlet)
    owner = request.user if request.user.is_authenticated else None
    prompt_with = "term" if request.POST.get("ask") == "term" else "definition"
    kwiz = kwizlet.to_kwiz(owner=owner, prompt_with=prompt_with)
    remember_token(request.session, KWIZ_TOKENS, kwiz.edit_token)
    messages.success(
        request,
        f"Made a kwiz from “{kwizlet.title}”: one kwestion per card. "
        "Check it over, then host it.",
    )
    return redirect("kwizzes:edit", pk=kwiz.pk)


@require_POST
def delete(request, pk):
    kwizlet = _editable(request, pk)
    title = kwizlet.title
    kwizlet.delete()
    messages.success(request, f"Deleted “{title}”.")
    return redirect("kwizlets:index")
