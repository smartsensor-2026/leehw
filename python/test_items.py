import json
import unittest

from game_engine import GameEngine
from game_session import GameSession
from peer_hub import PeerHub


def fire_until_turn(game, turn):
    while game.state["turn"] < turn and game.state["status"] == "player_turn":
        game.fire()


class SupplyDropTests(unittest.TestCase):
    def test_no_supply_on_turn_two(self):
        game = GameEngine(seed=3)
        event = game.fire()
        self.assertEqual(game.state["turn"], 2)
        self.assertIsNone(event["supply_drop"])
        self.assertEqual(game.state["crates"], [])
        self.assertEqual(game.state["next_supply_turn"], 3)

    def test_supply_drops_every_two_turns_on_the_ground(self):
        game = GameEngine(seed=3)
        game.fire()
        event = game.fire()                      # turn 3 starts -> supply
        drop = event["supply_drop"]
        self.assertIsNotNone(drop)
        self.assertIn(drop["item"], GameEngine.ITEM_TYPES)
        self.assertLess(drop["y"], GameEngine.WATER_Y)
        self.assertGreaterEqual(drop["y"], GameEngine.SUPPLY_MIN_Y)   # 땅 위 (공중 섬 아님)
        for player in game.state["players"].values():
            self.assertGreaterEqual(abs(player["x"] - drop["x"]), GameEngine.SUPPLY_SAFE_DISTANCE)
        self.assertEqual(game.state["crates"][0]["id"], drop["id"])
        self.assertEqual(game.state["next_supply_turn"], 5)

    def test_crates_always_land_on_reachable_ground(self):
        for seed in range(1, 40):
            game = GameEngine(seed=seed)
            for _ in range(2):
                game._turn = 2
                drop = game._drop_supply()
                if drop:
                    self.assertGreaterEqual(drop["y"], GameEngine.SUPPLY_MIN_Y, f"seed {seed}")
                    self.assertLess(drop["y"], GameEngine.WATER_Y - 2)

    def test_at_most_two_crates_on_the_map(self):
        game = GameEngine(seed=5)
        for _ in range(8):
            if game.state["status"] != "player_turn":
                break
            game.fire()
        self.assertLessEqual(len(game.state["crates"]), GameEngine.MAX_CRATES)


class PickupTests(unittest.TestCase):
    def setUp(self):
        self.game = GameEngine(seed=1)
        p1 = self.game._players["P1"]
        self.p1 = p1

    def put_crate(self, dx, item):
        crate = {"id": len(self.game._crates) + 100, "x": self.p1["x"] + dx, "y": self.p1["foot"], "item": item}
        self.game._crates.append(crate)
        return crate

    def test_moving_over_a_crate_picks_it_up(self):
        self.put_crate(10, "heal")
        event = self.game.move(1)
        self.assertEqual(event["picked"], ["heal"])
        self.assertEqual(self.game.state["players"]["P1"]["items"], ["heal"])
        self.assertEqual(self.game.state["crates"], [])

    def test_bag_holds_two_and_keeps_order(self):
        self.put_crate(6, "shield")
        self.put_crate(8, "boost")
        self.put_crate(10, "heal")
        self.game.move(1)
        state = self.game.state
        self.assertEqual(state["players"]["P1"]["items"], ["shield", "boost"])
        self.assertEqual(len(state["crates"]), 1)            # full bag -> third crate stays
        self.assertEqual(state["crates"][0]["item"], "heal")

    def test_use_item_uses_the_oldest_first(self):
        self.p1["items"] = ["shield", "heal"]
        event = self.game.use_item()
        self.assertEqual(event["item"], "shield")
        self.assertEqual(event["items"], ["heal"])
        self.assertTrue(self.game.state["players"]["P1"]["shield"])

    def test_use_item_without_items_is_an_error(self):
        with self.assertRaises(ValueError):
            self.game.use_item()


class ItemEffectTests(unittest.TestCase):
    def setUp(self):
        self.game = GameEngine(seed=1)

    def test_heal_restores_40_and_caps_at_100(self):
        p1 = self.game._players["P1"]
        p1["hp"] = 50
        p1["items"] = ["heal", "heal"]
        self.assertEqual(self.game.use_item()["hp"], 90)
        self.assertEqual(self.game.use_item()["hp"], 100)

    def test_shield_blocks_one_hit_completely(self):
        p2 = self.game._players["P2"]
        p2["shield"] = True
        damage, shielded = self.game._apply_blast((p2["x"], p2["foot"] - 8), "P2")
        self.assertEqual(damage["P2"], 0)
        self.assertEqual(shielded, ["P2"])
        self.assertEqual(p2["hp"], 100)
        self.assertFalse(p2["shield"])
        damage, _ = self.game._apply_blast((p2["x"], p2["foot"] - 8), "P2")
        self.assertEqual(damage["P2"], GameEngine.MAX_DAMAGE)  # second hit is not blocked

    def test_boost_adds_50_percent_damage(self):
        p2 = self.game._players["P2"]
        damage, _ = self.game._apply_blast((p2["x"], p2["foot"] - 8), "P2", boosted=True)
        self.assertEqual(damage["P2"], 60)

    def test_boost_is_used_up_by_one_shot(self):
        p1 = self.game._players["P1"]
        p1["boost"] = True
        event = self.game.fire()
        self.assertTrue(event["boosted"])
        self.assertFalse(self.game.state["players"]["P1"]["boost"])

    def test_item_command_through_apply_command(self):
        self.game._players["P1"]["items"] = ["boost"]
        event = self.game.apply_command({"type": "game_command", "action": "item"})["event"]
        self.assertEqual(event["type"], "item_used")
        self.assertTrue(event["boost"])


class HubItemTests(unittest.TestCase):
    def setUp(self):
        self.session = GameSession()
        self.hub = PeerHub(self.session)
        self.sent = []
        self.hub.register_peer("browser-1", self.sent.append, kind="browser", preferred_role="spectator")
        self.hub.handle_message("browser-1", json.dumps({"type": "lobby_start", "seed": 1}))
        self.sent.clear()

    def events(self):
        out = []
        for raw in self.sent:
            packet = json.loads(raw)
            if packet.get("type") == "game_state" and packet.get("event"):
                out.append(packet["event"])
        return out

    def test_local_item_button_uses_item(self):
        self.session.game._players["P1"]["items"] = ["heal"]
        self.session.game._players["P1"]["hp"] = 30
        self.hub.handle_local_item()
        used = [e for e in self.events() if e["type"] == "item_used"]
        self.assertEqual(len(used), 1)
        self.assertEqual(used[0]["hp"], 70)

    def test_item_button_with_empty_bag_sends_error_not_crash(self):
        self.hub.handle_local_item()
        errors = [json.loads(raw) for raw in self.sent if json.loads(raw).get("type") == "game_error"]
        self.assertEqual(len(errors), 1)

    def test_p2_arduino_item_sensor_input_on_p2_turn(self):
        p2_sent = []
        self.hub.handle_message("browser-1", json.dumps({"type": "lobby_settings", "game_mode": "versus-arduino"}))
        self.hub.register_peer("arduino-p2", p2_sent.append, kind="arduino", preferred_role="P2")
        self.hub.handle_message("browser-1", json.dumps({"type": "lobby_start", "seed": 1}))
        self.hub.handle_local_fire()             # P1 shoots -> P2 turn
        self.hub._busy_until = 0
        self.session.game._players["P2"]["items"] = ["shield"]
        self.sent.clear()
        self.hub.handle_message("arduino-p2", json.dumps({"type": "sensor_input", "event": "item"}))
        used = [e for e in self.events() if e["type"] == "item_used"]
        self.assertEqual(len(used), 1)
        self.assertEqual(used[0]["actor"], "P2")


if __name__ == "__main__":
    unittest.main()
