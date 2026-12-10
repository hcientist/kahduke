from urllib.parse import parse_qs

from asgiref.sync import async_to_sync
from channels.generic.websocket import JsonWebsocketConsumer

from kwizzes.access import can_host_game, player_for

from .models import GameSession, Player
from .state import snapshot


def group_name(game_id):
    return f"game_{game_id}"


def broadcast_update(game_id):
    """Tell every screen in a game to refresh its snapshot."""
    from channels.layers import get_channel_layer

    async_to_sync(get_channel_layer().group_send)(
        group_name(game_id), {"type": "game.update"}
    )


class GameConsumer(JsonWebsocketConsumer):
    """One socket per screen. The URL picks the game; the session decides
    whether this screen is the host, a player, or neither (rejected).

    Host sends:   {"action": "start" | "close" | "next" | "end"}, and for
                  peer instruction "discuss" and "revote".
    Player sends: {"action": "answer", "choice_id": <id>}
    In a challenge, players also send "begin" and "timeout", and the host
    only "end".
    Server sends: the snapshot from games.state, after every change.

    A host socket opened with ?view=facilitator is the private facilitator
    screen, which also gets live counts and the right answers.
    """

    def connect(self):
        shortcode = self.scope["url_route"]["kwargs"]["shortcode"]
        game = GameSession.objects.active().filter(shortcode=shortcode).first()
        if game is None:
            # Finished games have no live screens; their codes may be reused.
            game = GameSession.objects.filter(shortcode=shortcode).first()
        if game is None:
            self.close(code=4004)
            return

        self.game_id = game.pk
        self.is_host = can_host_game(self.scope, game)
        query = parse_qs(self.scope.get("query_string", b"").decode())
        self.is_facilitator = self.is_host and query.get("view") == ["facilitator"]
        self.player = None if self.is_host else player_for(self.scope, game)
        if not self.is_host and self.player is None:
            self.close(code=4003)
            return

        async_to_sync(self.channel_layer.group_add)(
            group_name(self.game_id), self.channel_name
        )
        self.accept()
        if self.player is not None and game.is_challenge and self.player.catch_up():
            broadcast_update(self.game_id)
        self.send_snapshot()

    def disconnect(self, close_code):
        if hasattr(self, "game_id"):
            async_to_sync(self.channel_layer.group_discard)(
                group_name(self.game_id), self.channel_name
            )

    def receive_json(self, content, **kwargs):
        action = content.get("action")
        game = GameSession.objects.get(pk=self.game_id)
        if game.is_challenge:
            if self.challenge_action(action, content):
                broadcast_update(self.game_id)
            return
        if self.is_host:
            changed = self.host_action(action)
        elif action == "answer":
            changed = self.player_answer(content.get("choice_id"))
        else:
            changed = False
        if changed:
            broadcast_update(self.game_id)

    def host_action(self, action):
        game = GameSession.objects.get(pk=self.game_id)
        match (action, game.phase):
            case ("start", "lobby") if game.players.exists():
                game.advance()
            case ("close", "kwestion"):
                game.close_kwestion()
            case ("next", "reveal" | "discuss"):
                game.advance()
            case ("discuss", _):
                return game.discuss()
            case ("revote", _):
                return game.revote()
            case ("end", phase) if phase != "finished":
                game.end()
            case _:
                return False
        return True

    def challenge_action(self, action, content):
        if self.is_host:
            game = GameSession.objects.get(pk=self.game_id)
            if action == "end" and game.phase != "finished":
                game.end()
                return True
            return False
        player = Player.objects.get(pk=self.player.pk)
        match action:
            case "begin":
                return player.begin()
            case "answer":
                choice_id = content.get("choice_id")
                if not isinstance(choice_id, int):
                    return False
                return player.answer_challenge(choice_id) is not None
            case "timeout":
                return player.answer_challenge(None) is not None
        return False

    def player_answer(self, choice_id):
        player = Player.objects.get(pk=self.player.pk)
        if player.answer(choice_id) is None:
            return False
        # Close the kwestion early once everyone has answered.
        game = GameSession.objects.get(pk=self.game_id)
        slot = game.answer_slot()
        answered = slot.responses.filter(round=game.round).count() if slot else 0
        if slot and answered >= game.players.count():
            game.close_kwestion()
        return True

    def game_update(self, event):
        self.send_snapshot()

    def send_snapshot(self):
        role = "player"
        if self.is_host:
            role = "facilitator" if self.is_facilitator else "host"
        self.send_json(
            {"role": role}
            | snapshot(
                self.game_id, player=self.player, facilitator=self.is_facilitator
            )
        )
