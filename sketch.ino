// ===============================================================
//  대포 포격전 (보드 2대 대전) - MCU (STM32) 스케치
//  두 보드에 똑같이 올립니다.
//
//  - 노크 모듈: 격발 (인터럽트 Top half)
//  - 로터리 엔코더: 각도 (인터럽트 Top half) / 버튼: 장약 1~5호
//  - 입력 스레드: Bottom half (각도·장약·장전·차례 확인·격발)
//  - 사운드 스레드: 포성, 비행음, 폭발음, 피격음, 승패음
//  - loop(): Bridge 통신 + 3색 LED
// ===============================================================
#include <Arduino.h>
#include <zephyr/kernel.h>
#include <Arduino_RouterBridge.h>

// ===== 핀 =====
const int KNOCK_PIN = 2;    // 23 노크 모듈 S (인터럽트)
const int ENC_CLK   = 3;    // 31 로터리 엔코더 CLK (인터럽트)
const int ENC_DT    = 4;
const int ENC_SW    = 5;
const int BUZZER    = 8;    // 27 수동 부저
const int LED_R = 9, LED_G = 10, LED_B = 11;   // 01 3색 LED 모듈

#define KNOCK_EDGE FALLING  // 두드려도 반응 없으면 RISING
const int ENC_DIR = 1;      // 돌리는 방향이 반대면 -1

// ===== 설정 =====
const int ANGLE_MIN = 10, ANGLE_MAX = 80;
const int CHARGE_MAX = 5;
const uint32_t RELOAD_MS = 2000;
const uint32_t KNOCK_REARM_MS = 300;
const uint32_t ENC_DEBOUNCE_MS = 3;

// ===== 공유 상태 (state_lock) =====
int angle = 45;
int charge = 3;
bool loaded = true;
bool myTurn = false;        // 파이썬이 set_turn 으로 알려 줌
uint32_t reloadDoneAt = 0;
bool fireRequest = false;
int fireAngle = 0, fireCharge = 0;
bool aimChanged = true;
uint32_t flightUntil = 0;

// ===== 커널 객체 =====
enum { EV_ENCODER = 0, EV_KNOCK = 1 };
struct InputEvent { uint32_t t; int8_t type; int8_t value; };

enum { SND_FIRE, SND_ENEMY_FIRE, SND_FLIGHT, SND_BOOM, SND_HIT, SND_DAMAGE,
       SND_CLICK, SND_READY, SND_DENY, SND_WIN, SND_LOSE, SND_TURN };
struct SoundEvent { uint32_t ms; uint8_t type; };

static struct k_msgq input_q;
static char __aligned(4) input_buf[32 * sizeof(InputEvent)];
static struct k_msgq sound_q;
static char __aligned(4) sound_buf[16 * sizeof(SoundEvent)];
static struct k_mutex state_lock;

#define STACK_SIZE 2048
K_THREAD_STACK_DEFINE(input_stack, STACK_SIZE);
K_THREAD_STACK_DEFINE(sound_stack, STACK_SIZE);
static struct k_thread input_thread;
static struct k_thread sound_thread;

void playSound(uint8_t type, uint32_t ms = 0) {
  SoundEvent s = { ms, type };
  k_msgq_put(&sound_q, &s, K_NO_WAIT);
}

// ===============================================================
// Top half
// ===============================================================
void knockISR() {
  InputEvent ev = { k_uptime_get_32(), EV_KNOCK, 0 };
  k_msgq_put(&input_q, &ev, K_NO_WAIT);
}

void encoderISR() {
  int8_t dir = (digitalRead(ENC_DT) == HIGH) ? 1 : -1;
  InputEvent ev = { k_uptime_get_32(), EV_ENCODER, (int8_t)(dir * ENC_DIR) };
  k_msgq_put(&input_q, &ev, K_NO_WAIT);
}

// ===============================================================
// Bottom half: 입력 스레드
// ===============================================================
void inputTask(void *, void *, void *) {
  uint32_t lastEnc = 0, lastKnock = 0, lastSw = 0;
  bool prevSw = false;
  InputEvent ev;

  while (1) {
    if (k_msgq_get(&input_q, &ev, K_MSEC(10)) == 0) {
      if (ev.type == EV_ENCODER) {
        if (ev.t - lastEnc >= ENC_DEBOUNCE_MS) {
          lastEnc = ev.t;
          k_mutex_lock(&state_lock, K_FOREVER);
          angle = constrain(angle + ev.value, ANGLE_MIN, ANGLE_MAX);
          aimChanged = true;
          k_mutex_unlock(&state_lock);
          playSound(SND_CLICK);
        }
      } else if (ev.type == EV_KNOCK) {
        if (ev.t - lastKnock >= KNOCK_REARM_MS) {
          lastKnock = ev.t;
          bool fired = false;
          k_mutex_lock(&state_lock, K_FOREVER);
          if (loaded && myTurn) {          // 내 차례 + 장전 완료일 때만 발사
            loaded = false;
            myTurn = false;                // 중복 발사 방지 (파이썬이 다시 알려 줌)
            reloadDoneAt = ev.t + RELOAD_MS;
            fireAngle = angle;
            fireCharge = charge;
            fireRequest = true;
            aimChanged = true;
            fired = true;
          }
          k_mutex_unlock(&state_lock);
          playSound(fired ? SND_FIRE : SND_DENY);
        }
      }
    }

    uint32_t now = k_uptime_get_32();

    bool sw = (digitalRead(ENC_SW) == LOW);
    if (sw && !prevSw && now - lastSw > 200) {
      lastSw = now;
      k_mutex_lock(&state_lock, K_FOREVER);
      charge = charge % CHARGE_MAX + 1;
      aimChanged = true;
      k_mutex_unlock(&state_lock);
      playSound(SND_CLICK);
    }
    prevSw = sw;

    bool ready = false;
    k_mutex_lock(&state_lock, K_FOREVER);
    if (!loaded && (int32_t)(now - reloadDoneAt) >= 0) {
      loaded = true;
      aimChanged = true;
      ready = true;
    }
    k_mutex_unlock(&state_lock);
    if (ready) playSound(SND_READY);
  }
}

// ===============================================================
// 사운드 스레드 (부저는 이 스레드만 사용)
// ===============================================================
void melody(const int *f, const int *d, int n) {
  for (int i = 0; i < n; i++) { tone(BUZZER, f[i]); k_msleep(d[i]); }
}

void soundTask(void *, void *, void *) {
  SoundEvent s;
  while (1) {
    k_msgq_get(&sound_q, &s, K_FOREVER);
    switch (s.type) {
      case SND_FIRE:
        for (int f = 500; f > 70; f -= 25) { tone(BUZZER, f); k_msleep(8); }
        break;
      case SND_ENEMY_FIRE:                   // 멀리서 쏘는 소리 (더 짧고 낮게)
        for (int f = 220; f > 60; f -= 20) { tone(BUZZER, f); k_msleep(10); }
        noTone(BUZZER); k_msleep(150);
        break;
      case SND_FLIGHT: {
        uint32_t start = k_uptime_get_32(), e;
        while ((e = k_uptime_get_32() - start) < s.ms) {
          tone(BUZZER, 1800 - (int)(1300UL * e / s.ms));
          k_msleep(15);
        }
        break;
      }
      case SND_BOOM:
        for (int i = 0; i < 40; i++) { tone(BUZZER, random(50, 260)); k_msleep(12); }
        break;
      case SND_HIT: {                        // 내 포탄 명중
        const int f[] = {784, 988, 1319}, d[] = {110, 110, 220};
        melody(f, d, 3);
        break;
      }
      case SND_DAMAGE:                       // 내가 맞음
        for (int i = 0; i < 8; i++) { tone(BUZZER, (i % 2) ? 140 : 220); k_msleep(70); }
        break;
      case SND_CLICK:
        tone(BUZZER, 2200); k_msleep(6);
        break;
      case SND_READY:
        tone(BUZZER, 1200); k_msleep(60);
        tone(BUZZER, 1600); k_msleep(60);
        break;
      case SND_TURN:                         // 내 차례가 됨
        tone(BUZZER, 1047); k_msleep(90);
        noTone(BUZZER); k_msleep(40);
        tone(BUZZER, 1047); k_msleep(90);
        break;
      case SND_DENY:
        tone(BUZZER, 150); k_msleep(120);
        break;
      case SND_WIN: {
        const int f[] = {523, 659, 784, 1047, 784, 1047}, d[] = {120, 120, 120, 250, 120, 400};
        melody(f, d, 6);
        break;
      }
      case SND_LOSE: {
        const int f[] = {392, 370, 349, 330}, d[] = {250, 250, 250, 600};
        melody(f, d, 4);
        break;
      }
    }
    noTone(BUZZER);
  }
}

// ===============================================================
// 파이썬이 부르는 함수들
// ===============================================================
// result: 0 빗나감, 1 내가 명중시킴, 2 내가 맞음 / enemy_shot: 상대가 쏜 포탄인지
void play_shot(int flight_ms, int result, bool enemy_shot) {
  if (enemy_shot) playSound(SND_ENEMY_FIRE);
  playSound(SND_FLIGHT, flight_ms);
  playSound(SND_BOOM);
  if (result == 1) playSound(SND_HIT);
  if (result == 2) playSound(SND_DAMAGE);

  k_mutex_lock(&state_lock, K_FOREVER);
  flightUntil = k_uptime_get_32() + flight_ms;
  k_mutex_unlock(&state_lock);
}

void set_turn(bool mine) {
  k_mutex_lock(&state_lock, K_FOREVER);
  bool changedToMine = mine && !myTurn;
  myTurn = mine;
  aimChanged = true;
  k_mutex_unlock(&state_lock);
  if (changedToMine) playSound(SND_TURN);
}

void play_end(bool win) {
  playSound(win ? SND_WIN : SND_LOSE);
}

// ===============================================================
void setLed(bool r, bool g, bool b) {
  digitalWrite(LED_R, r ? HIGH : LOW);
  digitalWrite(LED_G, g ? HIGH : LOW);
  digitalWrite(LED_B, b ? HIGH : LOW);
}

void setup() {
  Bridge.begin();
  Monitor.begin();

  pinMode(KNOCK_PIN, INPUT_PULLUP);
  pinMode(ENC_CLK, INPUT_PULLUP);
  pinMode(ENC_DT, INPUT_PULLUP);
  pinMode(ENC_SW, INPUT_PULLUP);
  pinMode(BUZZER, OUTPUT);
  pinMode(LED_R, OUTPUT);
  pinMode(LED_G, OUTPUT);
  pinMode(LED_B, OUTPUT);
  delay(3000);

  k_msgq_init(&input_q, input_buf, sizeof(InputEvent), 32);
  k_msgq_init(&sound_q, sound_buf, sizeof(SoundEvent), 16);
  k_mutex_init(&state_lock);

  Bridge.provide("play_shot", play_shot);
  Bridge.provide("set_turn", set_turn);
  Bridge.provide("play_end", play_end);

  k_thread_create(&input_thread, input_stack, K_THREAD_STACK_SIZEOF(input_stack),
                  inputTask, NULL, NULL, NULL, 5, 0, K_NO_WAIT);
  k_thread_create(&sound_thread, sound_stack, K_THREAD_STACK_SIZEOF(sound_stack),
                  soundTask, NULL, NULL, NULL, 7, 0, K_NO_WAIT);

  attachInterrupt(digitalPinToInterrupt(KNOCK_PIN), knockISR, KNOCK_EDGE);
  attachInterrupt(digitalPinToInterrupt(ENC_CLK), encoderISR, FALLING);

  Monitor.println("MCU ready");
}

// ===============================================================
// 메인 스레드: Bridge 전송은 여기서만
// ===============================================================
void loop() {
  static uint32_t lastAimSent = 0;

  bool doFire = false, doAim = false;
  int a, c, fa = 0, fc = 0;
  bool l, turn, flying;

  k_mutex_lock(&state_lock, K_FOREVER);
  if (fireRequest) { doFire = true; fireRequest = false; fa = fireAngle; fc = fireCharge; }
  if (aimChanged)  { doAim = true;  aimChanged = false; }
  a = angle; c = charge; l = loaded; turn = myTurn;
  flying = (int32_t)(flightUntil - k_uptime_get_32()) > 0;
  k_mutex_unlock(&state_lock);

  uint32_t now = millis();
  if (doFire) Bridge.notify("on_fire", fa, fc);
  if (doAim || now - lastAimSent > 1000) {
    Bridge.notify("on_aim", a, c, l);
    lastAimSent = now;
  }

  // 3색 LED: 비행 중 파랑 깜빡 / 내 차례+장전 완료 초록 / 내 차례+장전 중 빨강 / 상대 차례 노랑
  if (flying)          setLed(false, false, (now / 100) % 2);
  else if (!turn)      setLed(true, true, false);
  else if (l)          setLed(false, true, false);
  else                 setLed(true, false, false);

  delay(20);
}
