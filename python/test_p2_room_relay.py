import json
import unittest

from p2_room_relay import P2RoomRelay


class FakeBridge:
    def __init__(self, **options):
        self.options = options
        self.connect_callback = None
        self.disconnect_callback = None
        self.message_callback = None
        self.error_callback = None
        self.connected = False
        self.started = False
        self.stopped = False
        self.sent = []

    @property
    def is_connected(self):
        return self.connected

    def on_connect(self, callback):
        self.connect_callback = callback
        return callback

    def on_disconnect(self, callback):
        self.disconnect_callback = callback
        return callback

    def on_message(self, callback):
        self.message_callback = callback
        return callback

    def on_error(self, callback):
        self.error_callback = callback
        return callback

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True
        self.connected = False

    def send(self, data, channel="fast", peer_id=None):
        self.sent.append((json.loads(data), channel, peer_id))

    def connect(self, peer_id="p1-peer"):
        self.connected = True
        self.connect_callback(peer_id)

    def receive(self, data, channel="reliable", peer_id="p1-peer"):
        self.message_callback(data, channel, peer_id)


class P2RoomRelayTests(unittest.TestCase):
    def setUp(self):
        self.bridges = []
        self.browser_messages = []
        self.status_messages = []

        def make_bridge(**options):
            bridge = FakeBridge(**options)
            self.bridges.append(bridge)
            return bridge

        self.relay = P2RoomRelay(
            bridge_factory=make_bridge,
            signaling_url="https://example.test/api/signal",
            forward_to_browser=lambda data, channel, peer_id=None: self.browser_messages.append(
                (json.loads(data), channel, peer_id)
            ),
            send_status=lambda peer_id, data: self.status_messages.append(
                (peer_id, json.loads(data))
            ),
        )

    def _send_local(self, message, peer_id="p2-browser", channel="reliable"):
        return self.relay.handle_local_message(
            peer_id,
            json.dumps(message),
            channel,
        )

    def test_game_room_join_connects_upstream_and_identifies_as_p2_arduino(self):
        handled = self._send_local({
            "type": "game_room_join",
            "host_device_room_id": "P1",
        })

        upstream = self.bridges[0]
        self.assertTrue(handled)
        self.assertTrue(upstream.started)
        self.assertEqual(upstream.options["room_code"], "P1")
        self.assertEqual(self.status_messages[-1], (
            "p2-browser",
            {"type": "game_room_status", "status": "connecting"},
        ))

        upstream.connect()

        self.assertEqual(upstream.sent[0], (
            {"type": "lobby_join", "kind": "arduino", "preferred_role": "P2"},
            "reliable",
            "p1-peer",
        ))
        self.assertEqual(self.status_messages[-1], (
            None,
            {"type": "game_room_status", "status": "connected"},
        ))

    def test_browser_commands_and_authoritative_states_are_relayed(self):
        self._send_local({
            "type": "game_room_join",
            "host_device_room_id": "P1",
        })
        upstream = self.bridges[0]
        upstream.connect()
        command = {"type": "game_command", "action": "fire"}

        self._send_local(command)
        upstream.receive(json.dumps({"type": "game_state", "state": {}}), "fast")
        self._send_local({
            "type": "game_room_join",
            "host_device_room_id": "P1",
        }, peer_id="reconnecting-browser")

        self.assertEqual(upstream.sent[-1], (command, "reliable", None))
        self.assertEqual(self.browser_messages, [
            ({"type": "game_state", "state": {}}, "fast", None),
            ({"type": "game_state", "state": {}}, "fast", "reconnecting-browser"),
        ])

    def test_p2_encoder_input_is_sent_upstream_as_power_sensor_input(self):
        self._send_local({
            "type": "game_room_join",
            "host_device_room_id": "P1",
        })
        upstream = self.bridges[0]
        upstream.connect()

        self.relay.send_sensor_input({
            "type": "sensor_input",
            "event": "power",
            "direction": -1,
        })

        self.assertEqual(upstream.sent[-1], (
            {"type": "sensor_input", "event": "power", "direction": -1},
            "reliable",
            None,
        ))

    def test_invalid_room_code_does_not_create_upstream(self):
        self._send_local({
            "type": "game_room_join",
            "host_device_room_id": "invalid",
        })

        self.assertEqual(self.bridges, [])
        self.assertEqual(self.status_messages[-1], (
            "p2-browser",
            {
                "type": "game_room_status",
                "status": "error",
                "error": "P1 Arduino 연결 코드가 올바르지 않습니다.",
            },
        ))

    def test_switching_host_rooms_stops_old_connection_and_clears_state(self):
        self._send_local({
            "type": "game_room_join",
            "host_device_room_id": "P1",
        })
        first = self.bridges[0]
        first.connect()
        first.receive(json.dumps({"type": "lobby_state", "phase": "lobby"}))

        self._send_local({
            "type": "game_room_join",
            "host_device_room_id": "P2",
        })

        self.assertTrue(first.stopped)
        self.assertEqual(self.bridges[1].options["room_code"], "P2")
        self.assertEqual(self.browser_messages, [
            ({"type": "lobby_state", "phase": "lobby"}, "reliable", None),
        ])


if __name__ == "__main__":
    unittest.main()
