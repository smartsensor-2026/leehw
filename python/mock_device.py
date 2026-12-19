import argparse
import json
import sys

from game_engine import GameEngine
from sensor_controller import GameSensorController


INTERACTIVE_COMMANDS = {
    "left": {"action": "move", "direction": -1},
    "right": {"action": "move", "direction": 1},
    "jump-left": {"action": "jump", "direction": -1},
    "jump-right": {"action": "jump", "direction": 1},
    "aim-left": {"action": "aim", "delta": -1},
    "aim-right": {"action": "aim", "delta": 1},
    "power-down": {"action": "power", "delta": -5},
    "power-up": {"action": "power", "delta": 5},
    "fire": {"action": "fire"},
}


def emit(packet):
    print(json.dumps(packet, separators=(",", ":")), flush=True)


def apply_server_input(game, sensors, command):
    if not isinstance(command, dict):
        raise ValueError("Command must be a JSON object.")

    if command.get("type") in ("game_settings", "lobby_settings"):
        game_mode = command.get("game_mode")
        sensors.set_game_mode(game_mode)
        return [{"type": "game_settings_ack", "game_mode": game_mode}]

    if command.get("type") == "sensor_input":
        sensor = command.get("sensor")
        if sensor == "analog":
            return sensors.process_analog(
                game,
                command.get("x"),
                command.get("y"),
                command.get("power"),
            )
        if sensor == "jump":
            packet = sensors.jump(game)
        elif sensor == "fire":
            packet = sensors.fire(game)
        else:
            raise ValueError(f"Unknown sensor input: {sensor!r}.")
        return [packet] if packet is not None else []

    if command.get("type") == "game_command":
        if not sensors.allows_remote_game_command(game):
            raise ValueError("Remote game commands are reserved for the P2 bot.")
        return [game.apply_command(command)]

    raise ValueError(f"Unknown input type: {command.get('type')!r}.")


def run_server(seed, wait_for_start=False, omit_start_lobby_state=False):
    game = GameEngine(seed=seed)
    sensors = GameSensorController()
    if wait_for_start:
        emit({
            "type": "lobby_state",
            "phase": "lobby",
            "game_mode": sensors.game_mode,
            "peers": [],
        })
    else:
        emit(game.message())

    for line in sys.stdin:
        try:
            command = json.loads(line)
            if (
                wait_for_start
                and isinstance(command, dict)
                and command.get("type") == "lobby_start"
            ):
                game = GameEngine(seed=seed)
                if not omit_start_lobby_state:
                    emit({
                        "type": "lobby_state",
                        "phase": "playing",
                        "game_mode": sensors.game_mode,
                        "peers": [],
                    })
                game_state = game.message()
                game_state["phase"] = "playing"
                packets = [game_state]
            else:
                packets = apply_server_input(game, sensors, command)
        except (json.JSONDecodeError, ValueError) as error:
            packets = [{
                "type": "game_error",
                "error": str(error),
                "state": game.state,
            }]
        for packet in packets:
            emit(packet)


def run_interactive(seed):
    game = GameEngine(seed=seed)
    print(
        "Mock Arduino ready. Commands: left, right, jump-left, jump-right, "
        "aim-left, aim-right, power-down, power-up, fire, q."
    )
    print(json.dumps(game.message(), indent=2))

    while game.state["status"] == "player_turn":
        command_name = input(
            f"{game.state['active_player']} turn {game.state['turn']}> "
        ).strip().lower()
        if command_name == "q":
            return

        action = INTERACTIVE_COMMANDS.get(command_name)
        if action is None:
            print("Unknown command.")
            continue

        try:
            packet = game.apply_command(
                {"type": "game_command", **action}
            )
        except ValueError as error:
            print(f"Invalid action: {error}")
            continue
        print(json.dumps(packet, indent=2))

    winner = game.state["winner"]
    print(f"Result: {winner if winner else 'draw'}")


def main():
    parser = argparse.ArgumentParser(description="Mock Arduino game device")
    parser.add_argument(
        "--server",
        action="store_true",
        help="read game_command JSON Lines from stdin and emit game state JSON Lines",
    )
    parser.add_argument(
        "--wait-for-start",
        action="store_true",
        help="wait for a lobby_start command before emitting the initial game state",
    )
    parser.add_argument(
        "--omit-start-lobby-state",
        action="store_true",
        help="test that a playing game_state can advance the client without lobby_state",
    )
    parser.add_argument("--seed", type=int, default=GameEngine.DEFAULT_SEED)
    args = parser.parse_args()

    if args.server:
        run_server(
            args.seed,
            wait_for_start=args.wait_for_start,
            omit_start_lobby_state=args.omit_start_lobby_state,
        )
    else:
        run_interactive(args.seed)


if __name__ == "__main__":
    main()
