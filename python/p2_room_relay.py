import json
import re


class P2RoomRelay:
    FORWARDED_MESSAGE_TYPES = {
        "game_command",
        "game_settings",
        "lobby_settings",
        "lobby_start",
    }

    def __init__(self, bridge_factory, signaling_url, forward_to_browser, send_status):
        self.bridge_factory = bridge_factory
        self.signaling_url = signaling_url
        self.forward_to_browser = forward_to_browser
        self.send_status = send_status
        self.upstream = None
        self.room_code = None
        self._latest_states = []

    @property
    def is_connected(self):
        return self.upstream is not None and self.upstream.is_connected

    def handle_local_message(self, peer_id, raw_data, channel):
        try:
            message = json.loads(raw_data)
        except json.JSONDecodeError:
            return False
        if not isinstance(message, dict):
            return False

        message_type = message.get("type")
        if message_type == "lobby_join":
            return True
        if message_type == "game_room_join":
            room_code = message.get("host_device_room_id")
            if not isinstance(room_code, str) or not re.fullmatch(r"[A-Z0-9]{2}", room_code):
                self._send_status(peer_id, "error", "P1 Arduino 연결 코드가 올바르지 않습니다.")
                return True
            try:
                self.join_room(room_code)
            except (OSError, ValueError) as error:
                self._stop_upstream()
                self._send_status(peer_id, "error", str(error))
                return True
            self._send_status(peer_id, "connected" if self.is_connected else "connecting")
            if self.is_connected:
                self._replay_latest_states(peer_id)
            return True

        if message_type in self.FORWARDED_MESSAGE_TYPES:
            if not self.is_connected:
                self._send_status(peer_id, "error", "P1 Arduino에 연결되지 않았습니다.")
                return True
            self.upstream.send(raw_data, channel=channel)
            return True

        return False

    def join_room(self, room_code):
        if self.room_code == room_code:
            return

        self._stop_upstream()
        self._latest_states = []
        upstream = self.bridge_factory(
            signaling_url=self.signaling_url,
            auto_reconnect=True,
            room_code=room_code,
        )
        self.upstream = upstream
        self.room_code = room_code
        upstream.on_connect(
            lambda peer_id, bridge=upstream: self._on_connect(bridge, peer_id)
        )
        upstream.on_disconnect(
            lambda peer_id, bridge=upstream: self._on_disconnect(bridge, peer_id)
        )
        upstream.on_message(
            lambda data, channel, peer_id, bridge=upstream: self._on_message(
                bridge, data, channel, peer_id
            )
        )
        upstream.on_error(
            lambda error, bridge=upstream: self._on_error(bridge, error)
        )
        try:
            upstream.start()
        except (OSError, ValueError):
            self._stop_upstream()
            raise

    def send_sensor_input(self, packet, channel="reliable"):
        if self.is_connected:
            self.upstream.send(
                json.dumps(packet, separators=(",", ":")),
                channel=channel,
            )

    def stop(self):
        self._stop_upstream()

    def _stop_upstream(self):
        upstream = self.upstream
        self.upstream = None
        self.room_code = None
        if upstream is not None:
            upstream.stop()

    def _on_connect(self, upstream, peer_id):
        if upstream is not self.upstream:
            return
        upstream.send(
            json.dumps({
                "type": "lobby_join",
                "kind": "arduino",
                "preferred_role": "P2",
            }, separators=(",", ":")),
            channel="reliable",
            peer_id=peer_id,
        )
        self._send_status(None, "connected")
        self._replay_latest_states()

    def _on_disconnect(self, upstream, peer_id):
        if upstream is self.upstream:
            self._send_status(None, "connecting", "P1 Arduino 연결이 끊겼습니다. 재연결 중입니다.")

    def _on_message(self, upstream, data, channel, peer_id):
        if upstream is not self.upstream:
            return
        try:
            message = json.loads(data)
        except json.JSONDecodeError:
            message = None
        if isinstance(message, dict) and message.get("type") in ("lobby_state", "game_state"):
            self._latest_states = [(data, channel)]
        self.forward_to_browser(data, channel)

    def _on_error(self, upstream, error):
        if upstream is self.upstream:
            self._send_status(None, "error", error)

    def _replay_latest_states(self, peer_id=None):
        for data, channel in self._latest_states:
            self.forward_to_browser(data, channel, peer_id)

    def _send_status(self, peer_id, status, error=None):
        message = {"type": "game_room_status", "status": status}
        if error:
            message["error"] = error
        self.send_status(peer_id, json.dumps(message, separators=(",", ":")))
