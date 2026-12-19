# Python game prototype

`game_engine.py` is the authoritative game rules engine. It generates
a seeded destructible terrain profile, handles movement and jumping, simulates
projectile trajectories, applies blast damage, and ends the match on a win or
draw. Jumping is a 700 ms vertical hop; horizontal input during the hop can
cross terrain higher than the normal walking limit, up to the jump's height.
`sensor_controller.py` maps Arduino sensor samples to game actions:

- A0 joystick X: movement (center 512, dead zone ±80)
- A1 joystick Y: aim (center 512, dead zone ±80)
- D4 rotary encoder CLK and D5 DT: power (clockwise +5%, counter-clockwise -5% per detent)
- D2 shock sensor: fire
- D3 active-low button: jump

The sketch fires on the shock sensor's rising edge without requiring a hold,
then ignores further rising edges for 300 ms. Accepted sensor events are logged
by the Arduino app.

The host Arduino owns the game session. Multiple browser clients and the P2
Arduino can join the same room; each browser displays the same game state.
The P2 Arduino sends its sensor input to the host, which accepts it only during
the P2 turn in `versus-arduino` mode.
P2 analog samples use the unordered fast channel with sequence numbers, so the
host ignores late samples instead of applying stale controls.
When the last browser disconnects, the host returns the match to the lobby while
keeping connected Arduino peers registered.

Run the same app (same `app.yaml`, `DEVICE_ROLE=P1`) on both Arduino boards.
A board starts as the host (P1). When its browser sends `game_room_join` with
another board's device code, that board switches itself to P2 and relays its
sensor input to the host, so no per-board setting is needed. Setting
`DEVICE_ROLE=P2` still forces a board to start as P2.

1. Connect the P1 browser to the P1 Arduino's two-character device code.
2. Connect the P2 browser to the P2 Arduino's separate two-character device
   code.
3. In the P1 browser, create a game lobby and share its four-character code.
4. Enter that game lobby code in the P2 browser. The P2 browser sends the
   host's device code to its local P2 Arduino, which opens a second WebRTC
   connection to P1 and relays P2 inputs and authoritative game state.
5. Select `versus-arduino` and start the match from the P1 browser.

`remote_arduino.py` is retained for older deployments; new deployments should
use `main.py` on both boards.

Run the mock device interactively from this directory:

```powershell
python mock_device.py
```

Enter `left`, `right`, `jump-left`, `jump-right`, `aim-left`, `aim-right`,
`power-down`, `power-up`, or `fire`. Enter `q` to quit.

The local E2E runner starts the mock Arduino as a JSON Lines process:

```powershell
python mock_device.py --server --seed 1
```

The process emits an initial state and accepts `game_settings`, `sensor_input`
(`analog`, `power`, `jump`, or `fire`), and bot `game_command` JSON Lines on
stdin. Analog sensor messages contain raw `x`, `y`, and optional `power` values
from 0 to 1023.
Run the Python tests with:

```powershell
python -m unittest discover -s . -p 'test_*.py'
```
