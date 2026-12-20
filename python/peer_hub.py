import json
import time


class PeerHub:
    """Host-Star 멀티 피어 메시지 라우터.

    각 WebRTC 연결은 peer_id와 send_fn(data: str)을 등록하며,
    실제 게임 상태는 단일 GameSession이 관리한다.
    """

    def __init__(self, session):
        self.session = session
        self._senders = {}
        self._state_sequence = 0
        self._sensor_sequences = {}
        # 포탄이 날아가는 동안 입력을 막는 시간 (0이면 막지 않음)
        self.shot_frame_seconds = 0
        self.explosion_seconds = 0
        self._busy_until = 0
        self._was_airborne = False

    def register_peer(self, peer_id, send_fn, kind="browser", preferred_role=None):
        self._senders[peer_id] = send_fn
        peer = self.session.peer_info(peer_id)
        if peer is None:
            peer = self.session.assign_peer(peer_id, kind=kind, preferred_role=preferred_role)
        self.broadcast(self.session.lobby_state())
        self.send_to(peer_id, self.session.game.message())
        return peer

    def unregister_peer(self, peer_id):
        self._senders.pop(peer_id, None)
        self._sensor_sequences.pop(peer_id, None)
        peer = self.session.peer_info(peer_id)
        self.session.remove_peer(peer_id)
        if peer and peer["kind"] == "browser" and not any(
            connected_peer["kind"] == "browser"
            for connected_peer in self.session.lobby_state()["peers"]
        ):
            self.session.reset_match()
        self.broadcast(self.session.lobby_state())

    def send_to(self, peer_id, packet):
        send_fn = self._senders.get(peer_id)
        if send_fn is None:
            return False
        send_fn(self._encode(packet))
        return True

    def broadcast_airborne_state(self):
        """점프 중에는 탱크 높이가 계속 바뀌므로 상태를 주기적으로 보낸다.

        예전에는 점프 순간 한 번만 보내서, 브라우저에는 탱크가 뜨지 않고
        다음 조작이 있을 때 갑자기 위치가 바뀐 것처럼 보였다.
        착지한 직후에도 한 번 더 보낸다.
        """
        if self.session.phase != "playing":
            self._was_airborne = False
            return False
        if self.session.game.airborne():
            self._was_airborne = True
            self.broadcast(self.session.game.message())
            return True
        if self._was_airborne:
            self._was_airborne = False
            self.broadcast(self.session.game.message())
            return True
        return False

    def shot_in_flight(self):
        return time.monotonic() < self._busy_until

    def broadcast(self, packet):
        event = packet.get("event")
        if isinstance(event, dict) and event.get("type") == "shot_resolved":
            flight = (len(event["trace"]) - 1) * self.shot_frame_seconds
            self._busy_until = time.monotonic() + flight + self.explosion_seconds
        encoded = self._encode(packet)
        for send_fn in list(self._senders.values()):
            send_fn(encoded)

    def handle_message(self, peer_id, raw_data):
        try:
            message = json.loads(raw_data)
        except json.JSONDecodeError:
            return False

        if not isinstance(message, dict):
            return False

        msg_type = message.get("type")

        if msg_type == "lobby_join":
            self._handle_lobby_join(peer_id, message)
            return True
        if msg_type in ("lobby_settings", "game_settings"):
            self._handle_settings(peer_id, message)
            return True
        if msg_type == "lobby_start":
            self._handle_lobby_start(peer_id, message)
            return True
        if msg_type == "sensor_input":
            self._handle_sensor_input(peer_id, message)
            return True
        if msg_type == "game_command":
            self._handle_game_command(peer_id, message)
            return True

        return False

    def handle_local_analog(self, x, y, power, now=None):
        self._apply_sensor_analog(self.session.host_id, x, y, power, now=now)

    def handle_local_jump(self):
        self._apply_sensor_action(self.session.host_id, "jump")

    def handle_local_power(self, direction):
        self._apply_sensor_power(self.session.host_id, direction)

    def handle_local_fire(self):
        self._apply_sensor_action(self.session.host_id, "fire")

    def handle_local_item(self):
        self._apply_sensor_action(self.session.host_id, "item")

    def _handle_lobby_join(self, peer_id, message):
        kind = message.get("kind", "browser")
        preferred_role = message.get("preferred_role")
        try:
            self.session.assign_peer(peer_id, kind=kind, preferred_role=preferred_role)
        except ValueError as error:
            self.send_to(peer_id, self._error_packet(error))
            return
        self.broadcast(self.session.lobby_state())

    def _handle_settings(self, peer_id, message):
        game_mode = message.get("game_mode")
        try:
            self.session.set_mode(game_mode)
        except ValueError as error:
            self.send_to(peer_id, self._error_packet(error))
            return
        self.broadcast({"type": "game_settings_ack", "game_mode": game_mode})
        self.broadcast(self.session.lobby_state())

    def _handle_lobby_start(self, peer_id, message):
        if self.session.phase == "playing":
            self.broadcast(self.session.lobby_state())
            self.broadcast(self.session.game.message())
            return
        seed = message.get("seed")
        try:
            packet = self.session.start_match(seed=seed)
        except ValueError as error:
            self.send_to(peer_id, self._error_packet(error))
            return
        self.broadcast(self.session.lobby_state())
        self.broadcast(packet)

    def _handle_sensor_input(self, peer_id, message):
        event = message.get("event")
        if event == "analog":
            sequence = message.get("sequence")
            if sequence is not None:
                if (
                    not isinstance(sequence, int)
                    or isinstance(sequence, bool)
                    or sequence < 0
                ):
                    self.send_to(peer_id, self._error_packet(ValueError("Invalid sensor sequence.")))
                    return
                if sequence <= self._sensor_sequences.get(peer_id, -1):
                    return
                self._sensor_sequences[peer_id] = sequence
            self._apply_sensor_analog(
                peer_id,
                message.get("x"),
                message.get("y"),
                message.get("power"),
            )
            return
        if event == "power":
            self._apply_sensor_power(peer_id, message.get("direction"))
            return
        if event in ("jump", "fire", "item"):
            self._apply_sensor_action(peer_id, event)
            return
        self.send_to(peer_id, self._error_packet(ValueError("Unknown sensor event.")))

    def _handle_game_command(self, peer_id, message):
        if message.get("action") == "restart":
            self._busy_until = 0
            packet = self.session.start_match(seed=self.session.game.seed + 1)
            self.broadcast(self.session.lobby_state())
            self.broadcast(packet)
            return

        if self.shot_in_flight():
            return

        actor = "P2" if self.session.game_mode == "versus-bot" else self.session.peer_role(peer_id)
        if not self.session.sensors.allows_remote_game_command(self.session.game, actor=actor):
            self.send_to(
                peer_id,
                self._error_packet(
                    ValueError("Remote game commands are not allowed for this turn or peer.")
                ),
            )
            return

        try:
            packet = self.session.game.apply_command(message)
        except ValueError as error:
            self.send_to(peer_id, self._error_packet(error))
            return
        self.broadcast(packet)

    def _apply_sensor_analog(self, peer_id, x, y, power, now=None):
        if self.shot_in_flight():
            return
        controller = self.session.controller_for(peer_id)
        if controller is None:
            self.send_to(peer_id, self._error_packet(ValueError("Peer is not an Arduino controller.")))
            return
        bound_player = self._bound_player_for(peer_id)
        try:
            packets = controller.process_analog(
                self.session.game,
                x,
                y,
                power,
                now=now,
                bound_player=bound_player,
            )
        except ValueError as error:
            self.send_to(peer_id, self._error_packet(error))
            return
        for packet in packets:
            self.broadcast(packet)

    def _apply_sensor_power(self, peer_id, direction):
        if self.shot_in_flight():
            return
        controller = self.session.controller_for(peer_id)
        if controller is None:
            self.send_to(peer_id, self._error_packet(ValueError("Peer is not an Arduino controller.")))
            return
        try:
            packet = controller.adjust_power(
                self.session.game,
                direction,
                bound_player=self._bound_player_for(peer_id),
            )
        except ValueError as error:
            self.send_to(peer_id, self._error_packet(error))
            return
        if packet is not None:
            self.broadcast(packet)

    def _apply_sensor_action(self, peer_id, action):
        controller = self.session.controller_for(peer_id)
        if controller is None:
            self.send_to(peer_id, self._error_packet(ValueError("Peer is not an Arduino controller.")))
            return
        if self.shot_in_flight():
            return
        bound_player = self._bound_player_for(peer_id)
        try:
            if action == "jump":
                packet = controller.jump(
                    self.session.game,
                    bound_player=bound_player,
                )
            elif action == "item":
                packet = controller.use_item(
                    self.session.game,
                    bound_player=bound_player,
                )
            else:
                packet = controller.fire(
                    self.session.game,
                    bound_player=bound_player,
                )
        except ValueError as error:
            error_packet = self._error_packet(error)
            if not self.send_to(peer_id, error_packet):
                self.broadcast(error_packet)
            return
        if packet is not None:
            self.broadcast(packet)

    def _bound_player_for(self, peer_id):
        if self.session.game_mode == "versus-arduino":
            return self.session.peer_role(peer_id)
        return None

    def _error_packet(self, error):
        return {
            "type": "game_error",
            "error": str(error),
            "state": self.session.game.state,
        }

    def _encode(self, packet):
        packet_type = packet.get("type")
        if packet_type in ("lobby_state", "game_state"):
            self._state_sequence += 1
            packet = {**packet, "sequence": self._state_sequence}
            if packet_type == "game_state":
                packet["phase"] = self.session.phase
        return json.dumps(packet, separators=(",", ":"))
