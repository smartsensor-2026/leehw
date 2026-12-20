import atexit
import json
import os
import threading
import time
from arduino.app_utils import App, Bridge
from game_engine import GameEngine
from game_session import GameSession
from peer_hub import PeerHub
from p2_room_relay import P2RoomRelay
from sensor_controller import GameSensorController
from webrtc import WebRTCBridge

SIGNALING_URL = os.getenv(
    "SIGNALING_URL",
    "https://rhythm-game-client.vercel.app/api/signal",
)
CONFIGURED_ROLE = os.getenv("DEVICE_ROLE", "P1").strip().upper()

if CONFIGURED_ROLE not in ("P1", "P2"):
    raise ValueError("DEVICE_ROLE must be P1 or P2.")

# 보드 역할
#  - P1: 게임을 직접 운영하는 호스트 보드 (기본값)
#  - P2: 다른 보드(P1)의 게임에 참가해서 센서 입력을 보내는 보드
# 두 보드에 같은 app.yaml(DEVICE_ROLE=P1)을 올려도 된다.
# P1 보드라도 자기 브라우저가 다른 보드의 코드로 'game_room_join'을 보내면
# 그 순간 P2로 전환한다. (예전에는 DEVICE_ROLE=P2로 바꾸지 않으면
# 참가 요청이 아무 메시지 없이 무시되어 P2 보드가 접속하지 못했다.)
device_role = CONFIGURED_ROLE

# 브리지 콜백(WebRTC 수신 스레드)과 MCU 센서 콜백(Bridge 스레드)이
# 동시에 게임 상태를 바꾸지 않도록 하나의 잠금으로 보호한다.
state_lock = threading.RLock()

session = GameSession()
hub = PeerHub(session)
# 웹 화면의 포탄 애니메이션 시간과 같게 (GameCanvas.tsx)
hub.shot_frame_seconds = 0.04
hub.explosion_seconds = 0.45
connected_peers = set()
hub_peers = set()            # 이 보드의 게임(hub)에 등록된 피어
sensor_sample_sequence = 0
SENSORS_ENABLED = True   # False면 조이스틱/엔코더 값을 무시
KEYBOARD_PLAY = True     # 핫시트에서도 노트북 키보드로 조작
UNLIMITED_JUMP = False   # 테스트용: True면 점프 횟수 제한 없음
GameSensorController.keyboard_play = KEYBOARD_PLAY
GameEngine.unlimited_jump = UNLIMITED_JUMP

bridge = WebRTCBridge(
    signaling_url=SIGNALING_URL,
    auto_reconnect=True,
)


def is_p2():
    return device_role == "P2"


def send_to_browser(peer_id, payload):
    packet = json.loads(payload)
    channel = "reliable"
    event = packet.get("event")
    if (
        packet.get("type") == "game_state"
        and isinstance(event, dict)
        and event.get("type") in ("moved", "aim_changed", "power_changed")
    ):
        channel = "fast"
    airborne_tick = packet.get("type") == "game_state" and event is None and any(
        player.get("airborne") for player in packet.get("state", {}).get("players", {}).values()
    )
    if not airborne_tick and (packet.get("type") == "lobby_state" or (
        packet.get("type") == "game_state" and event is None
    )):
        print(
            f"[WebRTC:{peer_id} ->] {packet.get('type')} "
            f"phase={packet.get('phase', 'unknown')} "
            f"sequence={packet.get('sequence', 'unknown')} channel={channel}"
        )
    bridge.send(payload, channel=channel, peer_id=peer_id)


def relay_to_local_browsers(payload, channel, peer_id=None):
    peer_ids = [peer_id] if peer_id else list(connected_peers)
    for target_peer_id in peer_ids:
        if target_peer_id in connected_peers:
            bridge.send(payload, channel=channel, peer_id=target_peer_id)


def send_room_status(peer_id, payload):
    # P2 연결 진행 상황을 콘솔(Python 탭)에도 남긴다
    try:
        status = json.loads(payload)
        print(
            f"[P2 Relay] status={status.get('status')} "
            f"room={relay.room_code} {status.get('error', '')}".rstrip()
        )
    except (ValueError, AttributeError):
        pass
    relay_to_local_browsers(payload, "reliable", peer_id=peer_id)


relay = P2RoomRelay(
    bridge_factory=WebRTCBridge,
    signaling_url=SIGNALING_URL,
    forward_to_browser=relay_to_local_browsers,
    send_status=send_room_status,
)
atexit.register(relay.stop)


def register_hub_peer(peer_id):
    hub_peers.add(peer_id)
    hub.register_peer(
        peer_id,
        lambda payload, target=peer_id: send_to_browser(target, payload),
        kind="browser",
        preferred_role="spectator",
    )


def switch_to_p2(reason):
    """P1으로 시작한 보드를 P2(참가자)로 전환한다."""
    global device_role
    if is_p2():
        return
    device_role = "P2"
    print(f"[Role] P1 -> P2 전환: {reason}")
    # 이 보드에서 돌던 로컬 게임은 더 이상 브라우저에 보내지 않는다
    for peer_id in list(hub_peers):
        hub.unregister_peer(peer_id)
    hub_peers.clear()


def is_room_join(data):
    try:
        message = json.loads(data)
    except json.JSONDecodeError:
        return None
    if isinstance(message, dict) and message.get("type") == "game_room_join":
        return message
    return None


@bridge.on_ready
def on_ready(code: str):
    print(f"[WebRTC] Room Ready: {code}  (role={device_role})")
    Bridge.call("show_room_code", code)


def show_on_matrix(text):
    # MCU 호출은 잠금 밖에서 한다 (MCU가 센서 값을 보내며 기다리는 중이면 서로 막힐 수 있음)
    Bridge.call("show_room_code", text)


@bridge.on_connect
def on_connect(peer_id: str):
    with state_lock:
        connected_peers.add(peer_id)
        print(f"[WebRTC:{peer_id}] Connected (role={device_role})")
        if is_p2():
            relay._replay_latest_states(peer_id)
            display = "P2"
        else:
            register_hub_peer(peer_id)
            display = "OK"
    show_on_matrix(display)


@bridge.on_disconnect
def on_disconnect(peer_id: str):
    with state_lock:
        connected_peers.discard(peer_id)
        print(f"[WebRTC:{peer_id}] Disconnected")
        if peer_id in hub_peers:
            hub_peers.discard(peer_id)
            hub.unregister_peer(peer_id)
        display = bridge.room_code if not connected_peers else None
    if display:
        show_on_matrix(display)


@bridge.on_message
def on_message(data: str, channel: str, peer_id: str):
    if channel != "fast":
        print(f"[WebRTC:{peer_id} <-] ({channel}) {data}")
    switched = False
    with state_lock:
        join = is_room_join(data)
        if join is not None and not is_p2():
            target = join.get("host_device_room_id")
            if isinstance(target, str) and target.upper() == (bridge.room_code or "").upper():
                # 자기 보드 코드로 참가 요청: 호스트 그대로 유지 (예전 동작과 같음)
                print("[Role] 자기 보드 코드로 들어온 참가 요청은 무시합니다 (P1 유지).")
                return
            # 다른 보드의 게임에 참가 요청 → 이 보드는 P2가 된다
            switch_to_p2(f"브라우저가 {target} 보드의 게임 참가를 요청함")
            switched = True

        if is_p2():
            handled = relay.handle_local_message(peer_id, data, channel)
        else:
            handled = hub.handle_message(peer_id, data)
    if switched:
        show_on_matrix("P2")
    if handled:
        return
    Bridge.call("on_web_cmd", data)


def local_ready():
    """이 보드의 센서 입력을 받을 준비가 되었는지"""
    if is_p2():
        return relay.is_connected
    return bridge.is_connected


last_joystick_log = 0.0
JOYSTICK_LOG_SECONDS = 2.0   # 조이스틱 원래 값을 콘솔에 찍는 간격 (0이면 끔)


def log_joystick(sample):
    """손을 뗐을 때 x, y가 512 근처인지 콘솔에서 확인하는 용도"""
    global last_joystick_log
    now = time.monotonic()
    if JOYSTICK_LOG_SECONDS <= 0 or now - last_joystick_log < JOYSTICK_LOG_SECONDS:
        return
    last_joystick_log = now
    print(
        f"[Joystick] raw=({sample.get('rx')},{sample.get('ry')}) "
        f"center=({sample.get('cx')},{sample.get('cy')}) "
        f"-> game=({sample.get('x')},{sample.get('y')})  (손 뗐을 때 game은 512 근처여야 함)"
    )


def on_analog_input(data: str):
    global sensor_sample_sequence

    if not SENSORS_ENABLED or not local_ready():
        return
    try:
        sample = json.loads(data)
        if not isinstance(sample, dict):
            raise ValueError("Analog sensor sample must be a JSON object.")
    except (json.JSONDecodeError, ValueError) as error:
        print(f"[Sensors] {error}")
        return
    log_joystick(sample)

    with state_lock:
        if not is_p2():
            hub.handle_local_analog(sample.get("x"), sample.get("y"), sample.get("power"))
            return
        sensor_sample_sequence += 1
        sequence = sensor_sample_sequence
    relay.send_sensor_input({
        "type": "sensor_input",
        "event": "analog",
        "sequence": sequence,
        "x": sample.get("x"),
        "y": sample.get("y"),
    }, channel="fast")


def on_shock_hit():
    if not local_ready():
        return

    print(f"[Sensors] Fire input accepted role={device_role}.")
    with state_lock:
        if not is_p2():
            hub.handle_local_fire()
            return
    relay.send_sensor_input({"type": "sensor_input", "event": "fire"})


def on_jump():
    if not local_ready():
        return
    with state_lock:
        if not is_p2():
            hub.handle_local_jump()
            return
    relay.send_sensor_input({"type": "sensor_input", "event": "jump"})


def on_item():
    # 조이스틱 누르기: 가장 먼저 먹은 아이템 사용
    if not local_ready():
        return
    print(f"[Sensors] Item button role={device_role}.")
    with state_lock:
        if not is_p2():
            hub.handle_local_item()
            return
    relay.send_sensor_input({"type": "sensor_input", "event": "item"})


def on_power_encoder(direction: int):
    if not SENSORS_ENABLED:
        return
    if type(direction) is not int or direction not in (-1, 1):
        print(f"[Encoder] Ignored invalid power direction: {direction!r}")
        return
    if not local_ready():
        return
    with state_lock:
        if not is_p2():
            hub.handle_local_power(direction)
            return
    relay.send_sensor_input({
        "type": "sensor_input",
        "event": "power",
        "direction": direction,
    })


Bridge.provide("on_hit", on_shock_hit)
Bridge.provide("on_analog_input", on_analog_input)
Bridge.provide("on_jump", on_jump)
Bridge.provide("on_item", on_item)
Bridge.provide("on_power_encoder", on_power_encoder)


def game_tick():
    # 점프 중에는 20번/초로 탱크 높이를 브라우저에 보낸다 (P1 보드만)
    with state_lock:
        if not is_p2() and hub_peers:
            hub.broadcast_airborne_state()
    time.sleep(0.05)


App.run(user_loop=game_tick)
