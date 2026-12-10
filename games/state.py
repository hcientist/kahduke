"""What each screen should show right now.

Clients never track game state themselves. After any change the consumers
broadcast "something changed", and each connection rebuilds its own snapshot
here: hosts see answer counts and correctness, players see only their own
result. Reconnecting is just asking for a fresh snapshot.

A kwestion's reveal mode limits what anyone sees once it closes. "counts"
sends how many picked each choice but no correctness; "hidden" sends neither,
and neither one sends points, since those would show who was right. What a
screen isn't allowed to show is never sent, so it can't be read off the socket.

The kwiz's player screen setting works the same way: phones get the prompt
and the answer text only if the kwiz says so; otherwise players read them off
the projector and tap a shape.

Peer instruction asks a kwestion twice. The first vote shows nobody the
results; then the room discusses, and revotes on the same kwestion or on the
revote slot that follows it. Only the revote reveals (as its reveal mode
allows) and scores.

The facilitator screen is the host's private one: it gets live counts and the
right answers whatever the reveal mode, so it must stay off the projector.

A self-paced challenge has its own snapshots (challenge_snapshot): the host
gets a high-score board and everyone's progress; a player gets only their
own current kwestion, and sees which answers were right only once they've
finished, so nobody who's done can pass answers on mid-challenge.
"""

from django.db.models import Count

from kwizzes.models import PlayerScreen, RevealMode

from .models import GameSession

LEADERBOARD_SIZE = 5


def _kwestion(game, slot, ask=None):
    """The kwestion on screen. `slot` is the stop the game is at; `ask` is
    the slot being voted on, which differs only in a peer-instruction revote
    that asks a related kwestion."""
    ask = ask or slot
    kwestion = ask.kwestion
    remaining_ms = None
    if game.kwestion_opened_at:
        remaining_ms = max(ask.time_limit_sec * 1000 - game.ms_since_open(), 0)
    stops = [s.pk for s in game.kwiz.stops()]
    return {
        "position": slot.position,
        "number": stops.index(slot.pk) + 1 if slot.pk in stops else len(stops),
        "total": len(stops),
        "prompt": kwestion.prompt,
        "media_url": kwestion.media_url,
        "time_limit_sec": ask.time_limit_sec,
        "remaining_ms": remaining_ms,
        "choices": [
            {"id": c.id, "body": c.body, "media_url": c.media_url}
            for c in kwestion.choices.all()
        ],
    }


def _for_phone(kwestion, player_screen):
    """Strip what the kwiz keeps off players' phones."""
    if player_screen == PlayerScreen.FULL:
        return kwestion
    kwestion = kwestion | {"prompt": "", "media_url": ""}
    if player_screen == PlayerScreen.SHAPES:
        kwestion["choices"] = [
            {"id": c["id"], "body": "", "media_url": ""} for c in kwestion["choices"]
        ]
    return kwestion


def _counts(slot, vote=1):
    return dict(
        slot.responses.filter(round=vote)
        .values_list("answer_choice")
        .annotate(n=Count("id"))
    )


def _reveal(slot, mode, vote=1, before=None):
    """What the tiles show once voting closes. `before` is the first vote's
    counts, when a peer-instruction revote asked the same kwestion again."""
    if mode == RevealMode.HIDDEN:
        return []
    counts = _counts(slot, vote)
    rows = []
    for c in slot.kwestion.choices.all():
        row = {"id": c.id, "count": counts.get(c.id, 0)}
        if before is not None:
            row["before"] = before.get(c.id, 0)
        if mode == RevealMode.FULL:
            row["correctness"] = float(c.correctness)
        rows.append(row)
    return rows


def _tally(slot, vote):
    """Every choice with its count and correctness, for the facilitator."""
    counts = _counts(slot, vote)
    choices = [
        {
            "id": c.id,
            "body": c.body,
            "correctness": float(c.correctness),
            "count": counts.get(c.id, 0),
        }
        for c in slot.kwestion.choices.all()
    ]
    answered = sum(c["count"] for c in choices)
    credit = sum(c["count"] * c["correctness"] for c in choices)
    return {
        "prompt": slot.kwestion.prompt,
        "choices": choices,
        "answered": answered,
        "credit_pct": round(100 * credit / answered) if answered else None,
    }


def _shift(slot, ask):
    """How answers moved between the first vote (on `slot`) and the revote
    (on `ask`): counts of right→right, wrong→right, right→wrong, wrong→wrong
    and, for the same kwestion, how many changed their answer."""
    first = {
        r.player_id: r.answer_choice
        for r in slot.responses.filter(round=1).select_related("answer_choice")
    }
    shift = {"stayed_right": 0, "now_right": 0, "now_wrong": 0, "stayed_wrong": 0}
    changed = 0
    for r in ask.responses.filter(round=2).select_related("answer_choice"):
        before = first.get(r.player_id)
        if before is None or r.answer_choice is None:
            continue
        was, now = before.correctness > 0, r.answer_choice.correctness > 0
        key = {
            (True, True): "stayed_right",
            (False, True): "now_right",
            (True, False): "now_wrong",
            (False, False): "stayed_wrong",
        }[(was, now)]
        shift[key] += 1
        changed += before.pk != r.answer_choice_id
    if ask == slot:
        shift["changed"] = changed
    return shift


def _facilitator(game, slot, ask, peer):
    """The private screen: live counts and the right answers, whatever the
    projector and phones are allowed to show."""
    if slot is None:
        return {}
    data = {"now": _tally(ask, game.round)}
    if peer and game.round == 2:
        data["first"] = _tally(slot, 1)
        data["shift"] = _shift(slot, ask)
    stops = game.kwiz.stops()
    later = [s for s in stops if s.position > slot.position]
    if later:
        data["next_prompt"] = later[0].kwestion.prompt
    return data


def _leaderboard(game):
    return [
        {"id": p.id, "nickname": p.nickname, "score": p.total_score}
        for p in game.leaderboard(LEADERBOARD_SIZE)
    ]


def _challenge_board(game):
    rows = []
    for rank, p in enumerate(game.leaderboard(), start=1):
        rows.append(
            {"id": p.id, "nickname": p.nickname, "score": p.total_score, "rank": rank}
        )
    return rows


def _review(player):
    """Every kwestion this player had, their answer, and (where the
    kwestion's reveal mode allows) which answers were right."""
    responses = {r.kwiz_kwestion_id: r for r in player.responses.all()}
    rows = []
    for slot in player.challenge_slots():
        response = responses.get(slot.pk)
        mode = slot.effective_reveal_mode
        rows.append(
            {
                "prompt": slot.kwestion.prompt,
                "reveal_mode": mode,
                "answered_choice_id": response.answer_choice_id if response else None,
                "points_awarded": response.points_awarded if response else 0,
                "choices": [
                    {"id": c.id, "body": c.body}
                    | (
                        {"correctness": float(c.correctness)}
                        if mode == RevealMode.FULL
                        else {}
                    )
                    for c in player.ordered_choices(slot)
                ],
            }
        )
    return rows


def challenge_snapshot(game, player=None):
    total = len(game.slots())
    data = {
        "mode": "challenge",
        "shortcode": game.shortcode,
        "kwiz_title": game.kwiz.title,
        "phase": game.phase,
        "total": total,
        "scored": game.kwiz.has_scored_slots,
        "player_count": game.players.count(),
    }
    if player is None:
        data["leaderboard"] = _challenge_board(game) if data["scored"] else []
        data["playing"] = [
            {
                "id": p.id,
                "nickname": p.nickname,
                "answered": p.responses.count(),
                "total": len(p.order),
            }
            for p in game.players.filter(finished_at=None).exclude(started_at=None)
        ]
        data["finished_count"] = game.players.exclude(finished_at=None).count()
        data["waiting_count"] = game.players.filter(started_at=None).count()
        return data

    player.refresh_from_db()
    slots = player.challenge_slots()
    me = {
        "id": player.id,
        "nickname": player.nickname,
        "answered": player.responses.count(),
        "total": len(slots),
        "started": player.started_at is not None,
        "finished": player.finished_at is not None or game.phase == "finished",
    }
    if data["scored"]:
        me["score"] = player.total_score
    if me["finished"]:
        me["review"] = _review(player)
        if data["scored"] and player.finished_at:
            me["rank"] = (
                game.leaderboard().filter(total_score__gt=player.total_score).count()
                + 1
            )
            me["finished_count"] = game.leaderboard().count()
    elif (slot := player.current_challenge_slot()) is not None:
        remaining = max(slot.time_limit_sec * 1000 - player.ms_since_open(), 0)
        kwestion = slot.kwestion
        data["kwestion"] = {
            "position": slot.pk,
            "number": player.position + 1,
            "total": len(slots),
            "prompt": kwestion.prompt,
            "media_url": kwestion.media_url,
            "time_limit_sec": slot.time_limit_sec,
            "remaining_ms": remaining,
            "choices": [
                {"id": c.id, "body": c.body, "media_url": c.media_url}
                for c in player.ordered_choices(slot)
            ],
        }
    data["me"] = me
    return data


def snapshot(game_id, player=None, facilitator=False):
    game = GameSession.objects.select_related("kwiz").get(pk=game_id)
    if game.is_challenge:
        return challenge_snapshot(game, player)
    phase = game.phase
    players = game.players.all()
    data = {
        "shortcode": game.shortcode,
        "kwiz_title": game.kwiz.title,
        "phase": phase,
        "player_count": players.count(),
        # False when no kwestion in the kwiz reveals answers, so every score
        # is zero and there is no leaderboard to show.
        "scored": game.kwiz.has_scored_slots,
        "player_screen": game.kwiz.player_screen,
        "peer_instruction": game.kwiz.peer_instruction,
    }
    if phase == "lobby":
        data["players"] = [{"id": p.id, "nickname": p.nickname} for p in players]

    live = phase in ("kwestion", "reveal", "discuss")
    slot = game.current_slot() if live else None
    ask = peer = mode = None
    if slot is not None:
        peer = slot.uses_peer_instruction
        ask = game.answer_slot(slot)
        mode = ask.effective_reveal_mode
        if peer and game.round == 1:
            # The first vote never shows results, so nobody anchors on them.
            mode = RevealMode.HIDDEN
        data["kwestion"] = _kwestion(game, slot, ask)
        data["answered"] = ask.responses.filter(round=game.round).count()
        data["reveal_mode"] = mode
        data["peer"] = (
            {"round": game.round, "same_kwestion": game.kwiz.revote_for(slot) == slot}
            if peer
            else None
        )
    if phase == "reveal" and slot is not None:
        before = None
        if peer and game.round == 2 and ask == slot:
            before = _counts(slot, 1)
        data["reveal"] = _reveal(ask, mode, game.round, before)
    if phase in ("reveal", "finished") and data["scored"]:
        data["leaderboard"] = _leaderboard(game)
    if facilitator:
        data["facilitator"] = _facilitator(game, slot, ask, peer)

    if player is not None:
        if "kwestion" in data:
            data["kwestion"] = _for_phone(data["kwestion"], game.kwiz.player_screen)
        player.refresh_from_db()
        me = {"id": player.id, "nickname": player.nickname}
        if data["scored"]:
            me["score"] = player.total_score
        if ask is not None:
            response = ask.responses.filter(player=player, round=game.round).first()
            me["answered_choice_id"] = response.answer_choice_id if response else None
            if phase == "reveal" and mode == RevealMode.FULL:
                me["points_awarded"] = response.points_awarded if response else 0
        if phase in ("reveal", "finished") and data["scored"]:
            me["rank"] = (
                game.players.filter(total_score__gt=player.total_score).count() + 1
            )
        data["me"] = me

    return data
