from datetime import timedelta

from asgiref.sync import sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.sessions.backends.db import SessionStore
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from kahduke_config.asgi import application
from kwizzes.access import HOST_TOKENS, PLAYER_TOKENS
from kwizzes.models import Kwiz, KwizKwestion, PlayerScreen, RevealMode
from kwizzes.tests import make_kwiz

from .models import GameSession, Player, score
from .state import snapshot


class ScoringTests(TestCase):
    def test_speed_and_correctness(self):
        self.assertEqual(score(1000, 1, None, 20_000, 0), 1000)
        self.assertEqual(score(1000, 1, None, 20_000, 20_000), 500)
        self.assertEqual(score(1000, 1, None, 20_000, 10_000), 750)
        self.assertEqual(score(1000, 0.5, None, 20_000, 0), 500)
        self.assertEqual(score(1000, 0, None, 20_000, 0), 0)

    def test_choice_points_replace_correctness(self):
        self.assertEqual(score(1000, 0, 300, 20_000, 0), 300)
        self.assertEqual(score(1000, 1, 300, 20_000, 20_000), 150)

    def test_late_answers_are_clamped(self):
        self.assertEqual(score(1000, 1, None, 20_000, 25_000), 500)


class GameModelTests(TestCase):
    def setUp(self):
        self.kwiz = make_kwiz(kwestions=2)
        self.game = GameSession.start_for(self.kwiz)
        self.alice = Player.objects.create(game_session=self.game, nickname="alice")

    def choice(self, body):
        return self.game.current_slot().kwestion.choices.get(body=body)

    def test_phases(self):
        self.assertEqual(self.game.phase, "lobby")
        self.game.advance()
        self.assertEqual((self.game.phase, self.game.current_position), ("kwestion", 0))
        self.game.close_kwestion()
        self.assertEqual(self.game.phase, "reveal")
        self.game.advance()
        self.assertEqual((self.game.phase, self.game.current_position), ("kwestion", 1))
        self.game.close_kwestion()
        self.game.advance()
        self.assertEqual(self.game.phase, "finished")
        self.assertIsNotNone(self.game.ended_at)

    def test_answer_once_while_open(self):
        self.assertIsNone(self.alice.answer(1))  # lobby
        self.game.advance()
        right = self.choice("right")
        response = self.alice.answer(right.pk)
        self.assertGreater(response.points_awarded, 900)
        self.assertEqual(self.alice.total_score, response.points_awarded)
        self.assertIsNone(self.alice.answer(right.pk))

    def test_wrong_kwestions_choice_is_rejected(self):
        self.game.advance()
        other_kwestion = self.kwiz.ordered_slots()[1].kwestion
        self.assertIsNone(self.alice.answer(other_kwestion.choices.first().pk))

    def test_answer_after_time_limit_is_rejected(self):
        self.game.advance()
        self.game.kwestion_opened_at = timezone.now() - timedelta(seconds=30)
        self.game.save()
        self.assertIsNone(self.alice.answer(self.choice("right").pk))

    def test_shortcode_reusable_once_finished(self):
        self.game.end()
        reused = GameSession.objects.create(
            kwiz=self.kwiz, shortcode=self.game.shortcode
        )
        self.assertEqual(reused.shortcode, self.game.shortcode)


class RevealModeTests(TestCase):
    """Kwestions that don't reveal answers mustn't leak them any other way."""

    def play_first_kwestion(self, kwiz):
        game = GameSession.start_for(kwiz)
        alice = Player.objects.create(game_session=game, nickname="alice")
        game.advance()
        right = game.current_slot().kwestion.choices.get(body="right")
        response = alice.answer(right.pk)
        game.close_kwestion()
        return game, alice, response, right

    def test_full_reveals_correctness_counts_and_points(self):
        game, alice, response, right = self.play_first_kwestion(make_kwiz())
        self.assertGreater(response.points_awarded, 0)
        state = snapshot(game.pk, player=alice)
        self.assertEqual(state["reveal_mode"], "full")
        row = next(r for r in state["reveal"] if r["id"] == right.pk)
        self.assertEqual((row["correctness"], row["count"]), (1.0, 1))
        self.assertIn("points_awarded", state["me"])
        self.assertTrue(state["leaderboard"])

    def test_counts_only_sends_counts(self):
        kwiz = make_kwiz(reveal_mode=RevealMode.COUNTS)
        game, alice, response, right = self.play_first_kwestion(kwiz)
        self.assertEqual(response.points_awarded, 0)
        alice.refresh_from_db()
        self.assertEqual(alice.total_score, 0)
        for viewer in (None, alice):  # host, then player
            state = snapshot(game.pk, player=viewer)
            self.assertEqual(state["reveal_mode"], "counts")
            self.assertFalse(any("correctness" in r for r in state["reveal"]))
            self.assertEqual(
                {r["id"]: r["count"] for r in state["reveal"]}[right.pk], 1
            )
            self.assertNotIn("leaderboard", state)
        self.assertNotIn("points_awarded", state["me"])
        self.assertNotIn("score", state["me"])

    def test_hidden_sends_nothing(self):
        kwiz = make_kwiz(reveal_mode=RevealMode.HIDDEN)
        game, alice, _, _ = self.play_first_kwestion(kwiz)
        state = snapshot(game.pk, player=alice)
        self.assertEqual(state["reveal"], [])
        self.assertFalse(state["scored"])
        self.assertEqual(
            state["me"]["answered_choice_id"], alice.responses.get().answer_choice_id
        )
        game.end()
        state = snapshot(game.pk, player=alice)
        self.assertNotIn("leaderboard", state)
        self.assertNotIn("rank", state["me"])

    def test_one_hidden_kwestion_in_a_scored_kwiz(self):
        kwiz = make_kwiz()
        kwiz.slots.filter(position=0).update(reveal_mode=RevealMode.HIDDEN)
        game, alice, response, _ = self.play_first_kwestion(kwiz)
        self.assertEqual(response.points_awarded, 0)
        state = snapshot(game.pk, player=alice)
        self.assertEqual((state["reveal_mode"], state["reveal"]), ("hidden", []))
        # The leaderboard stays (later kwestions score) but hasn't moved.
        self.assertTrue(state["scored"])
        self.assertEqual(state["leaderboard"][0]["score"], 0)


class PlayerScreenTests(TestCase):
    """A kwiz can keep the kwestion, or the answers too, off players' phones."""

    def kwestion_for(self, player_screen):
        kwiz = make_kwiz(player_screen=player_screen)
        game = GameSession.start_for(kwiz)
        alice = Player.objects.create(game_session=game, nickname="alice")
        game.advance()
        return snapshot(game.pk)["kwestion"], snapshot(game.pk, player=alice)

    def test_full_shows_everything(self):
        host, player = self.kwestion_for(PlayerScreen.FULL)
        for key in ("prompt", "choices"):
            self.assertEqual(player["kwestion"][key], host[key])
        self.assertEqual(player["player_screen"], "full")

    def test_answers_only_drops_the_prompt(self):
        host, player = self.kwestion_for(PlayerScreen.ANSWERS)
        self.assertTrue(host["prompt"])
        self.assertEqual(player["kwestion"]["prompt"], "")
        self.assertEqual(player["kwestion"]["choices"], host["choices"])

    def test_shapes_only_drops_the_answer_text_too(self):
        host, player = self.kwestion_for(PlayerScreen.SHAPES)
        self.assertEqual(player["kwestion"]["prompt"], "")
        self.assertEqual(
            [c["id"] for c in player["kwestion"]["choices"]],
            [c["id"] for c in host["choices"]],
        )
        self.assertTrue(all(c["body"] == "" for c in player["kwestion"]["choices"]))
        self.assertTrue(all(c["body"] for c in host["choices"]))

    def test_remix_keeps_the_setting(self):
        kwiz = make_kwiz(player_screen=PlayerScreen.SHAPES)
        self.assertEqual(kwiz.remix().player_screen, PlayerScreen.SHAPES)


class GameViewTests(TestCase):
    def test_host_join_and_play_pages(self):
        kwiz = make_kwiz(visibility=Kwiz.Visibility.PUBLIC)
        response = self.client.post(reverse("games:start", args=[kwiz.pk]))
        game = GameSession.objects.get()
        self.assertRedirects(response, reverse("games:host", args=[game.shortcode]))

        player_client = self.client_class()
        response = player_client.post(
            reverse("join"), {"shortcode": game.shortcode, "nickname": "duke"}
        )
        self.assertRedirects(response, reverse("games:play", args=[game.shortcode]))
        response = player_client.post(
            reverse("join"), {"shortcode": game.shortcode, "nickname": "DUKE"}
        )
        self.assertContains(response, "already has that name")
        # A player can't open the host screen.
        response = player_client.get(reverse("games:host", args=[game.shortcode]))
        self.assertEqual(response.status_code, 404)

    def test_host_screen_has_a_share_link(self):
        kwiz = make_kwiz(visibility=Kwiz.Visibility.PUBLIC)
        self.client.post(reverse("games:start", args=[kwiz.pk]))
        game = GameSession.objects.get()
        response = self.client.get(reverse("games:host", args=[game.shortcode]))
        self.assertContains(
            response, f'data-share-url="http://testserver/play/?code={game.shortcode}"'
        )

    def test_host_screen_has_a_qr_code_of_the_invite_link(self):
        import segno

        kwiz = make_kwiz(visibility=Kwiz.Visibility.PUBLIC)
        self.client.post(reverse("games:start", args=[kwiz.pk]))
        game = GameSession.objects.get()
        response = self.client.get(reverse("games:host", args=[game.shortcode]))
        expected = segno.make(
            f"http://testserver/play/?code={game.shortcode}", error="m"
        ).svg_inline(border=2, dark="#2f005b", light="#ffffff", omitsize=True)
        self.assertContains(response, '<template id="join-qr">')
        self.assertContains(response, expected)

    def test_invite_link_preview_names_the_kwiz(self):
        game = GameSession.start_for(make_kwiz())
        response = self.client.get(reverse("join"), {"code": game.shortcode})
        self.assertContains(
            response, '<meta property="og:title" content="Join “Sorting” on KahDuke">'
        )
        self.assertContains(response, f"Game code {game.shortcode}.")
        self.assertContains(response, "autofocus")
        game.end()
        response = self.client.get(reverse("join"), {"code": game.shortcode})
        self.assertContains(response, '<meta property="og:title" content="KahDuke">')

    def test_private_kwiz_cannot_be_hosted_by_strangers(self):
        kwiz = make_kwiz()
        response = self.client.post(reverse("games:start", args=[kwiz.pk]))
        self.assertEqual(response.status_code, 404)

    def test_game_api(self):
        game = GameSession.start_for(make_kwiz())
        data = self.client.get(f"/api/games/{game.shortcode}").json()
        self.assertEqual(data["kwiz_title"], "Sorting")
        game.end()
        self.assertEqual(
            self.client.get(f"/api/games/{game.shortcode}").status_code, 404
        )


def session_with(key, token):
    store = SessionStore()
    store[key] = [token]
    store.create()
    return store.session_key


class GameConsumerTests(TransactionTestCase):
    """Plays a whole one-kwestion game over WebSockets."""

    async def connect(self, session_key, shortcode):
        communicator = WebsocketCommunicator(
            application,
            f"/ws/games/{shortcode}/",
            headers=[
                (b"cookie", f"sessionid={session_key}".encode()),
                (b"origin", b"http://localhost"),
            ],
        )
        connected, _ = await communicator.connect()
        self.assertTrue(connected)
        return communicator

    async def test_full_game(self):
        kwiz = await sync_to_async(make_kwiz)(kwestions=1)
        game = await sync_to_async(GameSession.start_for)(kwiz)
        player = await Player.objects.acreate(game_session=game, nickname="duke")
        host_key = await sync_to_async(session_with)(HOST_TOKENS, game.host_token)
        player_key = await sync_to_async(session_with)(
            PLAYER_TOKENS, player.session_token
        )

        host = await self.connect(host_key, game.shortcode)
        phone = await self.connect(player_key, game.shortcode)

        state = await host.receive_json_from()
        self.assertEqual((state["role"], state["phase"]), ("host", "lobby"))
        self.assertEqual(state["players"], [{"id": player.pk, "nickname": "duke"}])
        state = await phone.receive_json_from()
        self.assertEqual((state["role"], state["me"]["nickname"]), ("player", "duke"))

        await host.send_json_to({"action": "start"})
        state = await phone.receive_json_from()
        self.assertEqual(state["phase"], "kwestion")
        self.assertNotIn("correctness", state["kwestion"]["choices"][0])
        await host.receive_json_from()

        right = next(c for c in state["kwestion"]["choices"] if c["body"] == "right")
        await phone.send_json_to({"action": "answer", "choice_id": right["id"]})
        # Everyone has answered, so the kwestion closes straight to results.
        state = await phone.receive_json_from()
        self.assertEqual(state["phase"], "reveal")
        self.assertGreater(state["me"]["points_awarded"], 0)
        self.assertEqual(state["me"]["rank"], 1)
        state = await host.receive_json_from()
        counts = {c["id"]: c["count"] for c in state["reveal"]}
        self.assertEqual(counts[right["id"]], 1)

        # Players can't drive the game.
        await phone.send_json_to({"action": "next"})
        self.assertTrue(await phone.receive_nothing())

        await host.send_json_to({"action": "next"})
        state = await host.receive_json_from()
        self.assertEqual(state["phase"], "finished")
        self.assertEqual(state["leaderboard"][0]["nickname"], "duke")

        await host.disconnect()
        await phone.disconnect()

    async def test_strangers_are_rejected(self):
        kwiz = await sync_to_async(make_kwiz)()
        game = await sync_to_async(GameSession.start_for)(kwiz)
        communicator = WebsocketCommunicator(
            application,
            f"/ws/games/{game.shortcode}/",
            headers=[(b"origin", b"http://localhost")],
        )
        connected, code = await communicator.connect()
        self.assertFalse(connected)
        self.assertEqual(code, 4003)


class ChallengeConsumerTests(TransactionTestCase):
    async def connect(self, session_key, shortcode):
        return await GameConsumerTests.connect(self, session_key, shortcode)

    async def test_challenge_over_websockets(self):
        kwiz = await sync_to_async(make_kwiz)(kwestions=1)
        game = await sync_to_async(GameSession.start_for)(
            kwiz, mode=GameSession.Mode.CHALLENGE
        )
        player = Player(game_session=game, nickname="duke")
        await sync_to_async(player.shuffle)(kwiz)
        await player.asave()
        host_key = await sync_to_async(session_with)(HOST_TOKENS, game.host_token)
        player_key = await sync_to_async(session_with)(
            PLAYER_TOKENS, player.session_token
        )
        host = await self.connect(host_key, game.shortcode)
        phone = await self.connect(player_key, game.shortcode)
        state = await host.receive_json_from()
        self.assertEqual((state["mode"], state["phase"]), ("challenge", "open"))
        state = await phone.receive_json_from()
        self.assertFalse(state["me"]["started"])

        # Live-game host actions do nothing in a challenge.
        await host.send_json_to({"action": "start"})
        self.assertTrue(await host.receive_nothing())

        await phone.send_json_to({"action": "begin"})
        state = await phone.receive_json_from()
        right = next(c for c in state["kwestion"]["choices"] if c["body"] == "right")
        await host.receive_json_from()
        await phone.send_json_to({"action": "answer", "choice_id": right["id"]})
        state = await phone.receive_json_from()
        self.assertTrue(state["me"]["finished"])
        self.assertEqual(state["me"]["rank"], 1)
        state = await host.receive_json_from()
        self.assertEqual(state["leaderboard"][0]["nickname"], "duke")

        await host.send_json_to({"action": "end"})
        state = await host.receive_json_from()
        self.assertEqual(state["phase"], "finished")
        await host.disconnect()
        await phone.disconnect()


class ChallengeTests(TestCase):
    """Self-paced challenges: each player alone, in their own order."""

    def setUp(self):
        self.kwiz = make_kwiz(kwestions=3, visibility=Kwiz.Visibility.PUBLIC)
        self.game = GameSession.start_for(self.kwiz, mode=GameSession.Mode.CHALLENGE)

    def join(self, nickname="duke", client=None):
        client = client or self.client
        return client.post(
            reverse("join"), {"shortcode": self.game.shortcode, "nickname": nickname}
        )

    def right_choice(self, player):
        slot = player.current_challenge_slot()
        return slot.kwestion.choices.get(body="right")

    def test_open_from_the_start(self):
        self.assertEqual(self.game.phase, "open")
        self.assertEqual(self.join().status_code, 302)
        player = Player.objects.get()
        self.assertEqual(len(player.order), 3)
        self.assertEqual(
            sorted(player.order),
            sorted(self.kwiz.slots.values_list("pk", flat=True)),
        )

    def test_start_from_the_kwiz_page(self):
        self.client.post(
            reverse("games:start", args=[self.kwiz.pk]), {"mode": "challenge"}
        )
        game = GameSession.objects.exclude(pk=self.game.pk).get()
        self.assertTrue(game.is_challenge)
        self.assertEqual(game.status, GameSession.Status.IN_PROGRESS)

    def test_one_attempt_rejoining_resumes(self):
        self.join()
        response = self.join("someone-else")
        self.assertRedirects(
            response, reverse("games:play", args=[self.game.shortcode])
        )
        self.assertEqual(Player.objects.count(), 1)

    def test_signed_in_players_get_one_attempt_across_browsers(self):
        from django.contrib.auth import get_user_model

        user = get_user_model().objects.create_user(
            username="ada", email="ada@example.com", password="pw"
        )
        self.client.force_login(user)
        self.join()
        other = self.client_class()
        other.force_login(user)
        self.join("ada-again", client=other)
        self.assertEqual(Player.objects.count(), 1)

    def test_play_through_alone(self):
        self.join()
        player = Player.objects.get()
        state = snapshot(self.game.pk, player=player)
        self.assertFalse(state["me"]["started"])
        self.assertNotIn("kwestion", state)
        self.assertTrue(player.begin())
        self.assertFalse(player.begin())

        state = snapshot(self.game.pk, player=player)
        self.assertEqual(state["kwestion"]["number"], 1)
        self.assertNotIn("correctness", state["kwestion"]["choices"][0])
        self.assertEqual(state["kwestion"]["position"], player.order[0])

        response = player.answer_challenge(self.right_choice(player).pk)
        self.assertGreater(response.points_awarded, 0)
        player.refresh_from_db()
        self.assertEqual(player.position, 1)
        # Time's up can't be claimed early.
        self.assertIsNone(player.answer_challenge(None))
        player.answer_challenge(
            player.current_challenge_slot().kwestion.choices.get(body="wrong").pk
        )
        player.answer_challenge(self.right_choice(Player.objects.get()).pk)

        player.refresh_from_db()
        self.assertIsNotNone(player.finished_at)
        state = snapshot(self.game.pk, player=player)
        me = state["me"]
        self.assertTrue(me["finished"])
        self.assertEqual((me["rank"], me["finished_count"]), (1, 1))
        self.assertEqual(len(me["review"]), 3)
        self.assertIn("correctness", me["review"][0]["choices"][0])
        self.assertEqual(
            sum(r["points_awarded"] for r in me["review"]), player.total_score
        )

    def test_wrong_kwestions_choice_is_refused(self):
        self.join()
        player = Player.objects.get()
        player.begin()
        other_slot = KwizKwestion.objects.exclude(
            pk=player.current_challenge_slot().pk
        ).first()
        foreign = other_slot.kwestion.choices.first()
        self.assertIsNone(player.answer_challenge(foreign.pk))

    def test_a_timed_out_kwestion_is_skipped_on_return(self):
        self.join()
        player = Player.objects.get()
        player.begin()
        Player.objects.filter(pk=player.pk).update(
            kwestion_opened_at=timezone.now() - timedelta(minutes=5)
        )
        player.refresh_from_db()
        self.assertTrue(player.catch_up())
        player.refresh_from_db()
        self.assertEqual(player.position, 1)
        response = player.responses.get()
        self.assertIsNone(response.answer_choice)
        self.assertEqual(response.points_awarded, 0)
        # The next kwestion's timer starts now, not while they were away.
        self.assertFalse(player.catch_up())

    def test_a_late_answer_scores_nothing(self):
        self.join()
        player = Player.objects.get()
        player.begin()
        choice = self.right_choice(player)
        Player.objects.filter(pk=player.pk).update(
            kwestion_opened_at=timezone.now() - timedelta(minutes=5)
        )
        player.refresh_from_db()
        response = player.answer_challenge(choice.pk)
        self.assertIsNone(response.answer_choice)
        self.assertEqual(response.points_awarded, 0)

    def test_host_board(self):
        self.join("ada")
        self.join("bea", client=self.client_class())
        ada, bea = Player.objects.order_by("nickname")
        for p in (ada, bea):
            p.begin()
        ada.answer_challenge(self.right_choice(ada).pk)
        state = snapshot(self.game.pk)
        self.assertEqual(state["finished_count"], 0)
        self.assertEqual(
            {p["nickname"]: p["answered"] for p in state["playing"]},
            {"ada": 1, "bea": 0},
        )
        # Unfinished players aren't on the board yet.
        self.assertEqual(state["leaderboard"], [])
        for _ in range(2):
            ada = Player.objects.get(pk=ada.pk)
            ada.answer_challenge(self.right_choice(ada).pk)
        state = snapshot(self.game.pk)
        self.assertEqual([p["nickname"] for p in state["leaderboard"]], ["ada"])

    def test_closing_stops_everyone(self):
        self.join()
        player = Player.objects.get()
        player.begin()
        self.game.end()
        self.assertIsNone(player.answer_challenge(self.right_choice(player).pk))
        state = snapshot(self.game.pk, player=player)
        self.assertTrue(state["me"]["finished"])
        self.assertNotIn("rank", state["me"])
        # And the code no longer lets anyone in.
        self.join("late")
        self.assertEqual(Player.objects.count(), 1)

    def test_answers_stay_hidden_from_unfinished_players(self):
        self.join()
        player = Player.objects.get()
        player.begin()
        state = snapshot(self.game.pk, player=player)
        self.assertNotIn("review", state["me"])

    def test_live_games_are_unchanged(self):
        game = GameSession.start_for(self.kwiz)
        self.assertEqual((game.mode, game.phase), ("live", "lobby"))


class PeerInstructionTests(TestCase):
    """A kwiz in peer-instruction mode asks each kwestion twice: a first vote
    with no results, a discussion, then a revote that reveals and scores."""

    def setUp(self):
        self.kwiz = make_kwiz(kwestions=3, peer_instruction=True)
        self.slots = list(self.kwiz.ordered_slots())
        self.game = GameSession.start_for(self.kwiz)
        self.alice = Player.objects.create(game_session=self.game, nickname="alice")
        self.bob = Player.objects.create(game_session=self.game, nickname="bob")

    def choice(self, slot, body):
        return slot.kwestion.choices.get(body=body)

    def test_first_vote_shows_and_scores_nothing(self):
        self.game.advance()
        slot = self.slots[0]
        response = self.alice.answer(self.choice(slot, "right").pk)
        self.assertEqual((response.round, response.points_awarded), (1, 0))
        self.bob.answer(self.choice(slot, "wrong").pk)
        self.game.close_kwestion()

        host = snapshot(self.game.pk)
        self.assertEqual(host["phase"], "reveal")
        self.assertEqual(host["peer"], {"round": 1, "same_kwestion": True})
        self.assertEqual(host["reveal_mode"], "hidden")
        self.assertEqual(host["reveal"], [])
        self.assertNotIn("facilitator", host)
        phone = snapshot(self.game.pk, player=self.alice)
        self.assertNotIn("points_awarded", phone["me"])
        self.assertEqual(phone["me"]["score"], 0)

        # Only the facilitator sees how the first vote went.
        private = snapshot(self.game.pk, facilitator=True)["facilitator"]
        counts = {c["body"]: c["count"] for c in private["now"]["choices"]}
        self.assertEqual(counts, {"right": 1, "wrong": 1})
        self.assertEqual(private["now"]["credit_pct"], 50)
        self.assertEqual(private["next_prompt"], "Q1")

    def test_discuss_then_revote_the_same_kwestion(self):
        slot = self.slots[0]
        self.game.advance()
        self.alice.answer(self.choice(slot, "wrong").pk)
        self.bob.answer(self.choice(slot, "wrong").pk)
        self.game.close_kwestion()

        self.assertTrue(self.game.discuss())
        self.assertEqual(self.game.phase, "discuss")
        self.assertFalse(self.game.discuss())
        phone = snapshot(self.game.pk, player=self.alice)
        self.assertEqual(
            phone["me"]["answered_choice_id"], self.choice(slot, "wrong").pk
        )

        self.assertTrue(self.game.revote())
        self.assertEqual((self.game.phase, self.game.round), ("kwestion", 2))
        self.assertFalse(self.game.revote())
        self.assertEqual(
            snapshot(self.game.pk, player=self.alice)["me"]["answered_choice_id"],
            None,
        )
        response = self.alice.answer(self.choice(slot, "right").pk)
        self.assertEqual(response.round, 2)
        self.assertGreater(response.points_awarded, 0)
        self.bob.answer(self.choice(slot, "wrong").pk)
        self.game.close_kwestion()

        host = snapshot(self.game.pk)
        self.assertEqual(host["reveal_mode"], "full")
        rows = {r["id"]: r for r in host["reveal"]}
        right = rows[self.choice(slot, "right").pk]
        self.assertEqual((right["before"], right["count"]), (0, 1))
        private = snapshot(self.game.pk, facilitator=True)["facilitator"]
        self.assertEqual(private["first"]["credit_pct"], 0)
        self.assertEqual(private["now"]["credit_pct"], 50)
        self.assertEqual(
            private["shift"],
            {
                "stayed_right": 0,
                "now_right": 1,
                "now_wrong": 0,
                "stayed_wrong": 1,
                "changed": 1,
            },
        )

        self.game.advance()
        self.assertEqual(
            (self.game.current_position, self.game.round, self.game.phase),
            (1, 1, "kwestion"),
        )

    def test_a_revote_slot_is_the_second_round(self):
        revote = self.slots[1]
        revote.is_revote = True
        revote.save()
        self.assertEqual(
            [s.pk for s in self.kwiz.stops()], [self.slots[0].pk, self.slots[2].pk]
        )

        self.game.advance()
        self.alice.answer(self.choice(self.slots[0], "right").pk)
        self.game.close_kwestion()
        self.game.revote()
        state = snapshot(self.game.pk)
        self.assertEqual(state["kwestion"]["prompt"], "Q1")
        self.assertEqual(
            (state["kwestion"]["number"], state["kwestion"]["total"]), (1, 2)
        )
        self.assertEqual(state["peer"]["same_kwestion"], False)
        # An answer to the first kwestion is no use now.
        self.assertIsNone(self.alice.answer(self.choice(self.slots[0], "right").pk))
        response = self.alice.answer(self.choice(revote, "wrong").pk)
        self.assertEqual((response.kwiz_kwestion, response.round), (revote, 2))
        self.game.close_kwestion()
        private = snapshot(self.game.pk, facilitator=True)["facilitator"]
        self.assertEqual(private["first"]["prompt"], "Q0")
        self.assertEqual(private["shift"]["now_wrong"], 1)
        self.assertNotIn("changed", private["shift"])

        # Next skips the revote slot: it was this kwestion's second round.
        self.game.advance()
        self.assertEqual(self.game.current_position, 2)

    def test_skipping_the_revote(self):
        revote = self.slots[1]
        revote.is_revote = True
        revote.save()
        self.game.advance()
        self.game.close_kwestion()
        self.game.advance()
        self.assertEqual(self.game.current_position, 2)

    def test_a_kwestion_can_opt_out(self):
        slot = self.slots[0]
        slot.peer_instruction = False
        slot.save()
        self.game.advance()
        response = self.alice.answer(self.choice(slot, "right").pk)
        self.assertGreater(response.points_awarded, 0)
        self.game.close_kwestion()
        self.assertIsNone(snapshot(self.game.pk)["peer"])
        self.assertFalse(self.game.discuss())
        self.assertFalse(self.game.revote())

    def test_revote_flag_without_peer_instruction_is_a_normal_kwestion(self):
        kwiz = make_kwiz(kwestions=2)
        second = kwiz.ordered_slots()[1]
        second.is_revote = True
        second.save()
        self.assertEqual(len(kwiz.stops()), 2)


class FacilitatorScreenTests(TestCase):
    def test_only_the_host_can_open_it(self):
        kwiz = make_kwiz(visibility=Kwiz.Visibility.PUBLIC, peer_instruction=True)
        self.client.post(reverse("games:start", args=[kwiz.pk]))
        game = GameSession.objects.get()
        url = reverse("games:facilitate", args=[game.shortcode])
        host = self.client.get(reverse("games:host", args=[game.shortcode]))
        self.assertContains(host, f'data-facilitate-url="{url}"')
        response = self.client.get(url)
        self.assertContains(response, 'data-role="facilitator"')
        self.assertEqual(self.client_class().get(url).status_code, 404)


class PeerInstructionConsumerTests(TransactionTestCase):
    async def connect(self, session_key, shortcode, view=""):
        communicator = WebsocketCommunicator(
            application,
            f"/ws/games/{shortcode}/{view}",
            headers=[
                (b"cookie", f"sessionid={session_key}".encode()),
                (b"origin", b"http://localhost"),
            ],
        )
        connected, _ = await communicator.connect()
        self.assertTrue(connected)
        return communicator

    async def test_vote_discuss_revote(self):
        kwiz = await sync_to_async(make_kwiz)(kwestions=1, peer_instruction=True)
        game = await sync_to_async(GameSession.start_for)(kwiz)
        player = await Player.objects.acreate(game_session=game, nickname="duke")
        host_key = await sync_to_async(session_with)(HOST_TOKENS, game.host_token)
        player_key = await sync_to_async(session_with)(
            PLAYER_TOKENS, player.session_token
        )
        projector = await self.connect(host_key, game.shortcode)
        private = await self.connect(host_key, game.shortcode, "?view=facilitator")
        phone = await self.connect(player_key, game.shortcode)
        state = await private.receive_json_from()
        self.assertEqual(state["role"], "facilitator")
        state = await projector.receive_json_from()
        self.assertEqual(state["role"], "host")
        self.assertNotIn("facilitator", state)
        await phone.receive_json_from()

        async def everyone():
            return [await c.receive_json_from() for c in (projector, private, phone)]

        await private.send_json_to({"action": "start"})
        _, _, state = await everyone()
        wrong = next(c for c in state["kwestion"]["choices"] if c["body"] == "wrong")
        right = next(c for c in state["kwestion"]["choices"] if c["body"] == "right")
        await phone.send_json_to({"action": "answer", "choice_id": wrong["id"]})
        shown, mine, _ = await everyone()
        self.assertEqual((shown["phase"], shown["reveal"]), ("reveal", []))
        self.assertEqual(mine["facilitator"]["now"]["answered"], 1)

        await private.send_json_to({"action": "discuss"})
        shown, _, state = await everyone()
        self.assertEqual(shown["phase"], "discuss")
        # Players can't move the game on.
        await phone.send_json_to({"action": "revote"})
        self.assertTrue(await phone.receive_nothing())

        await projector.send_json_to({"action": "revote"})
        _, _, state = await everyone()
        self.assertEqual((state["phase"], state["peer"]["round"]), ("kwestion", 2))
        await phone.send_json_to({"action": "answer", "choice_id": right["id"]})
        shown, mine, state = await everyone()
        self.assertEqual(shown["phase"], "reveal")
        self.assertGreater(state["me"]["points_awarded"], 0)
        self.assertEqual(mine["facilitator"]["shift"]["now_right"], 1)

        for c in (projector, private, phone):
            await c.disconnect()
