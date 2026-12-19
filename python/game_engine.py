import math
import random
import time


class GameEngine:
    WIDTH = 640
    HEIGHT = 480
    STARTING_HP = 100
    MOVE_BUDGET = 120
    MOVE_STEP = 8
    CLIMB_LIMIT = 12
    JUMP_HEIGHT = 40
    JUMP_DURATION_SECONDS = 0.7
    TANK_WIDTH = 24
    TANK_HEIGHT = 16
    BLAST_RADIUS = 48
    MAX_DAMAGE = 40
    GRAVITY = 0.8
    MAX_PROJECTILE_FRAMES = 120
    WATER_Y = 452  # 발이 여기까지 떨어지면 물에 빠져 사망
    MIN_ANGLE = -45
    MAX_ANGLE = 90
    INITIAL_ANGLE = 33
    INITIAL_POWER = 100
    DEFAULT_SEED = 1

    PLAYER_IDS = ("P1", "P2")
    unlimited_jump = False  # 테스트용

    def __init__(self, seed=DEFAULT_SEED, clock=time.monotonic):
        if type(seed) is not int:
            raise ValueError("Map seed must be an integer.")

        self.seed = seed
        self._clock = clock
        self._terrain = self._generate_terrain(seed)
        self._players = {
            "P1": self._new_player(80, 1),
            "P2": self._new_player(560, -1),
        }
        self._active_player = "P1"
        self._turn = 1
        self._status = "player_turn"
        self._winner = None
        self._draw = False

    def _new_player(self, x, facing):
        return {
            "x": x,
            "foot": 360,
            "facing": facing,
            "hp": self.STARTING_HP,
            "angle": self.INITIAL_ANGLE,
            "power": self.INITIAL_POWER,
            "move_remaining": self.MOVE_BUDGET,
            "jump_available": True,
            "jump_started_at": None,
            "jump_origin_surface_y": None,
        }

    # 지형: 가로 한 칸마다 흙 구간 목록 [[위, 아래], ...] (아래는 미포함)
    def _generate_terrain(self, seed):
        rng = random.Random(seed)
        phase1, phase2 = rng.uniform(0, 6.28), rng.uniform(0, 6.28)
        wave1, wave2 = rng.uniform(55, 95), rng.uniform(25, 40)
        terrain = []
        for x in range(self.WIDTH):
            top = round(350 + 32 * math.sin(x / wave1 + phase1) + 12 * math.sin(x / wave2 + phase2))
            terrain.append([[top, self.HEIGHT]])
        self._terrain = terrain

        # 가운데 물웅덩이
        pit = rng.randint(270, 370)
        self._carve_ellipse(pit, 430, rng.randint(35, 55), 110)
        # 땅속 동굴
        for _ in range(3):
            self._carve_ellipse(rng.randint(130, 510), rng.randint(385, 420), rng.randint(25, 45), rng.randint(14, 22))
        # 공중 섬
        for center in (rng.randint(170, 250), rng.randint(390, 470)):
            self._add_ellipse(center, rng.randint(205, 250), rng.randint(32, 52), rng.randint(11, 17))
        # 시작 위치는 평평하게
        for start, end in ((60, 100), (540, 580)):
            for x in range(start, end + 1):
                terrain[x] = [[360, self.HEIGHT]]
        return terrain

    def _carve_column(self, x, start, end):
        if not 0 <= x < self.WIDTH:
            return
        pieces = []
        for top, bottom in self._terrain[x]:
            if top < start:
                pieces.append([top, min(bottom, start)])
            if bottom > end:
                pieces.append([max(top, end), bottom])
        self._terrain[x] = pieces

    def _ellipse_columns(self, cx, cy, rx, ry):
        for x in range(max(0, cx - rx), min(self.WIDTH - 1, cx + rx) + 1):
            half = round(ry * math.sqrt(max(0, 1 - ((x - cx) / rx) ** 2)))
            if half:
                yield x, cy - half, cy + half

    def _carve_ellipse(self, cx, cy, rx, ry):
        for x, start, end in self._ellipse_columns(cx, cy, rx, ry):
            self._carve_column(x, start, end)

    def _add_ellipse(self, cx, cy, rx, ry):
        for x, start, end in self._ellipse_columns(cx, cy, rx, ry):
            self._carve_column(x, start, end)
            self._terrain[x] = sorted(self._terrain[x] + [[start, end]])

    def _solid_top(self, x, y):
        """(x, y)가 흙이면 그 덩어리의 윗면, 아니면 None."""
        for top, bottom in self._terrain[max(0, min(self.WIDTH - 1, int(x)))]:
            if top <= y < bottom:
                return top
        return None

    def _ground_below(self, x, foot):
        for top, bottom in self._terrain[x]:
            if bottom > foot:
                return max(top, foot)
        return self.HEIGHT

    def _headroom_blocked(self, x, foot):
        return any(top < foot - 1 and bottom > foot - self.TANK_HEIGHT for top, bottom in self._terrain[x])

    def _settle_tanks(self):
        for player in self._players.values():
            player["foot"] = self._ground_below(player["x"], player["foot"])
            if player["foot"] >= self.WATER_Y:
                player["foot"] = self.HEIGHT
                player["hp"] = 0

    def _check_game_over(self):
        defeated = [pid for pid in self.PLAYER_IDS if self._players[pid]["hp"] == 0]
        if not defeated:
            return False
        self._status = "game_over"
        self._active_player = None
        self._draw = len(defeated) == 2
        self._winner = None if self._draw else ("P2" if defeated[0] == "P1" else "P1")
        return True

    def _require_active_turn(self):
        if self._status != "player_turn" or self._active_player is None:
            raise ValueError("There is no active player turn.")
        self._advance_jumps(self._clock())
        return self._players[self._active_player]

    def _surface_y(self, x):
        return self._terrain[max(0, min(self.WIDTH - 1, int(x)))]

    def _jump_progress(self, player, now):
        started_at = player["jump_started_at"]
        if started_at is None:
            return 0
        return max(
            0,
            min(1, (now - started_at) / self.JUMP_DURATION_SECONDS),
        )

    def _jump_lift(self, progress):
        return 4 * self.JUMP_HEIGHT * progress * (1 - progress)

    def _advance_jumps(self, now):
        for player in self._players.values():
            if player["jump_started_at"] is None:
                continue
            progress = self._jump_progress(player, now)
            foot_y = player["jump_origin_surface_y"] - self._jump_lift(progress)
            landed_surface = self._solid_top(player["x"], round(foot_y))
            if landed_surface is None:
                landed_surface = self._ground_below(player["x"], max(0, round(foot_y)))
            if progress >= 1 or (progress > 0 and foot_y >= landed_surface):
                player["jump_started_at"] = None
                player["jump_origin_surface_y"] = None
                player["foot"] = landed_surface
                if player["foot"] >= self.WATER_Y:
                    player["foot"] = self.HEIGHT
                    player["hp"] = 0
        self._check_game_over()

    def airborne(self):
        """점프 중인 탱크가 있는지 (착지 처리도 함께 진행)"""
        self._advance_jumps(self._clock())
        return any(player["jump_started_at"] is not None for player in self._players.values())

    def _player_state(self, player, now):
        progress = self._jump_progress(player, now)
        airborne = player["jump_started_at"] is not None
        y = (
            round(
                player["jump_origin_surface_y"]
                - self._jump_lift(progress)
                - self.TANK_HEIGHT
            )
            if airborne
            else player["foot"] - self.TANK_HEIGHT
        )
        return {
            "x": player["x"],
            "y": y,
            "facing": player["facing"],
            "hp": player["hp"],
            "angle": player["angle"],
            "power": player["power"],
            "move_remaining": player["move_remaining"],
            "jump_available": player["jump_available"],
            "airborne": airborne,
            "jump_progress": progress,
        }

    @property
    def state(self):
        now = self._clock()
        self._advance_jumps(now)
        return {
            "status": self._status,
            "turn": self._turn,
            "active_player": self._active_player,
            "players": {
                player_id: self._player_state(player, now)
                for player_id, player in self._players.items()
            },
            "terrain": [[edge for span in column for edge in span] for column in self._terrain],
            "seed": self.seed,
            "winner": self._winner,
            "draw": self._draw,
        }

    def message(self, event=None):
        return {
            "type": "game_state",
            "state": self.state,
            "event": event,
        }

    def apply_command(self, command):
        if not isinstance(command, dict) or command.get("type") != "game_command":
            raise ValueError("Expected a game_command object.")

        action = command.get("action")
        if action in ("move", "jump"):
            direction = command.get("direction")
            if type(direction) is not int or direction not in (-1, 1):
                raise ValueError("Direction must be -1 or 1.")
            if action == "move":
                event = self.move(direction)
            else:
                event = self.jump(direction)
        elif action == "aim":
            event = self.adjust_aim(command.get("delta"))
        elif action == "power":
            event = self.adjust_power(command.get("delta"))
        elif action == "fire":
            event = self.fire()
        else:
            raise ValueError(f"Unknown game action: {action!r}.")

        return self.message(event)

    def move(self, direction):
        player = self._require_active_turn()
        if type(direction) is not int or direction not in (-1, 1):
            raise ValueError("Direction must be -1 or 1.")

        player["facing"] = direction
        distance = min(self.MOVE_STEP, player["move_remaining"])
        start_x = player["x"]

        if player["jump_started_at"] is not None:
            progress = self._jump_progress(player, self._clock())
            foot_y = round(player["jump_origin_surface_y"] - self._jump_lift(progress))
            for _ in range(distance):
                next_x = player["x"] + direction
                if next_x < 0 or next_x >= self.WIDTH:
                    break
                if self._solid_top(next_x, foot_y - 1) is not None:
                    break
                if self._headroom_blocked(next_x, foot_y):
                    break
                player["x"] = next_x
        else:
            start_foot = player["foot"]
            for _ in range(distance):
                next_x = player["x"] + direction
                if next_x < 0 or next_x >= self.WIDTH:
                    break

                top = self._solid_top(next_x, player["foot"] - 1)
                if top is None:
                    foot = self._ground_below(next_x, player["foot"])
                elif start_foot - top <= self.CLIMB_LIMIT:
                    foot = top
                else:
                    break
                if self._headroom_blocked(next_x, foot):
                    break
                player["x"] = next_x
                player["foot"] = foot
                if foot >= self.WATER_Y:
                    self._settle_tanks()
                    break

        moved = abs(player["x"] - start_x)
        player["move_remaining"] -= moved
        actor = self._active_player
        self._check_game_over()
        return {
            "type": "moved",
            "actor": actor,
            "distance": moved,
            "move_remaining": player["move_remaining"],
        }

    def jump(self, direction):
        player = self._require_active_turn()
        if type(direction) is not int or direction not in (-1, 1):
            raise ValueError("Direction must be -1 or 1.")
        if not player["jump_available"] and not self.unlimited_jump:
            raise ValueError("Jump has already been used this turn.")

        player["facing"] = direction
        player["jump_started_at"] = self._clock()
        player["jump_origin_surface_y"] = player["foot"]
        player["jump_available"] = self.unlimited_jump
        return {
            "type": "jumped",
            "actor": self._active_player,
            "distance": 0,
            "jump_available": False,
            "move_remaining": player["move_remaining"],
        }

    def adjust_aim(self, delta):
        player = self._require_active_turn()
        if type(delta) is not int:
            raise ValueError("Aim adjustment must be an integer.")
        player["angle"] = max(
            self.MIN_ANGLE,
            min(self.MAX_ANGLE, player["angle"] + delta),
        )
        return {
            "type": "aim_changed",
            "actor": self._active_player,
            "angle": player["angle"],
        }

    def adjust_power(self, delta):
        player = self._require_active_turn()
        if type(delta) is not int:
            raise ValueError("Power adjustment must be an integer.")
        player["power"] = max(0, min(100, player["power"] + delta))
        return {
            "type": "power_changed",
            "actor": self._active_player,
            "power": player["power"],
        }

    def _tank_collision(self, x, y, player_id):
        for target_id, player in self._players.items():
            if target_id == player_id:
                continue
            left = player["x"] - self.TANK_WIDTH / 2
            right = player["x"] + self.TANK_WIDTH / 2
            top = player["foot"] - self.TANK_HEIGHT
            if left <= x <= right and top <= y <= top + self.TANK_HEIGHT:
                return target_id
        return None

    def _simulate_projectile(self, player_id):
        player = self._players[player_id]
        facing = player["facing"]
        start_x = player["x"] + facing * (self.TANK_WIDTH // 2 + 2)
        start_y = player["foot"] - self.TANK_HEIGHT + 4
        angle = math.radians(player["angle"])
        speed = 8 + 0.12 * player["power"]
        velocity_x = speed * math.cos(angle) * facing
        velocity_y = -speed * math.sin(angle)
        x = float(start_x)
        y = float(start_y)
        trace = [[round(x), round(y)]]

        for _ in range(self.MAX_PROJECTILE_FRAMES):
            # 한 프레임 이동을 잘게 나눠야 벽이나 탱크를 건너뛰지 않는다
            steps = max(1, math.ceil(max(abs(velocity_x), abs(velocity_y)) / 2))
            for step in range(1, steps + 1):
                point_x = x + velocity_x * step / steps
                point_y = y + velocity_y * step / steps
                point = (round(point_x), round(point_y))

                # 위로는 화면 밖까지 날아갔다가 돌아올 수 있고, 물에 닿으면 사라진다
                if not (0 <= point[0] < self.WIDTH and point_y < self.WATER_Y):
                    trace.append(list(point))
                    return None, "out_of_bounds", trace

                direct_hit = self._tank_collision(point_x, point_y, player_id)
                if direct_hit:
                    trace.append(list(point))
                    return point, direct_hit, trace

                if self._solid_top(point[0], point_y) is not None:
                    trace.append(list(point))
                    return point, "terrain", trace

            x += velocity_x
            y += velocity_y
            velocity_y += self.GRAVITY
            trace.append([round(x), round(y)])

        return None, "out_of_bounds", trace

    def _apply_blast(self, impact, direct_hit):
        impact_x, impact_y = impact
        damage = {player_id: 0 for player_id in self.PLAYER_IDS}

        for player_id, player in self._players.items():
            if player_id == direct_hit:
                damage[player_id] = self.MAX_DAMAGE
                continue

            center_x = player["x"]
            center_y = player["foot"] - self.TANK_HEIGHT / 2
            distance = math.hypot(center_x - impact_x, center_y - impact_y)
            if distance < self.BLAST_RADIUS:
                damage[player_id] = int(
                    self.MAX_DAMAGE * (1 - distance / self.BLAST_RADIUS)
                )

        for player_id, amount in damage.items():
            self._players[player_id]["hp"] = max(
                0,
                self._players[player_id]["hp"] - amount,
            )

        # 폭발 원 안의 흙만 사라지고 나머지는 그 자리에 남는다
        self._carve_ellipse(impact_x, impact_y, self.BLAST_RADIUS, self.BLAST_RADIUS)

        return damage

    def fire(self):
        player = self._require_active_turn()
        if player["jump_started_at"] is not None:
            raise ValueError("Cannot fire before landing from a jump.")
        actor = self._active_player
        turn = self._turn
        self._status = "projectile"
        impact, impact_type, trace = self._simulate_projectile(actor)
        damage = {player_id: 0 for player_id in self.PLAYER_IDS}

        if impact is not None:
            direct_hit = impact_type if impact_type in self.PLAYER_IDS else None
            damage = self._apply_blast(impact, direct_hit)

        self._settle_tanks()

        if not self._check_game_over():
            self._status = "player_turn"
            self._active_player = "P2" if actor == "P1" else "P1"
            self._turn += 1
            next_player = self._players[self._active_player]
            next_player["move_remaining"] = self.MOVE_BUDGET
            next_player["jump_available"] = True

        return {
            "type": "shot_resolved",
            "turn": turn,
            "actor": actor,
            "impact": list(impact) if impact is not None else None,
            "impact_type": impact_type,
            "damage": damage,
            "winner": self._winner,
            "draw": self._draw,
            "trace": trace,
        }
