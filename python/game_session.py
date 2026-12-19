from game_engine import GameEngine
from sensor_controller import GameSensorController


class GameSession:
    VALID_PEER_KINDS = ("arduino", "browser")
    VALID_ROLES = ("P1", "P2", "spectator")

    def __init__(self, host_id="host"):
        self.host_id = host_id
        self.reset()

    def reset(self):
        self.game = GameEngine()
        self.sensors = GameSensorController()
        self._phase = "lobby"
        self._peers = {
            self.host_id: {"peer_id": self.host_id, "kind": "arduino", "role": "P1"}
        }
        self._controllers = {self.host_id: self.sensors}

    def reset_match(self):
        self.game = GameEngine()
        self._phase = "lobby"
        self.set_mode("versus-player")

    @property
    def phase(self):
        return self._phase

    @property
    def game_mode(self):
        return self.sensors.game_mode

    def set_mode(self, game_mode):
        for controller in self._controllers.values():
            controller.set_game_mode(game_mode)

    def assign_peer(self, peer_id, kind, preferred_role=None):
        if kind not in self.VALID_PEER_KINDS:
            raise ValueError("Unknown peer kind.")

        if preferred_role is not None and preferred_role not in self.VALID_ROLES:
            raise ValueError("Unknown peer role.")

        role = self._pick_role(peer_id, kind, preferred_role)
        self._peers[peer_id] = {"peer_id": peer_id, "kind": kind, "role": role}
        if kind == "arduino" and peer_id not in self._controllers:
            controller = GameSensorController()
            controller.set_game_mode(self.sensors.game_mode)
            self._controllers[peer_id] = controller
        return self._peers[peer_id]

    def remove_peer(self, peer_id):
        if peer_id == self.host_id:
            return
        self._peers.pop(peer_id, None)
        self._controllers.pop(peer_id, None)

    def peer_role(self, peer_id):
        peer = self._peers.get(peer_id)
        return peer["role"] if peer is not None else None

    def peer_info(self, peer_id):
        peer = self._peers.get(peer_id)
        return dict(peer) if peer is not None else None

    def controller_for(self, peer_id):
        return self._controllers.get(peer_id)

    def start_match(self, seed=None):
        mode = self.sensors.game_mode
        if seed is None:
            self.game = GameEngine()
        else:
            self.game = GameEngine(seed=seed)
        self.set_mode(mode)
        self._phase = "playing"
        return self.game.message()

    def lobby_state(self):
        return {
            "type": "lobby_state",
            "phase": self._phase,
            "game_mode": self.game_mode,
            "peers": [
                dict(self._peers[peer_id]) for peer_id in sorted(self._peers)
            ],
        }

    def _pick_role(self, peer_id, kind, preferred_role):
        taken = {
            peer["role"]
            for existing_id, peer in self._peers.items()
            if existing_id != peer_id and peer["role"] in ("P1", "P2")
        }
        if preferred_role == "spectator":
            return "spectator"
        if preferred_role in ("P1", "P2") and preferred_role not in taken:
            return preferred_role
        if kind == "arduino" and "P2" not in taken:
            return "P2"
        if kind == "arduino" and "P1" not in taken:
            return "P1"
        return "spectator"
