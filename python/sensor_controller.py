import time


class GameSensorController:
    CENTER = 512
    DEAD_ZONE = 80
    ANALOG_MAX = 1023
    AXIS_REPEAT_SECONDS = 0.1
    POWER_STEP = 5
    GAME_MODES = ("versus-player", "versus-bot", "versus-arduino")
    PLAYER_IDS = ("P1", "P2")
    keyboard_play = False

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._game_mode = "versus-player"
        self._axis_directions = {"move": 0, "aim": 0}
        self._axis_times = {"move": None, "aim": None}

    @property
    def game_mode(self):
        return self._game_mode

    def set_game_mode(self, game_mode):
        if game_mode not in self.GAME_MODES:
            raise ValueError("Unknown game mode.")
        self._game_mode = game_mode
        self._reset_axis_inputs()

    def allows_remote_game_command(self, game, actor=None):
        state = game.state
        if state["status"] != "player_turn" or state["active_player"] is None:
            return False
        if self._game_mode == "versus-player" and self.keyboard_play:  # 키보드로 현재 차례 조작
            return True
        if self._game_mode == "versus-bot":
            return state["active_player"] == "P2" and (actor is None or actor == "P2")
        if self._game_mode == "versus-arduino":
            return actor in self.PLAYER_IDS and state["active_player"] == actor
        return False

    def process_analog(self, game, x, y, power, now=None, bound_player=None):
        self._validate_analog_value(x, "X axis")
        self._validate_analog_value(y, "Y axis")
        if power is not None:
            self._validate_analog_value(power, "Power")

        state = game.state
        if not self._can_control_turn(state, bound_player):
            self._reset_axis_inputs()
            return []

        now = self._clock() if now is None else now
        move_direction = self._axis_direction(x)
        aim_direction = self._axis_direction(y)
        packets = []

        if self._axis_action_due("move", move_direction, now):
            packets.append(
                game.apply_command({
                    "type": "game_command",
                    "action": "move",
                    "direction": move_direction,
                })
            )

        if self._axis_action_due("aim", aim_direction, now):
            packets.append(
                game.apply_command({
                    "type": "game_command",
                    "action": "aim",
                    "delta": aim_direction,
                })
            )

        active_player = game.state["active_player"]
        if active_player is not None and power is not None:
            current_power = game.state["players"][active_player]["power"]
            target_power = self._power_from_analog(power)
            if target_power != current_power:
                packets.append(
                    game.apply_command({
                        "type": "game_command",
                        "action": "power",
                        "delta": target_power - current_power,
                    })
                )

        return packets

    def jump(self, game, bound_player=None):
        state = game.state
        if not self._can_control_turn(state, bound_player):
            return None

        player = state["players"][state["active_player"]]
        return game.apply_command({
            "type": "game_command",
            "action": "jump",
            "direction": player["facing"],
        })

    def adjust_power(self, game, direction, bound_player=None):
        if type(direction) is not int or direction not in (-1, 1):
            raise ValueError("Power direction must be -1 or 1.")
        if not self._can_control_turn(game.state, bound_player):
            return None
        return game.apply_command({
            "type": "game_command",
            "action": "power",
            "delta": direction * self.POWER_STEP,
        })

    def fire(self, game, bound_player=None):
        state = game.state
        if not self._can_control_turn(state, bound_player):
            return None

        return game.apply_command({
            "type": "game_command",
            "action": "fire",
        })

    def use_item(self, game, bound_player=None):
        state = game.state
        if not self._can_control_turn(state, bound_player):
            return None
        return game.apply_command({
            "type": "game_command",
            "action": "item",
        })

    def _can_control_turn(self, state, bound_player=None):
        if state["status"] != "player_turn" or state["active_player"] is None:
            return False
        if self._is_bot_turn(state):
            return False
        if self._game_mode == "versus-arduino" and bound_player is not None:
            return state["active_player"] == bound_player
        return True

    def _is_bot_turn(self, state):
        return (
            self._game_mode == "versus-bot"
            and state["active_player"] == "P2"
        )

    def _axis_action_due(self, axis, direction, now):
        if direction == 0:
            self._axis_directions[axis] = 0
            self._axis_times[axis] = None
            return False

        if (
            direction != self._axis_directions[axis]
            or self._axis_times[axis] is None
            or now - self._axis_times[axis] >= self.AXIS_REPEAT_SECONDS
        ):
            self._axis_directions[axis] = direction
            self._axis_times[axis] = now
            return True
        return False

    def _axis_direction(self, value):
        if value > self.CENTER + self.DEAD_ZONE:
            return 1
        if value < self.CENTER - self.DEAD_ZONE:
            return -1
        return 0

    def _power_from_analog(self, value):
        scaled_power = value * 100 / self.ANALOG_MAX
        quantized_power = int(
            (scaled_power + self.POWER_STEP / 2) // self.POWER_STEP
        ) * self.POWER_STEP
        return min(100, quantized_power)

    def _validate_analog_value(self, value, name):
        if type(value) is not int or not 0 <= value <= self.ANALOG_MAX:
            raise ValueError(f"{name} must be an integer from 0 to 1023.")

    def _reset_axis_inputs(self):
        self._axis_directions = {"move": 0, "aim": 0}
        self._axis_times = {"move": None, "aim": None}
