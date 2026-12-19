import json
import unittest

from game_session import GameSession
from peer_hub import PeerHub


class JumpBroadcastTests(unittest.TestCase):
    def setUp(self):
        self.now = [100.0]
        self.session = GameSession()
        self.hub = PeerHub(self.session)
        self.sent = []
        self.hub.register_peer("browser-1", self.sent.append, kind="browser", preferred_role="spectator")
        self.hub.handle_message("browser-1", json.dumps({"type": "lobby_start", "seed": 1}))
        self.session.game._clock = lambda: self.now[0]
        self.sent.clear()

    def _states(self):
        return [
            json.loads(raw)["state"]
            for raw in self.sent
            if json.loads(raw).get("type") == "game_state"
        ]

    def test_nothing_is_sent_when_no_one_is_jumping(self):
        self.assertFalse(self.hub.broadcast_airborne_state())
        self.assertEqual(self.sent, [])

    def test_states_are_sent_during_jump_and_once_after_landing(self):
        self.hub.handle_local_jump()
        self.sent.clear()

        heights = []
        for _ in range(20):                 # 0.05초씩 1초 동안
            self.now[0] += 0.05
            self.hub.broadcast_airborne_state()
        states = self._states()
        heights = [state["players"]["P1"]["y"] for state in states]

        self.assertGreater(len(states), 5)
        self.assertLess(min(heights), heights[-1])          # 중간에 떠 있었음
        self.assertFalse(states[-1]["players"]["P1"]["airborne"])  # 마지막은 착지 상태

        count = len(self.sent)
        self.now[0] += 0.05
        self.assertFalse(self.hub.broadcast_airborne_state())  # 착지 후에는 더 안 보냄
        self.assertEqual(len(self.sent), count)

    def test_lobby_phase_does_not_broadcast(self):
        self.session.reset_match()
        self.assertFalse(self.hub.broadcast_airborne_state())


if __name__ == "__main__":
    unittest.main()
