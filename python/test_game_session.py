import unittest

from game_session import GameSession


class GameSessionTests(unittest.TestCase):
    def test_reset_starts_a_fresh_match_and_restores_default_sensor_mode(self):
        session = GameSession()
        session.game.fire()
        session.sensors.set_game_mode("versus-bot")
        previous_game = session.game
        previous_sensors = session.sensors

        session.reset()

        self.assertIsNot(session.game, previous_game)
        self.assertIsNot(session.sensors, previous_sensors)
        self.assertEqual(session.game.state["turn"], 1)
        self.assertEqual(session.game.state["active_player"], "P1")
        self.assertEqual(session.game.state["players"]["P1"]["hp"], 100)
        self.assertEqual(session.game.state["players"]["P2"]["hp"], 100)
        self.assertFalse(session.sensors.allows_remote_game_command(session.game))


if __name__ == "__main__":
    unittest.main()
