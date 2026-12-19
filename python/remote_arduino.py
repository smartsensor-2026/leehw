"""2번째 아두이노(P2 컨트롤러)용 엔트리 포인트.

HOST_ROOM_CODE 환경변수로 호스트 아두이노의 방에 참가해
로컬 센서 이벤트만 호스트로 전달한다.
"""

import json
import os
from arduino.app_utils import App, Bridge
from webrtc import WebRTCBridge

SIGNALING_URL = os.getenv(
    "SIGNALING_URL",
    "https://rhythm-game-client.vercel.app/api/signal",
)
HOST_ROOM_CODE = os.getenv("HOST_ROOM_CODE", "").strip().upper()
PREFERRED_ROLE = os.getenv("PREFERRED_ROLE", "P2")

connected = False

rtc = WebRTCBridge(
    signaling_url=SIGNALING_URL,
    room_code=HOST_ROOM_CODE,
    auto_reconnect=True,
)


def send_packet(packet: dict):
    if not connected:
        return
    rtc.send(json.dumps(packet, separators=(",", ":")), channel="reliable")


@rtc.on_ready
def on_ready(room_code: str):
    print(f"[Guest] Ready for room {room_code}")
    Bridge.call("show_room_code", room_code)


@rtc.on_connect
def on_connect(_peer_id: str):
    global connected
    connected = True
    Bridge.call("show_room_code", "P2")
    send_packet({
        "type": "lobby_join",
        "kind": "arduino",
        "preferred_role": PREFERRED_ROLE,
    })


@rtc.on_disconnect
def on_disconnect(_peer_id: str):
    global connected
    connected = False
    Bridge.call("show_room_code", "--")


@rtc.on_message
def on_message(data: str, channel: str, _peer_id: str):
    print(f"[Guest <- Host] ({channel}) {data}")


def on_analog_input(data: str):
    try:
        sample = json.loads(data)
    except json.JSONDecodeError:
        return
    if not isinstance(sample, dict):
        return
    send_packet({
        "type": "sensor_input",
        "event": "analog",
        "x": sample.get("x"),
        "y": sample.get("y"),
        "power": sample.get("power"),
    })


def on_shock_hit():
    send_packet({"type": "sensor_input", "event": "fire"})


def on_jump():
    send_packet({"type": "sensor_input", "event": "jump"})


Bridge.provide("on_hit", on_shock_hit)
Bridge.provide("on_analog_input", on_analog_input)
Bridge.provide("on_jump", on_jump)
App.run()
