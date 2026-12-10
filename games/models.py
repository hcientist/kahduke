import random
import secrets
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, models, transaction
from django.urls import reverse
from django.utils import timezone

from kwizzes.models import AnswerChoice, Kwiz, KwizKwestion, new_token

SHORTCODE_LENGTH = 6
# Answers that arrive this long after the timer ends still count, so a slow
# phone on campus Wi-Fi isn't punished for network lag.
ANSWER_GRACE_MS = 1500


def new_shortcode():
    return "".join(secrets.choice("0123456789") for _ in range(SHORTCODE_LENGTH))


def score(points_base, correctness, choice_points, time_limit_ms, response_ms):
    """Kahoot-style scoring.

    A choice is worth `correctness × kwestion points`, or its own `points`
    when set. An instant answer earns the full amount; one at the buzzer
    earns half.
    """
    if choice_points is not None:
        base = Decimal(choice_points)
    else:
        base = Decimal(points_base) * Decimal(correctness)
    if base <= 0:
        return 0
    elapsed = min(max(response_ms, 0), time_limit_ms) / time_limit_ms
    return round(base * Decimal(1 - elapsed / 2))


class GameSessionQuerySet(models.QuerySet):
    def active(self):
        return self.exclude(status=GameSession.Status.FINISHED)


class GameSession(models.Model):
    class Mode(models.TextChoices):
        # Everyone answers the same kwestion at once, paced by the host.
        LIVE = "live", "Live game"
        # Each player goes through the kwiz alone, whenever they join; the
        # host's screen is a high-score board. Per-player progress lives on
        # Player (position, kwestion_opened_at, the shuffled order).
        CHALLENGE = "challenge", "Self-paced challenge"

    class Status(models.TextChoices):
        LOBBY = "lobby", "Lobby"
        IN_PROGRESS = "in_progress", "In progress"
        FINISHED = "finished", "Finished"

    kwiz = models.ForeignKey(Kwiz, on_delete=models.CASCADE, related_name="games")
    host_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="hosted_games",
    )
    host_token = models.CharField(max_length=64, unique=True, default=new_token)
    shortcode = models.CharField(max_length=SHORTCODE_LENGTH)
    mode = models.CharField(max_length=10, choices=Mode, default=Mode.LIVE)
    status = models.CharField(max_length=12, choices=Status, default=Status.LOBBY)
    current_position = models.PositiveIntegerField(null=True, blank=True)
    # When the current kwestion opened. Null while showing its results.
    kwestion_opened_at = models.DateTimeField(null=True, blank=True)
    # Peer instruction: which vote on the current kwestion (1, or 2 for the
    # revote), and whether the room is discussing between the two.
    round = models.PositiveSmallIntegerField(default=1)
    discussing = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    objects = GameSessionQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # Codes only need to be unique among games people can still join,
            # so they can be reused once a game finishes.
            models.UniqueConstraint(
                fields=["shortcode"],
                condition=~models.Q(status="finished"),
                name="unique_shortcode_while_active",
            ),
        ]

    def __str__(self):
        return f"{self.shortcode} · {self.kwiz}"

    def get_absolute_url(self):
        return reverse("games:host", args=[self.shortcode])

    @classmethod
    def start_for(cls, kwiz, host_user=None, mode=Mode.LIVE):
        """Create a game with a fresh, unused shortcode: a live game in its
        lobby, or a challenge that's open for players right away."""
        extra = {}
        if mode == cls.Mode.CHALLENGE:
            extra = {"status": cls.Status.IN_PROGRESS, "started_at": timezone.now()}
        for _ in range(20):
            try:
                with transaction.atomic():
                    return cls.objects.create(
                        kwiz=kwiz,
                        host_user=host_user,
                        shortcode=new_shortcode(),
                        mode=mode,
                        **extra,
                    )
            except IntegrityError:
                continue
        raise RuntimeError("Could not find a free shortcode.")

    @property
    def is_challenge(self):
        return self.mode == self.Mode.CHALLENGE

    # --- game state ------------------------------------------------------

    @property
    def phase(self):
        """lobby, kwestion (answering open), reveal (showing results),
        discuss (peer instruction, between votes), or finished. A challenge
        is just open or finished; each player has their own place in it."""
        if self.is_challenge:
            return "finished" if self.status == self.Status.FINISHED else "open"
        if self.status == self.Status.LOBBY:
            return "lobby"
        if self.status == self.Status.FINISHED:
            return "finished"
        if self.kwestion_opened_at:
            return "kwestion"
        return "discuss" if self.discussing else "reveal"

    def slots(self):
        return self.kwiz.ordered_slots()

    def answer_slot(self, slot=None):
        """The slot being voted on now: the current one, or in a revote, the
        revote slot that follows it (if it has one)."""
        slot = slot or self.current_slot()
        if slot is None or self.round == 1:
            return slot
        return self.kwiz.revote_for(slot)

    def current_slot(self):
        if self.current_position is None:
            return None
        return (
            self.slots()
            .filter(position=self.current_position)
            .select_related("kwiz")
            .prefetch_related("kwestion__choices")
            .first()
        )

    def ms_since_open(self, now=None):
        now = now or timezone.now()
        return int((now - self.kwestion_opened_at).total_seconds() * 1000)

    def advance(self):
        """Open the next kwestion, or finish the game after the last one."""
        now = timezone.now()
        slots = self.slots()
        if self.current_position is not None:
            slots = slots.filter(position__gt=self.current_position)
        current = self.current_slot()
        if current is not None and current.uses_peer_instruction:
            # Its revote slot, if any, was asked as its second round.
            revote = self.kwiz.revote_for(current)
            if revote != current:
                slots = slots.filter(position__gt=revote.position)
        next_slot = slots.first()
        self.round = 1
        self.discussing = False
        if next_slot is None:
            self.status = self.Status.FINISHED
            self.kwestion_opened_at = None
            self.ended_at = now
        else:
            self.status = self.Status.IN_PROGRESS
            self.started_at = self.started_at or now
            self.current_position = next_slot.position
            self.kwestion_opened_at = now
        self.save()

    def close_kwestion(self):
        if self.kwestion_opened_at is not None:
            self.kwestion_opened_at = None
            self.save(update_fields=["kwestion_opened_at"])

    def _peer_slot_after_first_vote(self):
        if self.phase not in ("reveal", "discuss") or self.round != 1:
            return None
        slot = self.current_slot()
        return slot if slot and slot.uses_peer_instruction else None

    def discuss(self):
        """Peer instruction: after the first vote, talk it over."""
        if self.phase != "reveal" or self._peer_slot_after_first_vote() is None:
            return False
        self.discussing = True
        self.save(update_fields=["discussing"])
        return True

    def revote(self):
        """Peer instruction: open the second vote."""
        if self._peer_slot_after_first_vote() is None:
            return False
        self.round = 2
        self.discussing = False
        self.kwestion_opened_at = timezone.now()
        self.save(update_fields=["round", "discussing", "kwestion_opened_at"])
        return True

    def end(self):
        self.discussing = False
        self.status = self.Status.FINISHED
        self.kwestion_opened_at = None
        self.ended_at = timezone.now()
        self.save()

    def leaderboard(self, limit=None):
        if self.is_challenge:
            # Ties go to whoever finished first.
            players = self.players.exclude(finished_at=None).order_by(
                "-total_score", "finished_at"
            )
        else:
            players = self.players.order_by("-total_score", "joined_at")
        return players[:limit] if limit else players


class Player(models.Model):
    game_session = models.ForeignKey(
        GameSession, on_delete=models.CASCADE, related_name="players"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="plays",
    )
    nickname = models.CharField(max_length=30)
    session_token = models.CharField(max_length=64, unique=True, default=new_token)
    total_score = models.IntegerField(default=0)
    joined_at = models.DateTimeField(auto_now_add=True)

    # Challenge mode only: this player's own way through the kwiz.
    # `order` is the shuffled slot ids; `choice_order` maps each slot id to
    # its shuffled choice ids; `position` indexes `order`.
    order = models.JSONField(default=list, blank=True)
    choice_order = models.JSONField(default=dict, blank=True)
    position = models.PositiveIntegerField(default=0)
    kwestion_opened_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["joined_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["game_session", "nickname"], name="unique_nickname_per_game"
            ),
        ]

    def __str__(self):
        return self.nickname

    # --- challenge mode -----------------------------------------------------

    def shuffle(self, kwiz):
        """Give this player their own kwestion and answer order."""
        slots = list(kwiz.ordered_slots().prefetch_related("kwestion__choices"))
        random.shuffle(slots)
        self.order = [s.pk for s in slots]
        self.choice_order = {}
        for s in slots:
            ids = [c.pk for c in s.kwestion.choices.all()]
            random.shuffle(ids)
            self.choice_order[str(s.pk)] = ids

    def _slots_by_id(self):
        return {
            s.pk: s
            for s in KwizKwestion.objects.filter(pk__in=self.order)
            .select_related("kwiz", "kwestion")
            .prefetch_related("kwestion__choices")
        }

    def challenge_slots(self):
        """This player's slots in their order, skipping any since deleted."""
        found = self._slots_by_id()
        return [found[i] for i in self.order if i in found]

    def current_challenge_slot(self):
        if self.finished_at or self.kwestion_opened_at is None:
            return None
        slots = self.challenge_slots()
        return slots[self.position] if self.position < len(slots) else None

    def ordered_choices(self, slot):
        choices = {c.pk: c for c in slot.kwestion.choices.all()}
        order = [i for i in self.choice_order.get(str(slot.pk), []) if i in choices]
        # Choices added after this player joined go last.
        order += [i for i in choices if i not in order]
        return [choices[i] for i in order]

    def ms_since_open(self, now=None):
        now = now or timezone.now()
        return int((now - self.kwestion_opened_at).total_seconds() * 1000)

    def begin(self):
        """Open this player's first kwestion."""
        if self.started_at or self.finished_at:
            return False
        if not self.game_session.is_challenge or self.game_session.phase == "finished":
            return False
        now = timezone.now()
        self.started_at = now
        self.kwestion_opened_at = now
        if not self.challenge_slots():
            self.finished_at = now
            self.kwestion_opened_at = None
        self.save()
        return True

    def _next(self, now):
        self.position += 1
        if self.position >= len(self.challenge_slots()):
            self.kwestion_opened_at = None
            self.finished_at = now
        else:
            self.kwestion_opened_at = now
        self.save(
            update_fields=[
                "position",
                "kwestion_opened_at",
                "finished_at",
                "total_score",
            ]
        )

    @transaction.atomic
    def answer_challenge(self, choice_id=None):
        """Answer this player's current kwestion (None means time ran out)
        and move them on. Returns the Response, or None if nothing changed."""
        me = Player.objects.select_for_update().get(pk=self.pk)
        game = me.game_session
        slot = me.current_challenge_slot()
        if slot is None or game.phase == "finished":
            return None
        now = timezone.now()
        elapsed = me.ms_since_open(now)
        time_limit_ms = slot.time_limit_sec * 1000
        choice = None
        if choice_id is not None:
            choice = AnswerChoice.objects.filter(
                pk=choice_id, kwestion_id=slot.kwestion_id
            ).first()
            if choice is None:
                return None
            if elapsed > time_limit_ms + ANSWER_GRACE_MS:
                choice = None  # too late: counts as no answer
        elif elapsed < time_limit_ms:
            return None  # "time's up" before it is
        points = 0
        if choice is not None and slot.is_scored:
            points = score(
                slot.points, choice.correctness, choice.points, time_limit_ms, elapsed
            )
        response, created = Response.objects.get_or_create(
            player=me,
            kwiz_kwestion=slot,
            defaults={
                "answer_choice": choice,
                "response_ms": min(elapsed, time_limit_ms),
                "points_awarded": points,
            },
        )
        if created:
            me.total_score += points
        me._next(now)
        self.refresh_from_db()
        return response

    def catch_up(self):
        """If this player's kwestion timed out while they were away (a closed
        tab, say), record no answer and open the next one now."""
        slot = self.current_challenge_slot()
        if slot is None:
            return False
        if self.ms_since_open() <= slot.time_limit_sec * 1000 + ANSWER_GRACE_MS:
            return False
        return self.answer_challenge(None) is not None

    @transaction.atomic
    def answer(self, choice_id):
        """Record this player's answer to the open kwestion.

        Returns the Response, or None if answering is closed, the choice isn't
        part of the current kwestion, or the player already answered.
        """
        game = GameSession.objects.select_for_update().get(pk=self.game_session_id)
        if game.phase != "kwestion":
            return None
        slot = game.answer_slot()
        elapsed = game.ms_since_open()
        time_limit_ms = slot.time_limit_sec * 1000
        if elapsed > time_limit_ms + ANSWER_GRACE_MS:
            return None
        choice = AnswerChoice.objects.filter(
            pk=choice_id, kwestion_id=slot.kwestion_id
        ).first()
        if choice is None:
            return None
        # Kwestions that don't reveal the answer don't score either: a jump on
        # the leaderboard would show who got it right. Nor does the first
        # vote in peer instruction, which never shows the answer.
        scored = slot.is_scored and not (
            game.round == 1 and game.current_slot().uses_peer_instruction
        )
        points = (
            score(
                slot.points, choice.correctness, choice.points, time_limit_ms, elapsed
            )
            if scored
            else 0
        )
        try:
            with transaction.atomic():
                response = Response.objects.create(
                    player=self,
                    kwiz_kwestion=slot,
                    answer_choice=choice,
                    response_ms=elapsed,
                    points_awarded=points,
                    round=game.round,
                )
        except IntegrityError:
            return None
        Player.objects.filter(pk=self.pk).update(
            total_score=models.F("total_score") + points
        )
        self.refresh_from_db(fields=["total_score"])
        return response


class Response(models.Model):
    player = models.ForeignKey(
        Player, on_delete=models.CASCADE, related_name="responses"
    )
    kwiz_kwestion = models.ForeignKey(
        KwizKwestion, on_delete=models.CASCADE, related_name="responses"
    )
    answer_choice = models.ForeignKey(
        AnswerChoice,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="responses",
    )
    response_ms = models.PositiveIntegerField()
    points_awarded = models.IntegerField(default=0)
    # Peer instruction asks a kwestion twice: 1 is the first vote, 2 the
    # revote (also on a separate revote slot, which is only ever a revote).
    round = models.PositiveSmallIntegerField(default=1)
    answered_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["player", "kwiz_kwestion", "round"],
                name="one_response_per_kwestion_round",
            ),
        ]

    def __str__(self):
        return f"{self.player} → {self.answer_choice}"
