// Tests of the UNO firmware on the PC: the sketch runs against fake hardware (stubs/) with a
// fake clock. usage: main/test/run.sh
#include "Arduino.h"
#include "FastLED.h"
#include "Servo.h"
#include "Wire.h"

namespace fake {
unsigned long now_us = 1000000;
int pins[32], pwm[32], analog[32];
std::string serialIn, serialOut;
int servoAngle[32];
bool servoAttached[32];
uint32_t ledColour;
uint8_t ledLevel;
int gyroZ = 0;
bool gyroPresent = true;
}  // namespace fake
FakeSerial Serial;
FakeFastLED FastLED;
FakeWire Wire;

#include "../main.ino"

static int failures = 0;
static void check(const char *name, bool ok, const std::string &detail = "") {
  printf("%s %s%s%s\n", ok ? "PASS" : "FAIL", name, detail.empty() ? "" : "  ", detail.c_str());
  if (!ok) failures++;
}

// wheel speeds as the driver sees them: TB6612 off (STBY low) = 0
static int wheel(int pwmPin, int dirPin) {
  if (!fake::pins[3]) return 0;
  return (fake::pins[dirPin] ? 1 : -1) * fake::pwm[pwmPin];
}
static int rightWheel() { return wheel(5, 7); }
static int leftWheel() { return wheel(6, 8); }
static std::string wheels() { return std::to_string(leftWheel()) + "/" + std::to_string(rightWheel()); }

static void run(unsigned long ms) {
  for (unsigned long i = 0; i < ms; i++) {
    fake::now_us += 1000;
    loop();
  }
}
static void send(const char *msg) {
  fake::serialIn += msg;
  run(1);
}
static std::string replies() {
  std::string r = fake::serialOut;
  fake::serialOut.clear();
  return r;
}
static void reset() {
  send("{\"N\":100}");
  run(1000);
  replies();
}

static void setBattery(float volts) { fake::analog[A3] = (int)(volts / (0.0375 * 1.08) + 0.5); }

int main() {
  setBattery(8.0);
  fake::analog[A0] = fake::analog[A1] = fake::analog[A2] = 160;  // line sensor: light floor
  fake::pins[PIN_KEY] = HIGH;
  setup();
  run(10);
  check("start: {ready}, motors off", replies() == "{ready}" && leftWheel() == 0 && rightWheel() == 0);

  {  // soft start
    send("{\"N\":102,\"D1\":1,\"D2\":200}");
    int after100 = leftWheel();
    run(399);
    int after500 = leftWheel();
    run(600);
    check("soft start: 0 -> 200 at 1 step per 4 ms", after100 <= 1 && after500 >= 95 && after500 <= 105
          && leftWheel() == 200 && rightWheel() == 200, std::to_string(after500) + " " + wheels());
  }
  {  // slowing down is immediate
    send("{\"N\":102,\"D1\":1,\"D2\":80}");
    check("slowing down at once", leftWheel() == 80 && rightWheel() == 80, wheels());
  }
  {  // reversal: off, pause, ramp the other way
    send("{\"N\":102,\"D1\":2,\"D2\":120}");
    bool off = leftWheel() == 0 && rightWheel() == 0;
    run(140);
    bool stillOff = leftWheel() == 0;
    run(100);
    int started = leftWheel();
    run(1000);
    check("reversal: off, 150 ms pause, then soft start backwards", off && stillOff && started < 0 && started > -30
          && leftWheel() == -120 && rightWheel() == -120, wheels());
  }
  {  // spin: sides opposite
    reset();
    send("{\"N\":102,\"D1\":3,\"D2\":100}");
    run(1000);
    check("left spin: left back, right forward", leftWheel() == -100 && rightWheel() == 100, wheels());
    send("{\"N\":102,\"D1\":7,\"D2\":100}");
    run(1000);
    check("forward-right curve: right side half", leftWheel() == 100 && rightWheel() == 50, wheels());
  }
  {  // stop
    send("{\"N\":102,\"D1\":9,\"D2\":0}");
    check("rocker stop: off at once", leftWheel() == 0 && rightWheel() == 0 && mode == STANDBY, wheels());
  }
  {  // N:100
    send("{\"N\":102,\"D1\":1,\"D2\":100}");
    run(500);
    send("{\"N\":100}");
    check("N:100 stops and answers {ok}", leftWheel() == 0 && replies() == "{ok}");
  }
  {  // heartbeat, battery, link watchdog
    reset();
    send("{Heartbeat}");
    std::string r = replies();
    check("heartbeat answered with battery voltage", r.rfind("{V_", 0) == 0 && fabs(atof(r.c_str() + 3) - 8.0) < 0.05, r);
    send("{\"N\":102,\"D1\":1,\"D2\":100}");
    for (int i = 0; i < 3; i++) {
      run(1000);
      send("{Heartbeat}");
    }
    check("driving goes on while heartbeats come", leftWheel() == 100, wheels());
    run(1900);
    bool still = leftWheel() == 100;
    run(200);
    check("link watchdog: stops 2 s after the last message", still && leftWheel() == 0 && mode == STANDBY, wheels());
  }
  {  // without heartbeats (IR-less, ELEGOO app style): no watchdog
    reset();
    send("{\"N\":102,\"D1\":1,\"D2\":100}");
    run(5000);
    check("without heartbeats the watchdog stays off", leftWheel() == 100, wheels());
    reset();
  }
  {  // N:100 disarms the watchdog
    send("{Heartbeat}");
    send("{\"N\":100}");
    check("N:100 disarms the link watchdog", !linked);
    replies();
  }
  {  // sensor queries do not interrupt driving (the ELEGOO firmware left joystick mode on N:22)
    send("{\"N\":102,\"D1\":1,\"D2\":100}");
    run(1000);
    replies();
    fake::analog[A2] = 321;
    send("{\"N\":22,\"D1\":0,\"H\":\"L\"}");
    send("{\"N\":23,\"H\":\"g\"}");
    std::string r = replies();
    run(100);
    check("N:22 / N:23 answer and driving goes on", r == "{L_321}{g_false}" && leftWheel() == 100, r + " " + wheels());
    fake::analog[A2] = 160;
    reset();
  }
  {  // lifted
    fake::analog[A0] = fake::analog[A1] = fake::analog[A2] = 1000;
    send("{\"N\":23,\"H\":\"g\"}");
    check("N:23 lifted -> {g_true}", replies() == "{g_true}");
    fake::analog[A0] = fake::analog[A1] = fake::analog[A2] = 160;
  }
  {  // garbage
    std::string junk(200, 'x');
    fake::serialIn += "{" + junk;
    run(5);
    send("{\"N\":102,\"D1\":1,\"D2\":60}");
    run(500);
    check("a frame that is too long is dropped, the next one works", leftWheel() == 60, wheels());
    send("noise}{\"N\":100,\"H\":\"x\"}");
    check("garbage before a frame is skipped", replies() == "{ok}" && leftWheel() == 0);
  }
  {  // H echo and spaces
    send("{ \"H\" : \"abc\", \"N\" : 3, \"D1\" : 3, \"D2\" : 90 }");
    std::string r = replies();
    run(1000);
    check("N:3 with spaces: forward, {abc_ok}", r == "{abc_ok}" && leftWheel() == 90, r + " " + wheels());
    reset();
  }
  {  // N:2 time limit
    send("{\"N\":2,\"D1\":4,\"D2\":100,\"T\":700,\"H\":\"t\"}");
    run(500);
    bool driving = leftWheel() < 0;
    run(250);
    std::string r = replies();
    check("N:2: backward for T ms, then stop and {t_ok}", driving && leftWheel() == 0 && r == "{t_ok}", r + " " + wheels());
  }
  {  // N:1 and N:4: per side
    send("{\"N\":1,\"D1\":1,\"D2\":120,\"D3\":1}");
    run(1000);
    bool rightOnly = rightWheel() == 120 && leftWheel() == 0;
    send("{\"N\":1,\"D1\":2,\"D2\":80,\"D3\":2}");
    run(1000);
    check("N:1: one side at a time, the other keeps going", rightOnly && rightWheel() == 120 && leftWheel() == -80, wheels());
    send("{\"N\":4,\"D1\":70,\"D2\":90}");
    run(1000);
    check("N:4: D1 right, D2 left", rightWheel() == 70 && leftWheel() == 90, wheels());
    reset();
  }
  {  // servo does not block
    unsigned long t0 = millis();
    send("{\"N\":5,\"D1\":1,\"D2\":45,\"H\":\"s\"}");
    bool quick = millis() - t0 <= 1;
    check("N:5: servo moves without blocking, {s_ok}", quick && fake::servoAngle[PIN_SERVO_PAN] == 40
          && fake::servoAttached[PIN_SERVO_PAN] && replies() == "{s_ok}");
    run(600);
    check("servo released after 0.5 s", !fake::servoAttached[PIN_SERVO_PAN]);
    send("{\"N\":106,\"D1\":3}");
    check("N:106 pan step +10 degrees", fake::servoAngle[PIN_SERVO_PAN] == 50 && replies() == "{ok}");
    send("{\"N\":5,\"D1\":2,\"D2\":180}");
    check("tilt limited to 110 degrees", fake::servoAngle[PIN_SERVO_TILT] == 110);
    replies();
  }
  {  // straight driving with the gyro: the car turns -> the correction slows the side it turns towards
    reset();
    send("{\"N\":102,\"D1\":1,\"D2\":150}");
    run(1000);
    fake::gyroZ = 1310;  // 10 deg/s in the gyro's positive direction
    run(500);            // ~5 degrees off course
    int l = leftWheel(), r = rightWheel();
    fake::gyroZ = 0;
    // the ELEGOO firmware: right = speed + Kp * (yaw - course), yaw = integral of -z / 131
    check("straight hold: correction with ELEGOO's sign, about 2 per degree", r < l && l - r >= 14 && l - r <= 26,
          std::to_string(l) + "/" + std::to_string(r));
    send("{\"N\":102,\"D1\":3,\"D2\":100}");
    run(1000);
    send("{\"N\":102,\"D1\":1,\"D2\":150}");
    run(1000);
    check("new straight move: course taken afresh", leftWheel() == 150 && rightWheel() == 150, wheels());
    reset();
  }
  {  // gyro auto zero: an offset that appears while standing still is learned
    fake::gyroZ = 50;  // drift: 0.4 deg/s
    run(3000);
    send("{\"N\":102,\"D1\":1,\"D2\":150}");
    run(3000);
    check("gyro offset learned while standing: no steering from drift", leftWheel() == rightWheel(), wheels());
    fake::gyroZ = 0;
    reset();
  }
  {  // low battery
    setBattery(6.8);
    run(3000);
    bool notYet = !lowBattery;
    run(3000);
    send("{Heartbeat}");
    std::string r = replies();
    check("low battery after 5 s below 7.0 V, reported", notYet && lowBattery && fabs(atof(r.c_str() + 3) - 6.8) < 0.05, r);
    setBattery(7.1);
    run(2000);
    bool keeps = lowBattery;
    setBattery(7.4);
    run(2000);
    check("low battery clears only above 7.2 V", keeps && !lowBattery);
    setBattery(8.0);
    run(1000);
    linked = false;
  }
  {  // short voltage dips while driving do not count
    for (int i = 0; i < 20; i++) {
      setBattery(6.0);
      run(100);
      setBattery(8.0);
      run(400);
    }
    check("short voltage dips do not raise the low battery warning", !lowBattery, std::to_string(battery));
  }
  {  // mode button: stop
    send("{\"N\":102,\"D1\":1,\"D2\":100}");
    run(500);
    fake::pins[PIN_KEY] = LOW;
    run(100);
    bool stopped = leftWheel() == 0 && mode == STANDBY;
    fake::pins[PIN_KEY] = HIGH;
    run(100);
    check("mode button stops the car", stopped);
  }
  {  // line tracking is gone
    send("{\"N\":101,\"D1\":1}");
    run(1000);
    check("N:101 (line tracking) is ignored", mode == STANDBY && leftWheel() == 0 && replies() == "");
  }
  {  // without a gyro the car still drives
    fake::gyroPresent = false;
    check("no gyro found -> init() false", !gyro::init());
    send("{\"N\":102,\"D1\":1,\"D2\":100}");
    run(1000);
    check("drives straight without correction when there is no gyro", leftWheel() == 100 && rightWheel() == 100, wheels());
    fake::gyroPresent = true;
  }

  printf(failures ? "\nFAILED: %d\n" : "\nALL PASSED\n", failures);
  return failures ? 1 : 0;
}
