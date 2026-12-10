from urllib.parse import urlencode

import segno
from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from kwizzes.access import (
    HOST_TOKENS,
    PLAYER_TOKENS,
    can_edit_kwiz,
    can_host_game,
    player_for,
    remember_token,
)
from kwizzes.models import Kwiz

from .consumers import broadcast_update
from .forms import JoinForm
from .models import GameSession, Player


def _live_game(shortcode):
    game = GameSession.objects.active().filter(shortcode=shortcode).first()
    return game or get_object_or_404(GameSession, shortcode=shortcode)


@require_POST
def host(request, kwiz_id):
    """Start a new game of a kwiz. Anyone may host a public kwiz."""
    kwiz = get_object_or_404(Kwiz, pk=kwiz_id)
    if not (kwiz.is_public or can_edit_kwiz(request, kwiz)):
        raise Http404
    if errors := kwiz.playability_errors():
        for error in errors:
            messages.error(request, error)
        return redirect(kwiz)
    host_user = request.user if request.user.is_authenticated else None
    mode = (
        GameSession.Mode.CHALLENGE
        if request.POST.get("mode") == "challenge"
        else GameSession.Mode.LIVE
    )
    game = GameSession.start_for(kwiz, host_user=host_user, mode=mode)
    remember_token(request.session, HOST_TOKENS, game.host_token)
    return redirect("games:host", shortcode=game.shortcode)


def host_screen(request, shortcode):
    game = _live_game(shortcode)
    if not can_host_game(request, game):
        raise Http404
    join_url = request.build_absolute_uri(reverse("join"))
    share_url = f"{join_url}?{urlencode({'code': game.shortcode})}"
    # Dark on white with a quiet zone, which every phone camera reads.
    join_qr = segno.make(share_url, error="m").svg_inline(
        border=2, dark="#2f005b", light="#ffffff", omitsize=True
    )
    return render(
        request,
        "games/host.html",
        {
            "game": game,
            "join_url": join_url,
            "share_url": share_url,
            "mode": game.mode,
            "join_qr": join_qr,
        },
    )


def facilitator_screen(request, shortcode):
    """The host's private screen: live counts, the right answers and the
    controls, for a laptop or phone that isn't on the projector. It opens
    only where the host screen does (the same browser, or the host's
    account), so the link is safe to show on the projector."""
    game = _live_game(shortcode)
    if not can_host_game(request, game) or game.is_challenge:
        raise Http404
    return render(request, "games/facilitate.html", {"game": game})


def join(request):
    form = JoinForm(
        request.POST or None, initial={"shortcode": request.GET.get("code", "")}
    )
    valid = request.method == "POST" and form.is_valid()
    game = getattr(form, "game", None)
    if request.method == "POST" and game is not None and game.is_challenge:
        # One attempt per challenge: coming back resumes it.
        existing = player_for(request, game)
        if existing is None and request.user.is_authenticated:
            existing = game.players.filter(user=request.user).first()
        if existing is not None:
            remember_token(request.session, PLAYER_TOKENS, existing.session_token)
            messages.info(request, f"You're already in this challenge as {existing}.")
            return redirect("games:play", shortcode=game.shortcode)
    if valid:
        player = Player(
            game_session=game,
            nickname=form.cleaned_data["nickname"],
            user=request.user if request.user.is_authenticated else None,
        )
        if game.is_challenge:
            player.shuffle(game.kwiz)
        player.save()
        remember_token(request.session, PLAYER_TOKENS, player.session_token)
        broadcast_update(game.pk)
        return redirect("games:play", shortcode=game.shortcode)
    context = {"form": form}
    code = request.GET.get("code", "").strip()
    if request.method == "GET" and code:
        # A shared invite link (/play/?code=123456): its link preview names
        # the kwiz, and the name box gets the focus since the code is filled.
        invite = GameSession.objects.active().filter(shortcode=code).first()
        if invite:
            form.fields["nickname"].widget.attrs["autofocus"] = True
            context |= {
                "invite": invite,
                "invite_title": (
                    f"Take the “{invite.kwiz.title}” challenge on KahDuke"
                    if invite.is_challenge
                    else f"Join “{invite.kwiz.title}” on KahDuke"
                ),
                "invite_description": (
                    f"Game code {invite.shortcode}. Tap the link, pick a name, "
                    + (
                        "and go for the high score at your own pace."
                        if invite.is_challenge
                        else "and play along; no account needed."
                    )
                ),
            }
    return render(request, "games/join.html", context)


def play_screen(request, shortcode):
    game = _live_game(shortcode)
    player = player_for(request, game)
    if player is None:
        return redirect(f"/play/?code={shortcode}")
    return render(request, "games/play.html", {"game": game, "player": player})
