# ===============================================================
#  대포 포격전 (보드 2대 대전) - MPU (Linux / Python)
#
#  두 보드에 같은 파일을 올리고, 아래 ROLE 만 다르게 설정합니다.
#    - host  : 게임 판정을 맡는 보드 (먼저 실행)
#    - guest : host 에 접속하는 보드 (HOST_IP 에 host 보드 IP 입력)
#
#  보드끼리: TCP 소켓으로 실시간 통신 (조준·발사·게임 상태)
#  보드 안 : Bridge 로 MCU 와 통신
#  폰      : WebUI 로 각자 자기 보드의 화면을 봄
# ===============================================================
from arduino.app_utils import *
from arduino.app_bricks.web_ui import WebUI
import math
import random
import threading
import queue
import json
import time
import socket

# ===== 이 보드의 역할 (보드마다 다르게!) =====
ROLE = "host"                 # "host" 또는 "guest"
HOST_IP = "192.168.0.10"      # guest 보드에서만 사용: host 보드의 IP 주소
PORT = 5005

# ===== 물리·게임 설정 =====
FIELD = 100.0
G = 9.8
DRAG = 0.03
WIND_K = 0.25
WIND_MAX = 4.0
CHARGE_V = [0, 18.0, 22.0, 26.0, 31.0, 35.0]   # 장약 1~5호 초속 (m/s)
POS = {"host": 10.0, "guest": 90.0}            # 대포 위치 (m)
DIR = {"host": 1, "guest": -1}                 # 쏘는 방향
HILL_X, HILL_W = 50.0, 9.0                     # 가운데 언덕
HILL_MIN, HILL_MAX = 8.0, 18.0
HIT_RADIUS = 3.5
MAX_HP = 3
TURN_DELAY = 2.0                               # 착탄 후 다음 차례까지 (초)
RECORD_FILE = "battle_record.json"

ME = ROLE
ENEMY = "guest" if ROLE == "host" else "host"

# ===============================================================
# 공유 데이터
#   - 게임 로직은 메인 루프(loop) 한 곳에서만 처리 → events 큐로 모든 입력을 모음
#   - lock 은 폰 API(웹 스레드)와 메인 루프가 같이 읽는 view 를 보호
# ===============================================================
events = queue.Queue()
lock = threading.Lock()

view = {
    "game": None,                 # host 가 정한 게임 상태 (양쪽 동일)
    "aim": {
        "host":  {"angle": 45, "charge": 3, "loaded": True},
        "guest": {"angle": 45, "charge": 3, "loaded": True},
    },
    "connected": False,
}

game = {}                         # host 전용: 판정의 원본
turn_at = 0.0                     # host 전용: 다음 차례로 넘어갈 시각
next_turn = None

last_shot_id = None               # 이미 효과음을 낸 포탄 번호
last_my_turn = None
last_over = False


# ===============================================================
# 기록 (승패) 저장
# ===============================================================
def load_record():
    try:
        with open(RECORD_FILE) as f:
            return json.load(f)
    except Exception:
        return {"win": 0, "lose": 0}


def save_record(rec):
    try:
        with open(RECORD_FILE, "w") as f:
            json.dump(rec, f)
    except Exception as e:
        print("기록 저장 실패:", e)


record = load_record()


# ===============================================================
# 물리
# ===============================================================
def ground(x, hill):
    return hill * math.exp(-((x - HILL_X) / HILL_W) ** 2)


def simulate(shooter, angle_deg, charge, wind, hill):
    v = CHARGE_V[charge]
    th = math.radians(angle_deg)
    d = DIR[shooter]
    x = POS[shooter]
    y = ground(x, hill) + 1.0
    vx, vy = d * v * math.cos(th), v * math.sin(th)
    dt, t, step = 0.02, 0.0, 0
    path = [[round(x, 2), round(y, 2)]]
    while t < 15:
        vx += (WIND_K * wind - DRAG * vx) * dt
        vy += (-G - DRAG * vy) * dt
        x += vx * dt
        y += vy * dt
        t += dt
        step += 1
        if y <= ground(x, hill) or x < -5 or x > FIELD + 5:
            break
        if step % 3 == 0:
            path.append([round(x, 2), round(y, 2)])
    y = max(y, ground(x, hill))
    path.append([round(x, 2), round(y, 2)])
    return path, x, t


# ===============================================================
# 네트워크 (보드 ↔ 보드)
# ===============================================================
sock = None
sock_lock = threading.Lock()
send_lock = threading.Lock()


def send(msg):
    with sock_lock:
        s = sock
    if s is None:
        return
    data = (json.dumps(msg) + "\n").encode()
    try:
        with send_lock:
            s.sendall(data)
    except OSError:
        close_sock(s)


def close_sock(s):
    global sock
    with sock_lock:
        was_current = sock is s
        if was_current:
            sock = None
    try:
        s.close()
    except OSError:
        pass
    if was_current:
        events.put(("disconnected",))


def reader(s):
    buf = b""
    try:
        while True:
            data = s.recv(4096)
            if not data:
                break
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if line:
                    events.put(("net", json.loads(line)))
    except (OSError, ValueError):
        pass
    close_sock(s)


def attach_sock(s):
    global sock
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)   # 작은 메시지 즉시 전송
    with sock_lock:
        old = sock
        sock = s
    if old is not None:
        try:
            old.close()
        except OSError:
            pass
    threading.Thread(target=reader, args=(s,), daemon=True).start()
    events.put(("connected",))


def host_server():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", PORT))
    srv.listen(1)
    print(f"[host] 상대 보드를 기다리는 중... (포트 {PORT})")
    while True:
        s, addr = srv.accept()
        print("[host] 상대 보드 연결:", addr)
        attach_sock(s)


def guest_client():
    while True:
        with sock_lock:
            connected = sock is not None
        if not connected:
            try:
                s = socket.create_connection((HOST_IP, PORT), timeout=3)
                s.settimeout(None)
                print("[guest] host 에 연결됨:", HOST_IP)
                attach_sock(s)
            except OSError:
                print(f"[guest] host({HOST_IP}:{PORT}) 연결 재시도...")
        time.sleep(2)


# ===============================================================
# host 전용: 게임 판정
# ===============================================================
def host_new_game():
    global game, turn_at, next_turn
    game = {
        "hp": {"host": MAX_HP, "guest": MAX_HP},
        "turn": "host",
        "wind": round(random.uniform(-WIND_MAX, WIND_MAX), 1),
        "hill": round(random.uniform(HILL_MIN, HILL_MAX), 1),
        "over": False,
        "winner": None,
        "shot_id": game.get("shot_id", 0) if game else 0,
        "shooter": None,
        "path": [],
        "flight_ms": 0,
        "hit": False,
        "miss_by": 0.0,
        "game_id": (game.get("game_id", 0) if game else 0) + 1,
    }
    turn_at, next_turn = 0.0, None
    print("===== NEW GAME =====")
    host_broadcast()


def host_fire(shooter, angle, charge):
    global turn_at, next_turn
    if game["over"] or game["turn"] != shooter or not view["connected"]:
        return
    path, impact, flight = simulate(shooter, angle, charge, game["wind"], game["hill"])
    target = POS["guest" if shooter == "host" else "host"]
    hit = abs(impact - target) <= HIT_RADIUS
    victim = "guest" if shooter == "host" else "host"
    if hit:
        game["hp"][victim] -= 1

    game["shot_id"] += 1
    game["shooter"] = shooter
    game["path"] = path
    game["flight_ms"] = int(flight * 1000)
    game["hit"] = hit
    game["miss_by"] = round((impact - target) * DIR[shooter], 1)   # + 멀리, - 짧게
    game["turn"] = None                                            # 포탄 비행 중
    next_turn = victim
    turn_at = time.time() + flight + TURN_DELAY

    print(f"[{shooter}] 각도 {angle}° 장약 {charge}호 → 착탄 {impact:.1f}m"
          f" {'명중!' if hit else ''} HP {game['hp']}")
    host_broadcast()


def host_tick():
    global turn_at, next_turn
    if not turn_at or time.time() < turn_at:
        return
    turn_at = 0.0
    loser = next((p for p, hp in game["hp"].items() if hp <= 0), None)
    if loser:
        game["over"] = True
        game["winner"] = "guest" if loser == "host" else "host"
    else:
        game["turn"] = next_turn
        game["wind"] = round(random.uniform(-WIND_MAX, WIND_MAX), 1)   # 차례마다 바람 변경
    next_turn = None
    host_broadcast()


def host_broadcast():
    snap = json.loads(json.dumps(game))   # 깊은 복사
    apply_game(snap)
    send({"t": "sync", "g": snap})


# ===============================================================
# 양쪽 공통: 게임 상태를 받아서 MCU·화면에 반영
# ===============================================================
def apply_game(g):
    global last_shot_id, last_my_turn, last_over, record
    with lock:
        view["game"] = g
        connected = view["connected"]

    # 새 포탄 → MCU 효과음
    if last_shot_id is None:
        last_shot_id = g["shot_id"]
    elif g["shot_id"] != last_shot_id:
        last_shot_id = g["shot_id"]
        if g["shooter"] == ME:
            result = 1 if g["hit"] else 0
        else:
            result = 2 if g["hit"] else 0
        Bridge.call("play_shot", g["flight_ms"], result, g["shooter"] != ME)

    # 내 차례 여부 → MCU (차례가 아니면 격발이 막힘)
    my_turn = connected and not g["over"] and g["turn"] == ME
    if my_turn != last_my_turn:
        last_my_turn = my_turn
        Bridge.call("set_turn", my_turn)

    # 게임 종료 → 승패음 + 기록 저장
    if g["over"] and not last_over:
        win = g["winner"] == ME
        Bridge.call("play_end", win)
        rec = dict(record)
        rec["win" if win else "lose"] += 1
        record = rec
        threading.Thread(target=save_record, args=(rec,), daemon=True).start()
        print("승리!" if win else "패배...")
    last_over = g["over"]


def handle(ev):
    kind = ev[0]

    if kind == "aim":                                  # 내 MCU 조준 변경
        _, angle, charge, loaded = ev
        with lock:
            view["aim"][ME] = {"angle": angle, "charge": charge, "loaded": bool(loaded)}
        send({"t": "aim", "angle": angle, "charge": charge, "loaded": bool(loaded)})

    elif kind == "fire":                               # 내 MCU 격발
        _, angle, charge = ev
        if ROLE == "host":
            host_fire("host", angle, charge)
        else:
            send({"t": "fire", "angle": angle, "charge": charge})

    elif kind == "restart":                            # 폰의 '다시 하기'
        if ROLE == "host":
            host_new_game()
        else:
            send({"t": "restart"})

    elif kind == "connected":
        with lock:
            view["connected"] = True
        a = view["aim"][ME]
        send({"t": "aim", **a})
        if ROLE == "host":
            host_broadcast()

    elif kind == "disconnected":
        with lock:
            view["connected"] = False
        print("상대 보드 연결 끊김")
        if ROLE == "host":
            host_broadcast()
        elif view["game"]:
            apply_game(view["game"])                   # 내 차례 해제

    elif kind == "net":
        msg = ev[1]
        t = msg.get("t")
        if t == "aim":
            with lock:
                view["aim"][ENEMY] = {"angle": msg["angle"], "charge": msg["charge"],
                                      "loaded": msg["loaded"]}
        elif t == "sync" and ROLE == "guest":
            apply_game(msg["g"])
        elif t == "fire" and ROLE == "host":
            host_fire("guest", msg["angle"], msg["charge"])
        elif t == "restart" and ROLE == "host":
            host_new_game()


# ===============================================================
# MCU 가 부르는 함수 (Bridge 콜백): 큐에 넣기만 하고 바로 끝
# ===============================================================
def on_aim(angle, charge, loaded):
    events.put(("aim", angle, charge, loaded))


def on_fire(angle, charge):
    events.put(("fire", angle, charge))


Bridge.provide("on_aim", on_aim)
Bridge.provide("on_fire", on_fire)


# ===============================================================
# 폰 화면용 API
# ===============================================================
def api_state():
    with lock:
        return {
            "me": ME,
            "enemy": ENEMY,
            "connected": view["connected"],
            "game": view["game"],
            "aim": {k: dict(v) for k, v in view["aim"].items()},
            "record": dict(record),
            "field": FIELD,
            "pos": POS,
            "hill_x": HILL_X,
            "hill_w": HILL_W,
            "hit_radius": HIT_RADIUS,
            "max_hp": MAX_HP,
        }


def api_new_game():
    events.put(("restart",))
    return {"ok": True}


web = WebUI()
web.expose_api("GET", "/api/state", api_state)
web.expose_api("GET", "/api/new_game", api_new_game)


# ===============================================================
# 메인 루프
# ===============================================================
def loop():
    try:
        ev = events.get(timeout=0.05)
        handle(ev)
        for _ in range(20):                   # 밀린 이벤트 한꺼번에 처리
            handle(events.get_nowait())
    except queue.Empty:
        pass
    if ROLE == "host":
        host_tick()


if ROLE == "host":
    events.put(("restart",))                  # 첫 게임은 메인 루프에서 시작 (Bridge 준비 후)
    threading.Thread(target=host_server, daemon=True).start()
else:
    threading.Thread(target=guest_client, daemon=True).start()

App.run(user_loop=loop)
