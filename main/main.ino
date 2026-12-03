// Arduino UNO of the robot car (ELEGOO Smart Robot Car V4.0: TB6612 motor driver, MPU6050).
// A rewrite of ELEGOO's SmartRobotCarV4.0_V1_20230201 (see git history) for driving over the
// ESP32 camera board. It speaks the same serial protocol (commands used here: README.md) and
// drops what these cars do not use: distance sensor and line tracking modes, IR remote,
// light commands.
//
// Safety: soft start and pause before reversing (motors.cpp), link watchdog (stops driving
// when the ESP32's heartbeats stop), loop never blocks (servo moves in the background).
#include <avr/wdt.h>
#include <FastLED.h>
#include <Servo.h>

#include "gyro.h"
#include "motors.h"

#define PIN_KEY 2
#define PIN_LED 4
#define PIN_SERVO_PAN 10   // "z" in the protocol
#define PIN_SERVO_TILT 11  // "y"
#define PIN_LINE_R A0
#define PIN_LINE_M A1
#define PIN_LINE_L A2
#define PIN_VOLTAGE A3

const unsigned long LINK_TIMEOUT_MS = 2000;  // no message from the ESP32 for this long: stop
const float LOW_BATTERY_V = 7.0;             // below this for LOW_BATTERY_MS: red flashes
const float BATTERY_OK_V = 7.2;              // ... until it is above this again
const unsigned long LOW_BATTERY_MS = 5000;
const uint8_t STRAIGHT_KP = 2;               // forward/backward: PWM steps per degree off course
const unsigned long SERVO_MOVE_MS = 500;     // servo powered this long after a move
const int LINE_LIFTED = 950;                 // line sensor: all three above this = lifted

enum Mode : uint8_t { STANDBY, DRIVE, TIMED };
// values of N:102 D1
enum Direction : uint8_t {
  SIDES, FORWARD, BACKWARD, LEFT, RIGHT, LEFT_FORWARD, LEFT_BACKWARD, RIGHT_FORWARD, RIGHT_BACKWARD
};

static Mode mode = STANDBY;
static Direction direction = SIDES;  // SIDES: speeds per side (N:1, N:4)
static uint8_t speed = 0;
static int sideLeft = 0, sideRight = 0;
static float course = 0;             // heading to hold while driving straight

static bool linked = false;          // the ESP32 passes on heartbeats of a client
static unsigned long lastMessage = 0;

static unsigned long timedUntil = 0;
static bool timedLimit = false;
static char timedH[16];

static float battery = 0;
static bool lowBattery = false;

static CRGB led[1];
static Servo pan, tilt;
static uint8_t panStep = 9, tiltStep = 9;  // angle / 10, 9 = straight ahead
static unsigned long servoUntil = 0;
static bool servoOn = false;

static char h[16];  // "H" of the current command, echoed in the reply

/* ---------- replies ---------- */

static void reply(const char *tag, const __FlashStringHelper *value) {
  Serial.print('{');
  Serial.print(tag);
  Serial.print('_');
  Serial.print(value);
  Serial.print('}');
}

static void replyNumber(int value) {
  Serial.print('{');
  Serial.print(h);
  Serial.print('_');
  Serial.print(value);
  Serial.print('}');
}

/* ---------- driving ---------- */

static void standby() {
  mode = STANDBY;
  direction = SIDES;
  sideLeft = sideRight = 0;
  motors::stop();
}

// direction and speed, keeping the mode
static void steer(Direction d, uint8_t s) {
  if (d != direction && (d == FORWARD || d == BACKWARD)) {
    course = gyro::yaw();
  }
  direction = d;
  speed = s;
}

static void drive(Direction d, uint8_t s, Mode m) {
  if (mode == STANDBY) {
    direction = SIDES;  // new straight move: take the current heading as course
  }
  mode = m;
  steer(d, s);
}

static void driveSides(int left, int right) {
  if (mode != DRIVE || direction != SIDES) {
    sideLeft = sideRight = 0;
  }
  mode = DRIVE;
  direction = SIDES;
  sideLeft = left;
  sideRight = right;
}

static int clampSpeed(long v) { return constrain(v, 0, 255); }

// motor speeds for the current direction; straight moves are held on course with the gyro
static void applyDrive() {
  int s = speed, left = 0, right = 0;
  int e = 0;
  if ((direction == FORWARD || direction == BACKWARD) && gyro::ok() && s > 0) {
    e = (int)(STRAIGHT_KP * (gyro::yaw() - course));
  }
  switch (direction) {
    case FORWARD: left = clampSpeed(s - e); right = clampSpeed(s + e); break;
    case BACKWARD: left = -clampSpeed(s + e); right = -clampSpeed(s - e); break;
    case LEFT: left = -s; right = s; break;
    case RIGHT: left = s; right = -s; break;
    case LEFT_FORWARD: left = s / 2; right = s; break;
    case LEFT_BACKWARD: left = -s / 2; right = -s; break;
    case RIGHT_FORWARD: left = s; right = s / 2; break;
    case RIGHT_BACKWARD: left = -s; right = -s / 2; break;
    case SIDES: left = sideLeft; right = sideRight; break;
  }
  motors::set(left, right);
}

/* ---------- line sensor (read only) ---------- */

static bool lifted() {
  return analogRead(PIN_LINE_L) > LINE_LIFTED && analogRead(PIN_LINE_M) > LINE_LIFTED
         && analogRead(PIN_LINE_R) > LINE_LIFTED;
}

/* ---------- servo (camera mount, optional) ---------- */

static void servoMove(uint8_t which, uint8_t step) {
  if (which == 1) {
    panStep = constrain(step, 1, 17);  // 10..170 degrees
    pan.attach(PIN_SERVO_PAN);
    pan.write(10 * panStep);
  } else {
    tiltStep = constrain(step, 3, 11);  // 30..110 degrees
    tilt.attach(PIN_SERVO_TILT);
    tilt.write(10 * tiltStep);
  }
  servoUntil = millis() + SERVO_MOVE_MS;
  servoOn = true;
}

static void servoUpdate() {
  if (servoOn && (long)(millis() - servoUntil) >= 0) {
    pan.detach();
    tilt.detach();
    servoOn = false;
  }
}

/* ---------- serial protocol ---------- */

// value of "key" in a flat JSON object: number (also quoted) -> true
static const char *findKey(const char *msg, const char *key) {
  char pattern[8] = "\"";
  strncat(pattern, key, 5);
  strcat(pattern, "\"");
  const char *p = strstr(msg, pattern);
  if (!p) {
    return NULL;
  }
  p += strlen(pattern);
  while (*p == ' ' || *p == ':') {
    p++;
  }
  return p;
}

static long number(const char *msg, const char *key) {
  const char *p = findKey(msg, key);
  if (!p) {
    return 0;
  }
  if (*p == '"') {
    p++;
  }
  return strtol(p, NULL, 10);
}

static void text(const char *msg, const char *key, char *out, uint8_t size) {
  const char *p = findKey(msg, key);
  uint8_t n = 0;
  if (p) {
    if (*p == '"') {
      p++;
    }
    while (*p && *p != '"' && *p != ',' && *p != '}' && n < size - 1) {
      out[n++] = *p++;
    }
  }
  out[n] = 0;
}

// N:2 / N:3 D1 -> direction
static Direction carDirection(long d1) {
  switch (d1) {
    case 1: return LEFT;
    case 2: return RIGHT;
    case 3: return FORWARD;
    case 4: return BACKWARD;
    default: return SIDES;
  }
}

static void handle(const char *msg) {
  lastMessage = millis();
  if (strcmp(msg, "{Heartbeat}") == 0) {
    linked = true;
    Serial.print(F("{V_"));
    Serial.print(battery);
    Serial.print('}');
    return;
  }
  if (!findKey(msg, "N")) {
    return;
  }
  long n = number(msg, "N"), d1 = number(msg, "D1"), d2 = number(msg, "D2"), d3 = number(msg, "D3");
  text(msg, "H", h, sizeof h);

  switch (n) {
    case 1: {  // one or both sides: D1 0 both / 1 right / 2 left, D2 speed, D3 0 stop / 1 forward / 2 backward
      if (d3 == 0) {
        driveSides(0, 0);
      } else if (d3 == 1 || d3 == 2) {
        int v = d3 == 1 ? clampSpeed(d2) : -clampSpeed(d2);
        int left = sideLeft, right = sideRight;
        if (mode != DRIVE || direction != SIDES) {
          left = right = 0;
        }
        if (d1 == 0 || d1 == 2) left = v;
        if (d1 == 0 || d1 == 1) right = v;
        driveSides(left, right);
      }
      reply(h, F("ok"));
      break;
    }
    case 2:  // D1 direction (1 left, 2 right, 3 forward, 4 backward), D2 speed, T ms; {H_ok} when done
    case 3: {  // the same without time limit
      Direction d = carDirection(d1);
      if (d == SIDES) {
        break;
      }
      drive(d, clampSpeed(d2), n == 2 ? TIMED : DRIVE);
      if (n == 2) {
        long t = number(msg, "T");
        timedLimit = t > 0;
        timedUntil = millis() + t;
        strcpy(timedH, h);
      } else {
        reply(h, F("ok"));
      }
      break;
    }
    case 4:  // D1 right side, D2 left side, forward (sides as in ELEGOO's firmware)
      if (d1 == 0 && d2 == 0) {
        driveSides(0, 0);
      } else {
        driveSides(clampSpeed(d2), clampSpeed(d1));
      }
      reply(h, F("ok"));
      break;
    case 5:  // servo D1 1 pan / 2 tilt / 3 both to D2 degrees
      if (d1 == 1 || d1 == 3) servoMove(1, d2 / 10);
      if (d1 == 2 || d1 == 3) servoMove(2, d2 / 10);
      reply(h, F("ok"));
      break;
    case 22: {  // line sensor D1 0 left / 1 middle / 2 right -> {H_<0..1023>}, darker = higher
      uint8_t pins[] = {PIN_LINE_L, PIN_LINE_M, PIN_LINE_R};
      if (d1 >= 0 && d1 <= 2) {
        replyNumber(analogRead(pins[d1]));
      }
      break;
    }
    case 23:  // lifted off the ground? {H_true} / {H_false}
      reply(h, lifted() ? F("true") : F("false"));
      break;
    case 100:  // stop everything; the ESP32 sends it when its client leaves
      standby();
      linked = false;
      Serial.print(F("{ok}"));
      break;
    case 102:  // joystick: D1 direction 1..8 (9 stop), D2 speed; no reply
      if (d1 >= FORWARD && d1 <= RIGHT_BACKWARD) {
        drive((Direction)d1, clampSpeed(d2), DRIVE);
      } else {
        standby();
      }
      break;
    case 106:  // servo steps: D1 1 down, 2 up, 3 left, 4 right, 5 centre
      if (d1 < 1 || d1 > 5) {
        break;
      }
      if (d1 == 1) servoMove(2, tiltStep - 1);
      if (d1 == 2) servoMove(2, tiltStep + 1);
      if (d1 == 3) servoMove(1, panStep + 1);
      if (d1 == 4) servoMove(1, panStep - 1);
      if (d1 == 5) {
        servoMove(1, 9);
        servoMove(2, 9);
      }
      Serial.print(F("{ok}"));
      break;
    case 110:  // stop everything
      standby();
      reply(h, F("ok"));
      break;
    default:
      break;
  }
}

static void readSerial() {
  static char buffer[80];
  static uint8_t length = 0;
  static bool inFrame = false;
  while (Serial.available() > 0) {
    char c = Serial.read();
    if (c == '{') {  // a frame starts (also resyncs after garbage)
      inFrame = true;
      length = 0;
    }
    if (!inFrame) {
      continue;
    }
    if (length >= sizeof buffer - 1) {  // too long: drop it
      inFrame = false;
      continue;
    }
    buffer[length++] = c;
    if (c == '}') {
      buffer[length] = 0;
      inFrame = false;
      handle(buffer);
    }
  }
}

// driving by remote needs the ESP32's heartbeats; without them for LINK_TIMEOUT_MS it stops
static void checkLink() {
  if (linked && millis() - lastMessage > LINK_TIMEOUT_MS) {
    linked = false;
    if (mode == DRIVE || mode == TIMED) {
      standby();
    }
  }
}

/* ---------- battery, button, LED ---------- */

static void readBattery() {
  static unsigned long last = 0, lowSince = 0;
  static bool below = false;
  if (millis() - last < 20) {
    return;
  }
  last = millis();
  float v = analogRead(PIN_VOLTAGE) * 0.0375 * 1.08;  // divider 10k/1.5k, ELEGOO's 8 % correction
  battery = battery == 0 ? v : battery + (v - battery) / 16;
  if (battery < LOW_BATTERY_V) {
    if (!below) {
      below = true;
      lowSince = millis();
    } else if (millis() - lowSince > LOW_BATTERY_MS) {
      lowBattery = true;
    }
  } else {
    below = false;
    if (battery > BATTERY_OK_V) {
      lowBattery = false;
    }
  }
}

// mode button: stop
static void readButton() {
  static bool last = HIGH;
  static unsigned long changed = 0;
  bool state = digitalRead(PIN_KEY);
  if (state != last && millis() - changed > 50) {
    changed = millis();
    last = state;
    if (state == LOW) {
      standby();
    }
  }
}

// standby: breathing violet (blue while a client is connected), driving violet;
// low battery: a red flash every 3 s
static void showLed() {
  static unsigned long last = 0;
  if (millis() - last < 20) {
    return;
  }
  last = millis();
  CRGB colour = CRGB::Violet;
  uint8_t level = 40;
  if (mode == STANDBY) {
    colour = linked ? CRGB::Blue : CRGB::Violet;
    unsigned int phase = millis() % 2000;
    level = phase < 1000 ? phase / 10 : (2000 - phase) / 10;
  }
  if (lowBattery && millis() % 3000 < 300) {
    colour = CRGB::Red;
    level = 60;
  }
  led[0] = colour;
  FastLED.setBrightness(level);
  FastLED.show();
}

/* ---------- main ---------- */

void setup() {
  Serial.begin(9600);
  motors::init();
  pinMode(PIN_KEY, INPUT_PULLUP);
  FastLED.addLeds<NEOPIXEL, PIN_LED>(led, 1);
  servoMove(1, 9);
  servoMove(2, 9);
  gyro::init();  // measures the gyro offset: the car should stand still
  wdt_enable(WDTO_2S);
  Serial.print(F("{ready}"));
}

void loop() {
  wdt_reset();
  readSerial();
  checkLink();
  readBattery();
  readButton();
  switch (mode) {
    case TIMED:
      if (timedLimit && (long)(millis() - timedUntil) >= 0) {
        standby();
        reply(timedH, F("ok"));
        break;
      }
      applyDrive();
      break;
    case DRIVE:
      applyDrive();
      break;
    default:
      break;
  }
  motors::update();
  gyro::update(motors::idle());
  servoUpdate();
  showLed();
}
