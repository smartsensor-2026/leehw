import unittest

from game_engine import GameEngine
from sensor_controller import GameSensorController


class GameSensorControllerTests(unittest.TestCase):
    def test_x_axis_moves_and_repeats_only_after_interval(self):
        game = GameEngine()
        sensors = GameSensorController()

        first = sensors.process_analog(game, 900, 512, 1023, now=0)
        early = sensors.process_analog(game, 900, 512, 1023, now=0.05)
        repeated = sensors.process_analog(game, 900, 512, 1023, now=0.1)

        self.assertEqual(first[0]["event"]["type"], "moved")
        self.assertEqual(game.state["players"]["P1"]["x"], 96)
        self.assertEqual(early, [])
        self.assertEqual(repeated[0]["event"]["type"], "moved")

    def test_positive_y_aims_up_and_potentiometer_sets_power(self):
        game = GameEngine()
        sensors = GameSensorController()

        packets = sensors.process_analog(game, 512, 900, 0, now=0)

        self.assertEqual(
            [packet["event"]["type"] for packet in packets],
            ["aim_changed", "power_changed"],
        )
        self.assertEqual(game.state["players"]["P1"]["angle"], 34)
        self.assertEqual(game.state["players"]["P1"]["power"], 0)

    def test_jump_and_fire_sensor_events_use_current_player(self):
        now = [0.0]
        game = GameEngine(clock=lambda: now[0])
        sensors = GameSensorController()

        jump = sensors.jump(game)
        now[0] = GameEngine.JUMP_DURATION_SECONDS
        shot = sensors.fire(game)

        self.assertEqual(jump["event"]["type"], "jumped")
        self.assertEqual(jump["event"]["actor"], "P1")
        self.assertEqual(shot["event"]["type"], "shot_resolved")
        self.assertEqual(shot["event"]["actor"], "P1")

    def test_encoder_power_changes_five_percent_and_respects_bound_player(self):
        game = GameEngine()
        sensors = GameSensorController()

        p1_packet = sensors.adjust_power(game, -1)
        game.fire()
        sensors.set_game_mode("versus-arduino")
        wrong_player_packet = sensors.adjust_power(game, 1, bound_player="P1")
        p2_packet = sensors.adjust_power(game, -1, bound_player="P2")

        self.assertEqual(p1_packet["event"]["actor"], "P1")
        self.assertEqual(p1_packet["event"]["power"], 95)
        self.assertIsNone(wrong_player_packet)
        self.assertEqual(p2_packet["event"]["actor"], "P2")
        self.assertEqual(p2_packet["event"]["power"], 95)

    def test_analog_aim_remains_available_without_potentiometer_power(self):
        game = GameEngine()
        sensors = GameSensorController()

        packets = sensors.process_analog(game, 512, 900, None, now=0)

        self.assertEqual(packets[0]["event"]["type"], "aim_changed")
        self.assertEqual(packets[0]["event"]["angle"], 34)
        self.assertEqual(game.state["players"]["P1"]["power"], 100)

    def test_bot_turn_ignores_sensor_events_but_allows_remote_commands(self):
        game = GameEngine()
        sensors = GameSensorController()
        self.assertFalse(sensors.allows_remote_game_command(game))
        game.fire()
        sensors.set_game_mode("versus-bot")

        packets = sensors.process_analog(game, 900, 100, 0, now=0)

        self.assertEqual(packets, [])
        self.assertIsNone(sensors.jump(game))
        self.assertIsNone(sensors.fire(game))
        self.assertTrue(sensors.allows_remote_game_command(game))

    def test_remote_commands_are_not_allowed_in_player_mode_or_on_p1_turn(self):
        game = GameEngine()
        sensors = GameSensorController()
        sensors.set_game_mode("versus-bot")

        self.assertFalse(sensors.allows_remote_game_command(game))
        game.fire()
        self.assertTrue(sensors.allows_remote_game_command(game))

        sensors.set_game_mode("versus-player")
        self.assertFalse(sensors.allows_remote_game_command(game))

    def test_rejects_out_of_range_analog_values(self):
        sensors = GameSensorController()

        with self.assertRaises(ValueError):
            sensors.process_analog(GameEngine(), 1024, 512, 512, now=0)

class EncoderAndKeyboardTests(unittest.TestCase):
    def test_encoder_steps_and_keyboard_power_add_up(self):
        game = GameEngine()
        sensors = GameSensorController()

        sensors.adjust_power(game, -1)
        game.adjust_power(-20)
        sensors.process_analog(game, 512, 512, None, now=0.0)
        sensors.adjust_power(game, 1)

        self.assertEqual(game.state["players"]["P1"]["power"], 80)


if __name__ == "__main__":
    unittest.main()
