#include "motors.h"

// TB6612 shield: A = right side, B = left side; xIN1 HIGH = forward
#define PIN_PWMA 5
#define PIN_PWMB 6
#define PIN_AIN1 7
#define PIN_BIN1 8
#define PIN_STBY 3

namespace motors {

struct Side {
  uint8_t pinPwm, pinDir;
  int target, current;
  unsigned long pausedUntil;
};

static Side sides[2] = {{PIN_PWMB, PIN_BIN1, 0, 0, 0}, {PIN_PWMA, PIN_AIN1, 0, 0, 0}};  // left, right
static unsigned long lastRamp = 0;
static unsigned long jumpedAt = 0;
static bool braking = false;

static int sign(int v) { return (v > 0) - (v < 0); }

static void write() {
  bool any = false;
  for (Side &s : sides) {
    digitalWrite(s.pinDir, s.current >= 0 ? HIGH : LOW);
    analogWrite(s.pinPwm, abs(s.current));
    any = any || s.current != 0;
  }
  digitalWrite(PIN_STBY, any || braking ? HIGH : LOW);  // PWM 0 with the driver on: short brake
}

void init() {
  pinMode(PIN_PWMA, OUTPUT);
  pinMode(PIN_PWMB, OUTPUT);
  pinMode(PIN_AIN1, OUTPUT);
  pinMode(PIN_BIN1, OUTPUT);
  pinMode(PIN_STBY, OUTPUT);
  stop();
}

void set(int left, int right) {
  if (left != 0 || right != 0) {
    braking = false;
  }
  sides[0].target = constrain(left, -255, 255);
  sides[1].target = constrain(right, -255, 255);
  update();
}

void stop() {
  braking = false;
  jumpedAt = millis();
  for (Side &s : sides) {
    s.target = s.current = 0;
  }
  write();
}

void brake() {
  jumpedAt = millis();
  for (Side &s : sides) {
    s.target = s.current = 0;
    s.pausedUntil = millis() + REVERSE_PAUSE_MS;
  }
  braking = true;
  write();
}

void update() {
  unsigned long now = millis();
  unsigned long steps = (now - lastRamp) / RAMP_MS;
  lastRamp += steps * RAMP_MS;
  bool changed = false;
  for (Side &s : sides) {
    int next = s.current;
    if (s.current != 0 && sign(s.target) != sign(s.current)) {
      next = 0;  // stopping or reversing: off at once, then a pause before the other way
      s.pausedUntil = now + REVERSE_PAUSE_MS;
    } else if (abs(s.target) <= abs(s.current)) {
      next = s.target;  // slowing down
    } else if ((long)(now - s.pausedUntil) >= 0) {
      int room = abs(s.target) - abs(s.current);
      next = s.current + sign(s.target) * (int)min((unsigned long)room, steps);
    }
    if (next != s.current) {
      if (s.current == 0 || next == 0 || abs(s.current) - abs(next) >= JUMP) {
        jumpedAt = now;
      }
      s.current = next;
      changed = true;
    }
  }
  if (changed) {
    write();
  }
}

bool idle() {
  return sides[0].current == 0 && sides[1].current == 0 && sides[0].target == 0 && sides[1].target == 0;
}

int left() { return sides[0].current; }
int right() { return sides[1].current; }
unsigned long lastJump() { return jumpedAt; }

}  // namespace motors
