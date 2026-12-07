// Arduino UNO of the robot car (ELEGOO Smart Robot Car V4.0: TB6612 motor driver, MPU6050).
// A rewrite of ELEGOO's SmartRobotCarV4.0_V1_20230201 (see git history) for driving over the
// ESP32 camera board. It speaks the same serial protocol (commands used here: README.md) and
// drops what these cars do not use: ELEGOO's autonomous modes (obstacle avoidance, following,
// line tracking), IR remote, light commands. The ultrasonic distance sensor is read all the time
// (sonar.cpp) and can stop forward driving (N:134).
//
// Safety: soft start and pause before reversing (motors.cpp), link watchdog (stops driving
// when the ESP32's heartbeats stop), stop when pushing against something (and optionally on a
// jolt, or when the distance sensor sees something close ahead), loop never blocks while driving (servo moves in the background).
//
// Per-car settings (gyro gain and direction, straight hold, bump checks) can be set over the
// serial line; the web server sends them from its config after connecting and after {ready}.
#include <avr/wdt.h>
#include <EEPROM.h>
#include <FastLED.h>
#include <Servo.h>

#include "gyro.h"
#include "motors.h"
#include "sonar.h"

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
const float STRAIGHT_KP = 2;                 // forward/backward: PWM steps per degree off course (N:130)
const float STRAIGHT_KI = 0;                 // ... plus per degree-second off course (N:130; 0: off)
const float STRAIGHT_I_LIMIT = 60;           // the integral part corrects by at most this many PWM steps
const unsigned long SERVO_MOVE_MS = 500;     // servo powered this long after a move
const float TURN_LEAD_START_S = 0.05;        // turning: brake this long before the angle is reached;
                                             // learned from how far each turn coasts after the brake
const unsigned long TURN_SETTLE_MS = 300;    // ... and measure the angle this long after the brake
const unsigned long TURN_STALL_MS = 600;     // turning slower than TURN_STALL_DPS this long: stuck
const float TURN_STALL_DPS = 10;
const int LINE_LIFTED = 950;                 // line sensor: all three above this = lifted
const uint8_t BUMP_DEFAULT = 0;              // impact: stop on a jolt of this many 0.1 g (N:121; 0: off, the default:
                                             // wall hits on car 1 gave 2.6-3.2 g, but free driving once 3.8 g too) ...
const unsigned long BUMP_SETTLE_MS = 300;    // ... except this soon after a sudden speed change (start,
                                             // steering, slowing down): the car jerks by itself then
const uint8_t PUSH_DEFAULT_DEG = 10;         // pushing: driving straight, this far off course ... (N:128)
const uint16_t PUSH_DEFAULT_MS = 400;        // ... for this long: something holds the car (free driving: < 7 degrees)
const uint8_t PUSH_MIN_SPEED = 60;           // only from this speed on
const uint8_t RANGE_STOP_DEFAULT = 0;        // driving forward: stop when the distance sensor reads closer than this
                                             // many cm (N:134; 0: off) ...
const uint8_t RANGE_STOP_READINGS = 2;       // ... this many readings in a row (60 ms apart; one can be a stray echo)
const unsigned long LEARN_SIGN_MS = 300;     // spinning this long the "wrong" way: gyro is mounted the other way
const int EEPROM_MAGIC = 0, EEPROM_SIGN = 1;      // magic 0xA5: learned from spins, 0xA4: set with N:129
const int EEPROM_TRIM_MAGIC = 2, EEPROM_TRIM = 3;  // gyro rest target (N:125), 2 bytes
const int EEPROM_GAIN_MAGIC = 5, EEPROM_GAIN = 6;  // gyro gain x 100 (N:126), 2 bytes
const int EEPROM_LEAD_MAGIC = 8, EEPROM_LEAD = 9;  // learned turn coasting time, 2 ms units
const uint8_t LEAD_SAVE_STEP = 3;                  // ... written when it moved by 3 units (6 ms) or more

enum Mode : uint8_t { STANDBY, DRIVE, TIMED, TURN };
// values of N:102 D1
enum Direction : uint8_t {
  SIDES, FORWARD, BACKWARD, LEFT, RIGHT, LEFT_FORWARD, LEFT_BACKWARD, RIGHT_FORWARD, RIGHT_BACKWARD
};

static Mode mode = STANDBY;
static Direction direction = SIDES;  // SIDES: speeds per side (N:1, N:4)
static uint8_t speed = 0;
static int sideLeft = 0, sideRight = 0;
static float course = 0;             // heading to hold while driving straight
static float straightKp = STRAIGHT_KP, straightKi = STRAIGHT_KI;
static float courseIntegral = 0;     // degree-seconds off course since the course was taken
static unsigned long lastDriveMs = 0;

static bool linked = false;          // the ESP32 passes on heartbeats of a client
static unsigned long lastMessage = 0;

static unsigned long timedUntil = 0;
static bool timedLimit = false;
static char timedH[16];

struct Turn {
  Direction direction;
  uint8_t speed;
  float start, target;              // degrees
  unsigned long started, timeout, braked, slowSince;
  bool braking;
  float rateAtBrake, turnedAtBrake;
  char h[16];
};
static Turn turn;
static float turnLead = TURN_LEAD_START_S;

// +1 when yaw() grows turning clockwise (seen from above), -1 when the gyro is mounted the other
// way round; learned from spins on the spot, kept in EEPROM
static int8_t clockwise = 1;
static bool learnSign = true;        // false: set with N:129, spins do not change it
static unsigned long wrongSignSince = 0;

static uint8_t bumpLimit = BUMP_DEFAULT;  // 0.1 g, 0 = off
static float joltMax = 0;                 // largest jolt the impact check saw since the last N:122
static uint8_t pushDeg = PUSH_DEFAULT_DEG;  // 0 = off
static uint16_t pushMs = PUSH_DEFAULT_MS;
static bool offCourse = false;            // off course by pushDeg or more, since offCourseSince
static unsigned long offCourseSince = 0;
static float offCoursePeak = 0;           // largest error since offCourseSince
const float PUSH_BACK_DEG = 2;            // turned back towards the course by this much: the hold works, start again
static float offCourseMax = 0;            // largest course error while driving straight since the last N:122
static uint8_t rangeStop = RANGE_STOP_DEFAULT;  // cm, 0 = off
static unsigned long blockedAt = 0;       // last {blocked}; 0: none
const uint16_t BLOCKED_HOLD_MS = 500;     // drive commands after {blocked} are ignored this long

static float battery = 0;      // smoothed
static float batteryNow = 0;   // latest reading
static bool lowBattery = false;

static CRGB led[1];
enum LedMode : uint8_t { LED_OFF, LED_STATUS, LED_COLOUR };
static LedMode ledMode = LED_OFF;  // N:132; off after each start
static uint32_t ledColour = 0;     // LED_COLOUR: 0xRRGGBB
static uint8_t ledBrightness = 10; // N:133, 1..255, for every mode and the low battery flash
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

// degrees turned clockwise since start
static float heading() { return clockwise * gyro::yaw(); }

// a turn always answers {H_<degrees turned>}: when done, and also when something else ends it
// (stop, another drive command, the button, the link watchdog), with the angle so far
static void answerTurn() {
  Serial.print('{');
  Serial.print(turn.h);
  Serial.print('_');
  Serial.print((int)(fabs(gyro::yaw() - turn.start) + 0.5));
  Serial.print('}');
}

static void standby() {
  if (mode == TURN) {
    answerTurn();
  }
  mode = STANDBY;
  direction = SIDES;
  sideLeft = sideRight = 0;
  motors::stop();
}

// direction and speed, keeping the mode
static void steer(Direction d, uint8_t s) {
  if (d != direction && (d == FORWARD || d == BACKWARD)) {
    course = heading();
    courseIntegral = 0;
  }
  direction = d;
  speed = s;
}

static void drive(Direction d, uint8_t s, Mode m) {
  if (mode == TURN) {
    answerTurn();
  }
  if (mode == STANDBY || mode == TURN) {
    direction = SIDES;  // new straight move: take the current heading as course
  }
  mode = m;
  steer(d, s);
}

static void driveSides(int left, int right) {
  if (mode == TURN) {
    answerTurn();
  }
  if (mode != DRIVE || direction != SIDES) {
    sideLeft = sideRight = 0;
  }
  mode = DRIVE;
  direction = SIDES;
  sideLeft = left;
  sideRight = right;
}

static int clampSpeed(long v) { return constrain(v, 0, 255); }

static bool driving() { return mode == DRIVE || mode == TIMED || mode == TURN; }

// a spin on the spot shows which way the gyro counts (the motor wiring is known to be right)
static void learnClockwise() {
  bool spinning = learnSign && driving() && (direction == LEFT || direction == RIGHT)
                  && abs(motors::left()) >= 50 && abs(motors::right()) >= 50;
  float rate = gyro::rate();
  if (!spinning || fabs(rate) < 30) {
    wrongSignSince = 0;
    return;
  }
  int8_t seen = (rate > 0) == (direction == RIGHT) ? 1 : -1;
  if (seen == clockwise) {
    wrongSignSince = 0;
  } else if (wrongSignSince == 0) {
    wrongSignSince = millis();
  } else if (millis() - wrongSignSince > LEARN_SIGN_MS) {
    clockwise = seen;
    course = -course;  // keep holding the same real direction
    courseIntegral = 0;
    EEPROM.update(EEPROM_MAGIC, 0xA5);
    EEPROM.update(EEPROM_SIGN, (uint8_t)clockwise);
    wrongSignSince = 0;
  }
}

// motor speeds for the current direction; straight moves are held on course with the gyro:
// off course to the right (clockwise) -> right side faster. PI: straightKp per degree off course,
// straightKi per degree-second (takes out a steady pull to one side, which P alone leaves as an offset)
static void applyDrive() {
  int s = speed, left = 0, right = 0;
  int e = 0;
  unsigned long now = millis();
  if ((direction == FORWARD || direction == BACKWARD) && gyro::ok() && s > 0) {
    float error = heading() - course;
    float dt = (now - lastDriveMs) / 1000.0;
    if (straightKi > 0 && dt < 0.1) {  // (a longer gap: the first call of a move)
      float limit = STRAIGHT_I_LIMIT / straightKi;
      courseIntegral = constrain(courseIntegral + error * dt, -limit, limit);
    }
    e = (int)lround(straightKp * error + straightKi * courseIntegral);
  }
  lastDriveMs = now;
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

/* ---------- turning by an angle (N:120) ---------- */

// the learned coasting time survives a restart (so the first turn after switching on is precise
// too); written only when it moved by LEAD_SAVE_STEP, so a settled value does not wear the EEPROM
static void saveTurnLead() {
  uint8_t units = (uint8_t)lround(turnLead * 500);
  uint8_t stored = EEPROM.read(EEPROM_LEAD);
  if (EEPROM.read(EEPROM_LEAD_MAGIC) != 0xA8 || abs((int)units - (int)stored) >= LEAD_SAVE_STEP) {
    EEPROM.update(EEPROM_LEAD_MAGIC, 0xA8);
    EEPROM.update(EEPROM_LEAD, units);
  }
}

static void startTurn(Direction d, int degrees, uint8_t s) {
  standby();
  mode = TURN;
  turn.direction = d;
  turn.speed = s;
  turn.start = gyro::yaw();
  turn.target = degrees;
  turn.started = millis();
  turn.timeout = 2000 + 40UL * degrees;
  turn.slowSince = 0;
  turn.braking = false;
  strcpy(turn.h, h);
  steer(d, s);
}

// pushing against something: driving straight, the car is turned off course and the straight hold
// cannot bring it back (the car twists against the obstacle)
static bool pushing() {
  bool straight = (mode == DRIVE || mode == TIMED) && (direction == FORWARD || direction == BACKWARD)
                  && speed >= PUSH_MIN_SPEED && gyro::ok();
  float off = straight ? fabs(heading() - course) : 0;
  offCourseMax = max(offCourseMax, off);
  if (pushDeg == 0 || off < pushDeg) {
    offCourse = false;
    return false;
  }
  if (!offCourse || off < offCoursePeak - PUSH_BACK_DEG) {  // after a curve the car overshoots, then comes back
    offCourse = true;
    offCourseSince = millis();
    offCoursePeak = off;
  }
  offCoursePeak = max(offCoursePeak, off);
  return millis() - offCourseSince >= pushMs;
}

// driving towards what the distance sensor looks at (it faces straight ahead)
static bool forwards() {
  if (mode != DRIVE && mode != TIMED) {
    return false;
  }
  if (direction == SIDES) {
    return sideLeft > 0 && sideRight > 0;
  }
  return direction == FORWARD || direction == LEFT_FORWARD || direction == RIGHT_FORWARD;
}

// the car hit something (a jolt), pushes against it or the distance sensor sees it close ahead: stop and
// say so ({blocked}{B_impact}, {blocked}{B_push} or {blocked}{B_range}; a turn still answers with its
// angle). Returns true if it stopped.
static bool bumped() {
  if (!driving() || motors::idle() || (mode == TURN && turn.braking)) {
    offCourse = false;
    return false;
  }
  const __FlashStringHelper *why = NULL;
  if (rangeStop != 0 && forwards() && sonar::closer(rangeStop) >= RANGE_STOP_READINGS) {
    why = F("range");
  }
  if (!why && millis() - motors::lastJump() >= BUMP_SETTLE_MS) {  // right after a speed change the car jerks by itself
    float jolt = gyro::jolt();
    joltMax = max(joltMax, jolt);
    if (bumpLimit != 0 && jolt * 10 >= bumpLimit) {
      why = F("impact");
    }
  }
  if (!why && pushing()) {
    why = F("push");
  }
  if (!why) {
    return false;
  }
  offCourse = false;
  Serial.print(F("{blocked}{B_"));
  Serial.print(why);
  Serial.print('}');
  blockedAt = millis() | 1;  // (0: none) commands already on their way must not drive on into it
  if (mode == TURN) {
    turn.rateAtBrake = 0;  // nothing to learn from this one
    turn.turnedAtBrake = fabs(gyro::yaw() - turn.start);
    motors::brake();
    turn.braking = true;
    turn.braked = millis();
  } else {
    standby();
  }
  return true;
}

// spins until the gyro has seen the angle (minus what the car turns on after the brake), brakes,
// waits, then answers {H_<degrees actually turned>}
static void turnStep() {
  float turned = fabs(gyro::yaw() - turn.start);
  unsigned long now = millis();
  if (turn.braking) {
    if (now - turn.braked >= TURN_SETTLE_MS) {
      if (turn.rateAtBrake > 30) {  // learn the coasting time from a proper turn
        float coast = (turned - turn.turnedAtBrake) / turn.rateAtBrake;
        turnLead = constrain(0.6 * turnLead + 0.4 * coast, 0.0, 0.3);
        saveTurnLead();
      }
      standby();  // answers with the angle
    }
    return;
  }
  float rate = fabs(gyro::rate());
  bool stalled = false;
  if (now - turn.started > 1000 && rate < TURN_STALL_DPS) {  // after the soft start
    if (turn.slowSince == 0) {
      turn.slowSince = now;
    }
    stalled = now - turn.slowSince > TURN_STALL_MS;
  } else {
    turn.slowSince = 0;
  }
  if (turn.target - turned <= rate * turnLead || now - turn.started > turn.timeout || stalled) {
    turn.rateAtBrake = rate;
    turn.turnedAtBrake = turned;
    motors::brake();
    turn.braking = true;
    turn.braked = now;
    return;
  }
  applyDrive();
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

/* ---------- recording for tuning a stall/bump detection (N:127) ---------- */

// While on and the motors run: every RECORD_MS one line
//   {J_<left>,<right>,<vibration>,<peak>,<x>,<y>,<turn>,<battery>}
// left/right: motor PWM now; vibration: RMS of the jolt, peak: largest jolt, x/y: mean jolt per axis
// (signed), all in 0.01 g; turn: mean |gyro rate| in deg/s; battery: lowest reading in 0.01 V.
// A line is skipped when the serial buffer has no room (9600 baud: never block the loop).
const unsigned long RECORD_MS = 100;
static bool recording = false;
static struct {
  unsigned long started;
  uint16_t lastReading;
  uint8_t n;
  float sumSq, peak, sumX, sumY, sumRate, batteryMin;
} rec;

static void recordRestart() {
  rec.started = millis();
  rec.n = 0;
  rec.sumSq = rec.peak = rec.sumX = rec.sumY = rec.sumRate = 0;
  rec.batteryMin = 99;
}

static void record() {
  if (!recording || motors::idle()) {
    recordRestart();
    return;
  }
  if (gyro::readings() != rec.lastReading) {
    rec.lastReading = gyro::readings();
    float j = gyro::jolt();
    rec.n++;
    rec.sumSq += j * j;
    rec.peak = max(rec.peak, j);
    rec.sumX += gyro::joltX();
    rec.sumY += gyro::joltY();
    rec.sumRate += fabs(gyro::rate());
    rec.batteryMin = min(rec.batteryMin, batteryNow);
  }
  if (millis() - rec.started < RECORD_MS || rec.n == 0) {
    return;
  }
  char line[56];
  int len = snprintf(line, sizeof line, "{J_%d,%d,%d,%d,%d,%d,%d,%d}", motors::left(), motors::right(),
                     (int)(100 * sqrt(rec.sumSq / rec.n) + 0.5), (int)(100 * rec.peak + 0.5),
                     (int)(100 * rec.sumX / rec.n), (int)(100 * rec.sumY / rec.n), (int)(rec.sumRate / rec.n + 0.5),
                     (int)(100 * rec.batteryMin + 0.5));
  if (Serial.availableForWrite() >= len) {
    Serial.print(line);
  }
  recordRestart();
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
    if (gyro::ok()) {  // heading: degrees clockwise since start, 0..359
      int deg = ((long)floor(heading() + 0.5) % 360 + 360) % 360;
      Serial.print(F("{Y_"));
      Serial.print(deg);
      Serial.print('}');
    }
    Serial.print(F("{D_"));  // distance ahead in cm: 0 nothing within range, -1 no sensor
    Serial.print(sonar::cm());
    Serial.print('}');
    return;
  }
  if (!findKey(msg, "N")) {
    return;
  }
  long n = number(msg, "N"), d1 = number(msg, "D1"), d2 = number(msg, "D2"), d3 = number(msg, "D3");
  text(msg, "H", h, sizeof h);

  bool moves = n == 1 || n == 2 || n == 3 || n == 4 || n == 120
               || (n == 102 && d1 >= FORWARD && d1 <= RIGHT_BACKWARD);
  if (moves && blockedAt != 0 && (long)(millis() - blockedAt) < (long)BLOCKED_HOLD_MS) {
    if (h[0]) {
      reply(h, F("blocked"));
    }
    return;
  }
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
        reply(h, F("bad"));
        break;
      }
      long t = n == 2 ? number(msg, "T") : 0;
      drive(d, clampSpeed(d2), t > 0 ? TIMED : DRIVE);
      if (t > 0) {
        timedLimit = true;
        timedUntil = millis() + t;
        strcpy(timedH, h);
      } else {
        reply(h, F("ok"));  // no time limit: answered at once, as N:3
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
    case 120: {  // turn by an angle: D1 3 left / 4 right, D2 degrees (1..360), D3 speed; {H_<degrees turned>} when done
      if ((d1 != LEFT && d1 != RIGHT) || d2 < 1 || d2 > 360) {
        break;
      }
      if (!gyro::ok()) {
        reply(h, F("nogyro"));
        break;
      }
      startTurn((Direction)d1, d2, d3 > 0 ? clampSpeed(d3) : 90);
      break;
    }
    case 128:  // pushing: stop when driving straight D1 degrees off course (0: off) for D2 ms (default 10, 400)
      pushDeg = constrain(d1, 0, 90);
      if (d2 > 0) {
        pushMs = constrain(d2, 50, 5000);
      }
      reply(h, F("ok"));
      break;
    case 121:  // impact: stop on a jolt of D1 x 0.1 g (0: off, the default)
      bumpLimit = constrain(d1, 0, 40);
      reply(h, F("ok"));
      break;
    case 127:  // recording for tuning: D1 1 on / 0 off (see record())
      recording = d1 == 1;
      recordRestart();
      reply(h, F("ok"));
      break;
    case 122:  // since the last N:122: largest jolt the impact check saw (0.01 g) and largest course error
               // while driving straight (degrees): {H_<jolt>,<degrees>}
      Serial.print('{');
      Serial.print(h);
      Serial.print('_');
      Serial.print((int)(joltMax * 100 + 0.5));
      Serial.print(',');
      Serial.print((int)(offCourseMax + 0.5));
      Serial.print('}');
      joltMax = offCourseMax = 0;
      break;
    case 123: {  // gyro diagnosis: {H_<id>,<dlpf>,<gyro cfg>,<accel cfg>,<ax>,<ay>,<az>,<gx>,<gy>,<gz>,<z trim>} (raw), {H_none}
      uint8_t config[4];
      int16_t values[7];
      if (!gyro::raw(config, values)) {
        reply(h, F("none"));
        break;
      }
      Serial.print('{');
      Serial.print(h);
      Serial.print('_');
      for (uint8_t i = 0; i < 4; i++) {
        Serial.print(config[i]);
        Serial.print(',');
      }
      for (uint8_t i = 0; i < 7; i++) {
        Serial.print(values[i]);
        Serial.print(i < 6 ? ',' : '}');
      }
      break;
    }
    case 124:  // gyro range D1 0..3 (+-250, 500, 1000, 2000 deg/s), until the next start: {H_ok} / {H_bad}
      reply(h, gyro::setRange(d1) ? F("ok") : F("bad"));
      break;
    case 125: {  // trim the gyro to read D1 x 100 at rest (car standing still), kept in EEPROM: {H_ok}
      int target = constrain(d1, -300, 300) * 100;
      if (driving() || !gyro::retrim(target)) {
        reply(h, F("bad"));
        break;
      }
      EEPROM.update(EEPROM_TRIM_MAGIC, 0xA6);
      EEPROM.update(EEPROM_TRIM, (uint8_t)(target >> 8));
      EEPROM.update(EEPROM_TRIM + 1, (uint8_t)(target & 0xFF));
      reply(h, F("ok"));
      break;
    }
    case 126: {  // gyro gain D1 / 100 (50..2000), for a chip that reads too little; kept in EEPROM: {H_ok}
      if (d1 < 50 || d1 > 2000) {
        reply(h, F("bad"));
        break;
      }
      gyro::setGain(d1 / 100.0);
      EEPROM.update(EEPROM_GAIN_MAGIC, 0xA7);
      EEPROM.update(EEPROM_GAIN, (uint8_t)(d1 >> 8));
      EEPROM.update(EEPROM_GAIN + 1, (uint8_t)(d1 & 0xFF));
      reply(h, F("ok"));
      break;
    }
    case 129:  // gyro direction: D1 1 / -1 set (spins no longer change it), 0 learn from spins again; EEPROM
      if (d1 == 1 || d1 == -1) {
        if (d1 != clockwise) {
          course = -course;
          courseIntegral = 0;
        }
        clockwise = d1;
        learnSign = false;
        EEPROM.update(EEPROM_MAGIC, 0xA4);
        EEPROM.update(EEPROM_SIGN, (uint8_t)clockwise);
      } else if (d1 == 0) {
        learnSign = true;
        EEPROM.update(EEPROM_MAGIC, 0xA5);
      } else {
        reply(h, F("bad"));
        break;
      }
      reply(h, F("ok"));
      break;
    case 130:  // straight hold: D1 Kp x 10 (PWM per degree), D2 Ki x 10 (per degree-second), 0..200; until restart
      if (d1 < 0 || d1 > 200 || d2 < 0 || d2 > 200) {
        reply(h, F("bad"));
        break;
      }
      straightKp = d1 / 10.0;
      straightKi = d2 / 10.0;
      courseIntegral = 0;
      reply(h, F("ok"));
      break;
    case 132:  // LED: D1 0 off (the default after a start), 1 status colours, 2 fixed colour D2 = 0xRRGGBB
      if (d1 < 0 || d1 > 2 || (d1 == 2 && (d2 < 0 || d2 > 0xFFFFFFL))) {
        reply(h, F("bad"));
        break;
      }
      ledMode = (LedMode)d1;
      if (ledMode == LED_COLOUR) {
        ledColour = (uint32_t)d2;
      }
      reply(h, F("ok"));
      break;
    case 133:  // LED brightness D1 1..255 (default 10), for every mode and the low battery flash; until restart
      if (d1 < 1 || d1 > 255) {
        reply(h, F("bad"));
        break;
      }
      ledBrightness = d1;
      reply(h, F("ok"));
      break;
    case 131: {  // settings: {H_<gain x100>,<direction>,<learning>,<Kp x10>,<Ki x10>,<push deg>,<push ms>,
                 //            <impact 0.1 g>,<rest target / 100>,<range>,<turn coast ms>,<LED mode>,<LED brightness>,<range stop cm>}
      int values[] = {(int)lround(gyro::getGain() * 100), clockwise, learnSign, (int)lround(straightKp * 10),
                      (int)lround(straightKi * 10), pushDeg, (int)pushMs, bumpLimit, gyro::getRestTarget() / 100,
                      gyro::getRange(), (int)lround(turnLead * 1000), ledMode, ledBrightness, rangeStop};
      Serial.print('{');
      Serial.print(h);
      Serial.print('_');
      for (uint8_t i = 0; i < sizeof values / sizeof values[0]; i++) {
        if (i) Serial.print(',');
        Serial.print(values[i]);
      }
      Serial.print('}');
      break;
    }
    case 22: {  // line sensor D1 0 left / 1 middle / 2 right -> {H_<0..1023>}, darker = higher
      uint8_t pins[] = {PIN_LINE_L, PIN_LINE_M, PIN_LINE_R};
      if (d1 >= 0 && d1 <= 2) {
        replyNumber(analogRead(pins[d1]));
      }
      break;
    }
    case 21:  // distance sensor: {H_<cm>}, 0 nothing within range (~4 m), -1 no sensor
      replyNumber(sonar::cm());
      break;
    case 134:  // driving forward: stop when the distance sensor reads closer than D1 cm (0: off, the default;
               // up to 200), {blocked}{B_range}; until restart
      if (d1 < 0 || d1 > 200) {
        reply(h, F("bad"));
        break;
      }
      rangeStop = d1;
      reply(h, F("ok"));
      break;
    case 23:  // lifted off the ground? {H_true} / {H_false}
      reply(h, lifted() ? F("true") : F("false"));
      break;
    case 100:  // stop everything; the ESP32 sends it when its client leaves
      standby();
      linked = false;
      Serial.print(F("{ok}"));
      break;
    case 102:  // joystick: D1 direction 1..8 (9 stop), D2 speed (0: stop); no reply
      if (d1 >= FORWARD && d1 <= RIGHT_BACKWARD && d2 > 0) {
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
    if (mode == DRIVE || mode == TIMED || mode == TURN) {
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
  batteryNow = v;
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

// N:132: off (default), a fixed colour, or status (at the N:133 brightness): standby breathing violet (blue while a client is
// connected), driving violet. In every mode a low battery shows as a red flash every 3 s.
static void showLed() {
  static unsigned long last = 0;
  if (millis() - last < 20) {
    return;
  }
  last = millis();
  CRGB colour = CRGB::Black;
  uint8_t level = 0;
  if (ledMode == LED_COLOUR) {
    colour = CRGB(ledColour);
    level = ledBrightness;
  } else if (ledMode == LED_STATUS) {
    colour = CRGB::Violet;
    level = ledBrightness;
    if (mode == STANDBY) {  // breathing: 0 .. brightness .. 0 in 2 s
      colour = linked ? CRGB::Blue : CRGB::Violet;
      unsigned long phase = millis() % 2000;
      level = (phase < 1000 ? phase : 2000 - phase) * ledBrightness / 1000;
    }
  }
  if (lowBattery && millis() % 3000 < 300) {
    colour = CRGB::Red;
    level = ledBrightness;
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
  sonar::init();
  servoMove(1, 9);
  servoMove(2, 9);
  if (EEPROM.read(EEPROM_TRIM_MAGIC) == 0xA6) {
    gyro::setRestTarget((int16_t)((EEPROM.read(EEPROM_TRIM) << 8) | EEPROM.read(EEPROM_TRIM + 1)));
  }
  if (EEPROM.read(EEPROM_GAIN_MAGIC) == 0xA7) {
    gyro::setGain(((EEPROM.read(EEPROM_GAIN) << 8) | EEPROM.read(EEPROM_GAIN + 1)) / 100.0);
  }
  gyro::init();  // measures the gyro offset: the car should stand still
  uint8_t signMagic = EEPROM.read(EEPROM_MAGIC);
  if (signMagic == 0xA5 || signMagic == 0xA4) {
    clockwise = (int8_t)EEPROM.read(EEPROM_SIGN) < 0 ? -1 : 1;
    learnSign = signMagic == 0xA5;
  }
  if (EEPROM.read(EEPROM_LEAD_MAGIC) == 0xA8) {
    turnLead = constrain(EEPROM.read(EEPROM_LEAD) / 500.0, 0.0, 0.3);
  }
  wdt_enable(WDTO_2S);
  Serial.print(F("{ready}"));
}

void loop() {
  wdt_reset();
  readSerial();
  checkLink();
  readBattery();
  readButton();
  sonar::update();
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
    case TURN:
      turnStep();
      break;
    default:
      break;
  }
  bumped();
  record();
  learnClockwise();
  motors::update();
  gyro::update(motors::idle());
  servoUpdate();
  showLed();
}
