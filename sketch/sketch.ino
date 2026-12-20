#include <Arduino_RouterBridge.h>
#include <Arduino_LED_Matrix.h>
#include <zephyr/kernel.h>

ArduinoLEDMatrix matrix;

const int FIRE_PIN = 2;  // 엔코더 SW (누르면 LOW)
const int ENCODER_CLK_PIN = 4;
const int ENCODER_DT_PIN = 5;
const int JUMP_PIN = 3;
const int ITEM_PIN = 6;   // 조이스틱 누르기(SW) → 아이템 사용 (누르면 LOW)
const int JOYSTICK_X_PIN = A0;
const int JOYSTICK_Y_PIN = A1;
// 버튼을 한 번 누를 때 접점이 여러 번 튀는 것(채터링)을 무시하는 시간
const unsigned long BUTTON_DEBOUNCE_MS = 300;
const unsigned long SENSOR_SAMPLE_INTERVAL_MS = 50;

// ===== 조이스틱 설정 =====
// 오른쪽으로 밀었는데 왼쪽으로 가면 INVERT_X = true,
// X/Y가 바뀌어 있으면(좌우로 밀었는데 조준이 바뀌면) SWAP_XY = true
const bool SWAP_XY = false;
const bool INVERT_X = false;
// 조이스틱을 위로 밀면 포신이 내려가서 기본값을 true로 바꿈 (반대로 되면 false)
const bool INVERT_Y = true;
// 시작할 때 손을 뗀 상태의 값을 중앙으로 삼는다 (켜는 동안 조이스틱을 만지지 말 것)
int joyCenterX = 512;
int joyCenterY = 512;

// 인터럽트와 타이머는 표시만 하고, 처리는 loop()에서 한다
volatile bool firePending = false;
volatile bool jumpPending = false;
volatile bool itemPending = false;
volatile bool samplePending = false;
volatile unsigned long lastFireEdge = 0;
volatile unsigned long lastJumpEdge = 0;
volatile unsigned long lastItemEdge = 0;
struct k_timer sampleTimer;

// 누른 순간(FALLING) 바로 기록한다.
// 예전에는 loop()에서 "아직 눌려 있는지(LOW)"를 다시 확인했는데,
// loop()가 Bridge.call(센서 전송)로 잠깐 멈춰 있는 사이에 손을 떼면
// 짧게 누른 점프/발사가 통째로 무시되었다.
void onFireInterrupt() {
  unsigned long now = millis();
  if (now - lastFireEdge >= BUTTON_DEBOUNCE_MS) {
    lastFireEdge = now;
    firePending = true;
  }
}
void onJumpInterrupt() {
  unsigned long now = millis();
  if (now - lastJumpEdge >= BUTTON_DEBOUNCE_MS) {
    lastJumpEdge = now;
    jumpPending = true;
  }
}
// 조이스틱 버튼은 인터럽트 대신 loop()에서 직접 읽는다.
// STM32는 같은 번호의 핀끼리 인터럽트 선을 같이 써서, D6에 인터럽트를 걸면
// 다른 핀(발사·점프·엔코더)과 겹쳐 아예 동작하지 않을 수 있다.
// 버튼은 보통 0.1초 넘게 누르고 있으므로 loop()에서 읽어도 놓치지 않는다.
bool itemWasPressed = false;
unsigned long itemChangedAt = 0;
const unsigned long ITEM_STABLE_MS = 30;   // 이 시간 이상 같은 상태여야 인정 (채터링 방지)

void pollItemButton() {
  bool pressed = digitalRead(ITEM_PIN) == LOW;
  unsigned long now = millis();
  if (pressed == itemWasPressed) {
    itemChangedAt = now;
    return;
  }
  if (now - itemChangedAt < ITEM_STABLE_MS) return;
  itemWasPressed = pressed;
  itemChangedAt = now;
  if (pressed && now - lastItemEdge >= BUTTON_DEBOUNCE_MS) {
    lastItemEdge = now;
    itemPending = true;
  }
}
void onSampleTimer(struct k_timer *timer) { samplePending = true; }

// 중앙값(center)을 512로 옮기고 양쪽 끝을 0/1023으로 맞춘다.
// 조이스틱을 5V에 꽂았거나 모듈마다 중앙이 달라서 손을 떼도 512가 아니면
// 게임이 "계속 오른쪽으로 민다"고 판단해 탱크가 혼자 움직이고,
// 이동 거리를 다 써 버려 정작 조작할 때는 안 움직였다.
int normalizeAxis(int raw, int center, bool invert) {
  long value;
  if (raw >= center) {
    value = 512 + (long)(raw - center) * 511 / max(1, 1023 - center);
  } else {
    value = 512 - (long)(center - raw) * 512 / max(1, center);
  }
  if (value < 0) value = 0;
  if (value > 1023) value = 1023;
  return invert ? 1023 - (int)value : (int)value;
}

int averageRead(int pin) {
  long sum = 0;
  for (int i = 0; i < 32; i++) {
    sum += analogRead(pin);
    delay(3);
  }
  return (int)(sum / 32);
}

void calibrateJoystick() {
  int cx = averageRead(JOYSTICK_X_PIN);
  int cy = averageRead(JOYSTICK_Y_PIN);
  // 선이 빠져 값이 끝에 붙어 있으면 보정하지 않고 512를 그대로 쓴다
  joyCenterX = (cx > 150 && cx < 870) ? cx : 512;
  joyCenterY = (cy > 150 && cy < 870) ? cy : 512;
}

const int8_t ENCODER_TABLE[16] = {
   0,  1, -1,  0,
  -1,  0,  0,  1,
   1,  0,  0, -1,
   0, -1,  1,  0
};

volatile uint8_t lastEncoderState = 0;
volatile int8_t encoderAccum = 0;
volatile int encoderSteps = 0;

void onEncoderInterrupt() {
  uint8_t state = (digitalRead(ENCODER_CLK_PIN) << 1) | digitalRead(ENCODER_DT_PIN);
  uint8_t idx = ((lastEncoderState << 2) | state) & 0x0F;
  lastEncoderState = state;
  encoderAccum += ENCODER_TABLE[idx];

  // KY-040 등 일반 엔코더는 한 클릭당 4상태 변화 (2상태 엔코더면 4 -> 2)
  if (encoderAccum >= 4) {
    encoderAccum = 0;
    encoderSteps--;
  } else if (encoderAccum <= -4) {
    encoderAccum = 0;
    encoderSteps++;
  }
}

uint8_t frame[8][13] = {0};

struct Glyph {
  char ch;
  uint8_t rows[7];
};

const Glyph FONT[] = {
  {'A', {0b01110, 0b10001, 0b10001, 0b11111, 0b10001, 0b10001, 0b10001}},
  {'C', {0b01110, 0b10001, 0b10000, 0b10000, 0b10000, 0b10001, 0b01110}},
  {'D', {0b11110, 0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b11110}},
  {'E', {0b11111, 0b10000, 0b10000, 0b11110, 0b10000, 0b10000, 0b11111}},
  {'F', {0b11111, 0b10000, 0b10000, 0b11110, 0b10000, 0b10000, 0b10000}},
  {'G', {0b01110, 0b10001, 0b10000, 0b10111, 0b10001, 0b10001, 0b01111}},
  {'H', {0b10001, 0b10001, 0b10001, 0b11111, 0b10001, 0b10001, 0b10001}},
  {'J', {0b00111, 0b00010, 0b00010, 0b00010, 0b0010, 0b0010, 0b01100}},
  {'K', {0b10001, 0b10010, 0b10100, 0b11000, 0b10100, 0b10010, 0b10001}},
  {'L', {0b10000, 0b10000, 0b10000, 0b10000, 0b10000, 0b10000, 0b11111}},
  {'M', {0b10001, 0b11011, 0b10101, 0b10101, 0b10001, 0b10001, 0b10001}},
  {'N', {0b10001, 0b11001, 0b10101, 0b10011, 0b10001, 0b10001, 0b10001}},
  {'O', {0b01110, 0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b01110}},
  {'P', {0b11110, 0b10001, 0b10001, 0b11110, 0b10000, 0b10000, 0b10000}},
  {'Q', {0b01110, 0b10001, 0b10001, 0b10001, 0b10101, 0b10010, 0b01101}},
  {'R', {0b11110, 0b10001, 0b10001, 0b11110, 0b10100, 0b10010, 0b10001}},
  {'T', {0b11111, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100}},
  {'U', {0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b01110}},
  {'V', {0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b01010, 0b00100}},
  {'W', {0b10001, 0b10001, 0b10001, 0b10101, 0b10101, 0b11011, 0b10001}},
  {'X', {0b10001, 0b10001, 0b01010, 0b00100, 0b01010, 0b10001, 0b10001}},
  {'Y', {0b10001, 0b10001, 0b01010, 0b00100, 0b00100, 0b00100, 0b00100}},
  {'Z', {0b11111, 0b00001, 0b00010, 0b00100, 0b01000, 0b10000, 0b11111}},
  {'2', {0b01110, 0b10001, 0b00001, 0b00110, 0b01000, 0b10000, 0b11111}},
  {'3', {0b11110, 0b00001, 0b00001, 0b01110, 0b00001, 0b00001, 0b11110}},
  {'4', {0b00010, 0b00110, 0b01010, 0b10010, 0b11111, 0b00010, 0b00010}},
  {'6', {0b01110, 0b10000, 0b10000, 0b11110, 0b10001, 0b10001, 0b01110}},
  {'7', {0b11111, 0b00001, 0b00010, 0b00100, 0b01000, 0b01000, 0b01000}},
  {'9', {0b01110, 0b10001, 0b10001, 0b01111, 0b00001, 0b00001, 0b01110}},
  {'-', {0b00000, 0b00000, 0b00000, 0b11111, 0b00000, 0b00000, 0b00000}},
};

const uint8_t* getGlyph(char c) {
  for (size_t i = 0; i < sizeof(FONT) / sizeof(FONT[0]); i++) {
    if (FONT[i].ch == c) return FONT[i].rows;
  }
  return nullptr;
}

void drawTwoChars(char c1, char c2) {
  memset(frame, 0, sizeof(frame));
  const uint8_t* g1 = getGlyph(c1);
  const uint8_t* g2 = getGlyph(c2);

  for (int r = 0; r < 7; r++) {
    for (int col = 0; col < 5; col++) {
      if (g1 && (g1[r] & (1 << (4 - col)))) frame[r + 1][1 + col] = 1;
      if (g2 && (g2[r] & (1 << (4 - col)))) frame[r + 1][7 + col] = 1;
    }
  }
  matrix.renderBitmap(frame, 8, 13);
}

// Python Bridge에서 호출하는 함수
void show_room_code(String code) {
  if (code.length() >= 2) {
    drawTwoChars(code.charAt(0), code.charAt(1));
  }
}

void on_web_cmd(String cmd) {
  // 웹에서 내려온 제어 명령 처리 (필요 시 확장)
}

void setup() {
  pinMode(FIRE_PIN, INPUT_PULLUP);
  pinMode(JUMP_PIN, INPUT_PULLUP);
  pinMode(ITEM_PIN, INPUT_PULLUP);   // 조이스틱 SW에는 풀업 저항이 없어서 내부 풀업 사용
  pinMode(ENCODER_CLK_PIN, INPUT_PULLUP);
  pinMode(ENCODER_DT_PIN, INPUT_PULLUP);
  matrix.begin();
  drawTwoChars('-', '-');

  Bridge.begin();
  Bridge.provide("show_room_code", show_room_code);
  Bridge.provide("on_web_cmd", on_web_cmd);

  lastEncoderState = (digitalRead(ENCODER_CLK_PIN) << 1) | digitalRead(ENCODER_DT_PIN);
  calibrateJoystick();

  attachInterrupt(digitalPinToInterrupt(FIRE_PIN), onFireInterrupt, FALLING);
  attachInterrupt(digitalPinToInterrupt(JUMP_PIN), onJumpInterrupt, FALLING);
  attachInterrupt(digitalPinToInterrupt(ENCODER_CLK_PIN), onEncoderInterrupt, CHANGE);
  attachInterrupt(digitalPinToInterrupt(ENCODER_DT_PIN), onEncoderInterrupt, CHANGE);

  k_timer_init(&sampleTimer, onSampleTimer, NULL);
  k_timer_start(&sampleTimer, K_MSEC(SENSOR_SAMPLE_INTERVAL_MS), K_MSEC(SENSOR_SAMPLE_INTERVAL_MS));
}

void loop() {
  Bridge.update();
  if (firePending) {
    firePending = false;
    Bridge.call("on_hit");
  }

  if (jumpPending) {
    jumpPending = false;
    Bridge.call("on_jump");
  }

  pollItemButton();
  if (itemPending) {
    itemPending = false;
    Bridge.call("on_item");
  }

  if (encoderSteps != 0) {
    int direction = encoderSteps > 0 ? 1 : -1;
    noInterrupts();
    encoderSteps -= direction;
    interrupts();
    Bridge.call("on_power_encoder", direction);
  }

  if (samplePending) {
    samplePending = false;
    int rawA = analogRead(JOYSTICK_X_PIN);
    int rawB = analogRead(JOYSTICK_Y_PIN);
    int rawX = SWAP_XY ? rawB : rawA;
    int rawY = SWAP_XY ? rawA : rawB;
    int centerX = SWAP_XY ? joyCenterY : joyCenterX;
    int centerY = SWAP_XY ? joyCenterX : joyCenterY;
    // x, y: 게임이 쓰는 보정된 값 / rx, ry, cx, cy: 콘솔에서 확인용 원래 값
    String sample = "{\"x\":";
    sample += normalizeAxis(rawX, centerX, INVERT_X);
    sample += ",\"y\":";
    sample += normalizeAxis(rawY, centerY, INVERT_Y);
    sample += ",\"rx\":";
    sample += rawX;
    sample += ",\"ry\":";
    sample += rawY;
    sample += ",\"cx\":";
    sample += centerX;
    sample += ",\"cy\":";
    sample += centerY;
    sample += "}";
    Bridge.call("on_analog_input", sample);
  }
}