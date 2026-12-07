// Tests of the UNO firmware on the PC: the sketch runs against fake hardware (stubs/) with a
// fake clock. usage: main/test/run.sh
#include "Arduino.h"
#include "FastLED.h"
#include "Servo.h"
#include "Wire.h"
#include "EEPROM.h"

namespace fake {
unsigned long now_us = 1000000;
int pins[32], pwm[32], analog[32];
std::string serialIn, serialOut;
int servoAngle[32];
bool servoAttached[32];
uint32_t ledColour;
uint8_t ledLevel;
int gyroZ = 0, accelX = 0, accelY = 0;
bool gyroPresent = true, clipAtZero = false;
int gyroBias = 0, zTrim = 0;
float gyroSensitivity = 1;
uint8_t eeprom[1024];
bool triggered = false;
int sonarCm = 0;           // fake distance sensor: what is ahead (0: nothing within range, -1: no sensor)
}  // namespace fake
uint8_t PCMSK0, PCICR;
namespace sonar { void isr_PCINT0_vect(); }
FakeSerial Serial;
FakeFastLED FastLED;
FakeWire Wire;
FakeEEPROM EEPROM;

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

// simple turning physics for the fake gyro: the rotation rate follows the wheel speed difference
// with some inertia (also after a brake)
static bool physics = false;
static float physicalRate = 0;  // deg/s, clockwise
static float mounting = 1;      // -1: gyro mounted the other way round
static float drift = 0;         // deg/s clockwise while driving forward (the car veers right)
const float DPS_PER_PWM = 1.2;  // spin at 90 per side: (90 - -90) * 1.2 = 216 deg/s
const float INERTIA_MS = 40;

// fake distance sensor: after a trigger pulse on D13 the echo pin D12 goes high 0.4 ms later, for
// 58 us per cm (nothing within range: 38 ms, as the HC-SR04 does); edges at their exact time
static unsigned long echoRise = 0, echoFall = 0;
static void echoEdge(unsigned long at, int level) {
  unsigned long now = fake::now_us;
  fake::now_us = at;
  fake::pins[12] = level;
  sonar::isr_PCINT0_vect();
  fake::now_us = now;
}
static void sonarStep() {
  if (fake::triggered && fake::sonarCm >= 0) {  // trigger pulse ended
    echoRise = fake::now_us + 400;
    echoFall = echoRise + (fake::sonarCm > 0 ? (unsigned long)(fake::sonarCm * 58) : 38000);
  }
  fake::triggered = false;
  if (echoRise && fake::now_us >= echoRise) {
    echoEdge(echoRise, 1);
    echoRise = 0;
  }
  if (!echoRise && echoFall && fake::now_us >= echoFall) {
    echoEdge(echoFall, 0);
    echoFall = 0;
  }
}

static void run(unsigned long ms) {
  for (unsigned long i = 0; i < ms; i++) {
    fake::now_us += 1000;
    if (physics) {
      float target = (leftWheel() - rightWheel()) * DPS_PER_PWM;  // right spin = clockwise
      if (leftWheel() > 0 && rightWheel() > 0) {
        target += drift;
      }
      physicalRate += (target - physicalRate) / INERTIA_MS;
      fake::gyroZ = (int)(-mounting * physicalRate * 65.5);
    }
    sonarStep();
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
    fake::gyroZ = 655;   // 10 deg/s in the gyro's positive direction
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
    fake::gyroZ = 100;  // drift: 1.5 deg/s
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
  {  // turning by an angle
    reset();
    physics = true;
    send("{\"N\":120,\"D1\":4,\"D2\":90,\"D3\":90,\"H\":\"t\"}");
    run(200);
    bool spinningRight = leftWheel() > 0 && rightWheel() < 0;
    std::string r;
    unsigned long t0 = millis();
    while (r.empty() && millis() - t0 < 8000) {
      run(10);
      r = replies();
    }
    int turned = atoi(r.c_str() + 3);
    check("N:120: right turn by 90 degrees, answer with the measured angle", spinningRight && r.rfind("{t_", 0) == 0
          && turned >= 82 && turned <= 98 && leftWheel() == 0 && mode == STANDBY, r);
    std::string all = r;
    for (int i = 0; i < 3; i++) {  // the coasting after the brake is learned
      send("{\"N\":120,\"D1\":4,\"D2\":90,\"D3\":90,\"H\":\"t\"}");
      r.clear();
      t0 = millis();
      while (r.empty() && millis() - t0 < 8000) {
        run(10);
        r = replies();
      }
      all += r;
      run(1500);
    }
    turned = atoi(r.c_str() + 3);
    check("N:120: later turns are more precise (coasting learned)", turned >= 88 && turned <= 92, all);
    send("{\"N\":120,\"D1\":3,\"D2\":30,\"D3\":150,\"H\":\"u\"}");
    run(100);
    bool spinningLeft = leftWheel() < 0 && rightWheel() > 0;
    r.clear();
    t0 = millis();
    while (r.empty() && millis() - t0 < 8000) {
      run(10);
      r = replies();
    }
    turned = atoi(r.c_str() + 3);
    check("N:120: short fast left turn stops close to the angle", spinningLeft && turned >= 25 && turned <= 35, r);
    physics = false;
    physicalRate = 0;
    fake::gyroZ = 0;
    send("{\"N\":120,\"D1\":4,\"D2\":90,\"D3\":90,\"H\":\"s\"}");
    run(1000);
    bool driving = rightWheel() < 0;
    run(1500);
    r = replies();
    check("N:120: a stuck car (no rotation) stops and answers how far it got", driving && r == "{s_0}"
          && leftWheel() == 0 && mode == STANDBY, r);
    send("{\"N\":120,\"D1\":1,\"D2\":90}");
    send("{\"N\":120,\"D1\":4,\"D2\":0}");
    run(100);
    check("N:120 with a bad direction or angle is ignored", mode == STANDBY && leftWheel() == 0 && replies() == "");
    send("{Heartbeat}");
    replies();
    send("{\"N\":120,\"D1\":4,\"D2\":360,\"D3\":90,\"H\":\"w\"}");
    run(2100);
    check("link watchdog stops a turn too", mode == STANDBY && leftWheel() == 0);
    replies();
    reset();
  }
  {  // heading: reported with each heartbeat, clockwise degrees 0..359
    reset();
    physics = true;
    auto headingNow = []() {
      send("{Heartbeat}");
      std::string r = replies();
      size_t at = r.find("{Y_");
      return at == std::string::npos ? -1 : atoi(r.c_str() + at + 3);
    };
    int h0 = headingNow();
    send("{\"N\":120,\"D1\":4,\"D2\":90,\"D3\":90,\"H\":\"t\"}");
    run(3000);
    int h1 = headingNow();
    send("{\"N\":120,\"D1\":3,\"D2\":180,\"D3\":90,\"H\":\"t\"}");
    run(4000);
    int h2 = headingNow();
    check("heading: +90 after a right turn, -90 (= 270 more) after 180 left", h0 >= 0 && abs((h1 - h0 + 360) % 360 - 90) <= 4
          && abs((h2 - h0 + 360) % 360 - 270) <= 6, std::to_string(h0) + " " + std::to_string(h1) + " " + std::to_string(h2));
    linked = false;

    // straight hold against a car that veers right by itself
    auto straightRun = []() {
      send("{\"N\":100}");
      run(1500);
      float start = physicalRate;
      (void)start;
      float before = heading() * clockwise;  // raw yaw
      send("{\"N\":102,\"D1\":1,\"D2\":150}");
      float worst = 0;
      float realStart = 0, real = 0;
      // integrate the true rotation to see where the car really goes
      for (int i = 0; i < 3000; i++) {
        run(1);
        real += physicalRate / 1000;
        worst = std::max(worst, fabsf(real - realStart));
      }
      send("{\"N\":102,\"D1\":9,\"D2\":0}");
      (void)before;
      return worst;
    };
    drift = 15;
    float held = straightRun();
    check("straight hold: a car veering right by 15 deg/s stays within 10 degrees over 3 s", held < 10,
          std::to_string(held));

    // gyro mounted the other way round: the hold would steer the wrong way until a spin shows it
    mounting = -1;
    fake::eeprom[0] = 0;
    send("{\"N\":128,\"D1\":0}");  // the push check would stop it (it is far off course)
    float wrong = straightRun();
    send("{\"N\":128,\"D1\":10}");
    send("{\"N\":102,\"D1\":4,\"D2\":120}");  // a spin on the spot
    run(1500);
    send("{\"N\":102,\"D1\":9,\"D2\":0}");
    float fixed = straightRun();
    check("gyro the other way round: learned from a spin, stored in EEPROM, then holds course",
          wrong > 20 && clockwise == -1 && fake::eeprom[0] == 0xA5 && fake::eeprom[1] == 0xFF && fixed < 10,
          std::to_string(wrong) + " -> " + std::to_string(fixed));
    send("{\"N\":120,\"D1\":4,\"D2\":90,\"D3\":90,\"H\":\"t\"}");
    run(3000);
    replies();
    mounting = 1;
    send("{\"N\":102,\"D1\":4,\"D2\":120}");
    run(1500);
    send("{\"N\":102,\"D1\":9,\"D2\":0}");
    check("... and learns it back", clockwise == 1 && fake::eeprom[1] == 1);
    drift = 0;
    physics = false;
    physicalRate = 0;
    fake::gyroZ = 0;
    reset();
  }
  {  // bumping into something
    send("{\"N\":102,\"D1\":1,\"D2\":150}");
    run(1000);
    fake::accelX = -12288;
    run(30);
    fake::accelX = 0;
    check("bump stop off by default", leftWheel() == 150, wheels());
    reset();
    send("{\"N\":121,\"D1\":10}");
    send("{\"N\":122,\"H\":\"j\"}");
    replies();
    send("{\"N\":102,\"D1\":1,\"D2\":150}");
    for (int i = 0; i < 1000; i++) {  // driving: vibration up to 0.3 g
      fake::accelX = (i % 20 < 10 ? 1 : -1) * 2457;
      run(1);
    }
    bool stillDriving = leftWheel() == 150 && replies().empty();
    fake::accelX = -12288;  // 1.5 g: hit something
    run(30);
    std::string r = replies();
    check("jolt of 1.5 g while driving: stop, {blocked}{B_impact}; vibration of 0.3 g does not", stillDriving && r == "{blocked}{B_impact}"
          && leftWheel() == 0 && mode == STANDBY, r);
    fake::accelX = 0;
    send("{\"N\":102,\"D1\":1,\"D2\":150}");  // already on its way when the car stopped
    run(300);
    bool held = leftWheel() == 0;
    run(300);
    send("{\"N\":102,\"D1\":1,\"D2\":150}");
    run(100);
    check("after {blocked}: drive commands ignored for 0.5 s, then accepted again", held && leftWheel() > 0, wheels());
    send("{\"N\":102,\"D1\":9,\"D2\":0}");
    run(500);
    send("{\"N\":122,\"H\":\"j\"}");
    r = replies();
    int maxJolt = atoi(r.c_str() + 3);
    check("N:122 reports the largest jolt while driving (0.01 g)", maxJolt >= 120 && maxJolt <= 200, r);
    send("{\"N\":121,\"D1\":0,\"H\":\"b\"}");
    send("{\"N\":102,\"D1\":1,\"D2\":150}");
    run(500);
    fake::accelX = -12288;
    run(30);
    fake::accelX = 0;
    check("N:121 D1 0 switches the bump stop off", leftWheel() > 0 && replies() == "{b_ok}");
    send("{\"N\":121,\"D1\":10,\"H\":\"b\"}");
    reset();
    physics = true;
    send("{\"N\":120,\"D1\":4,\"D2\":180,\"D3\":90,\"H\":\"t\"}");
    run(500);
    fake::accelY = 12288;
    run(30);
    fake::accelY = 0;
    run(1000);
    r = replies();
    check("jolt during a turn: {blocked}, then the turn answers with its angle so far", r.rfind("{blocked}{B_impact}{t_", 0) == 0
          && leftWheel() == 0 && mode == STANDBY, r);
    physics = false;
    physicalRate = 0;
    fake::gyroZ = 0;
    reset();
  }
  {  // recording for tuning (N:127)
    send("{\"N\":127,\"D1\":1,\"H\":\"r\"}");
    std::string ok = replies();
    run(500);
    bool quietStanding = replies().empty();
    send("{\"N\":102,\"D1\":1,\"D2\":150}");
    run(1000);
    replies();
    for (int i = 0; i < 100; i++) {  // vibration of 0.3 g on x
      fake::accelX = (i % 20 < 10 ? 1 : -1) * 2457;
      run(1);
    }
    fake::accelX = 0;
    std::string r = replies();
    int lines = 0;
    for (size_t at = r.find("{J_"); at != std::string::npos; at = r.find("{J_", at + 1)) lines++;
    int l = 0, rr = 0, vib = 0, peak = 0, x = 0, y = 0, turn = 0, bat = 0;
    sscanf(r.c_str(), "{J_%d,%d,%d,%d,%d,%d,%d,%d}", &l, &rr, &vib, &peak, &x, &y, &turn, &bat);
    check("N:127: {r_ok}, nothing while standing, a line per 100 ms while driving", ok == "{r_ok}" && quietStanding
          && lines == 1 && l == 150 && rr == 150 && vib >= 15 && vib <= 45 && peak >= 25 && peak <= 60 && abs(bat - 800) <= 5,
          r);
    send("{\"N\":127,\"D1\":0}");
    run(300);
    replies();
    run(300);
    check("N:127 D1 0: recording off", replies().empty());
    reset();
  }
  {  // the car's own jerks are no bumps; a hit is a single sharp reading
    send("{\"N\":121,\"D1\":10}");
    send("{\"N\":102,\"D1\":1,\"D2\":150}");
    run(1000);
    replies();
    fake::accelX = -12288;  // one reading of 1.5 g (a spike, as wall hits look)
    run(10);
    fake::accelX = 0;
    std::string spike = replies();
    check("a single reading over the limit stops the car", spike == "{blocked}{B_impact}" && leftWheel() == 0, spike);
    run(1000);
    send("{\"N\":102,\"D1\":1,\"D2\":150}");
    run(1000);
    send("{\"N\":102,\"D1\":7,\"D2\":150}");  // steering: the right side drops to half at once
    fake::accelY = 12288;                    // the car's own jerk, 1.5 g for 100 ms
    run(100);
    fake::accelY = 0;
    run(150);
    bool kept = leftWheel() == 150 && rightWheel() == 75 && replies().empty();
    send("{\"N\":102,\"D1\":1,\"D2\":150}");  // back to straight: the right side ramps up, no sudden change
    run(400);
    fake::accelX = -12288;
    run(30);
    fake::accelX = 0;
    std::string r = replies();
    check("jolt within 300 ms of steering is ignored, a hit after that stops", kept && r == "{blocked}{B_impact}"
          && leftWheel() == 0, r + " " + wheels());
    run(1000);
    reset();
  }
  {  // pushing against something: driving straight, the car is twisted off course and stays there
    send("{\"N\":121,\"D1\":0}");
    reset();
    physics = true;
    send("{\"N\":102,\"D1\":7,\"D2\":150}");  // a curve, then straight: the course is taken while still turning
    run(1000);
    send("{\"N\":102,\"D1\":1,\"D2\":150}");
    run(2000);
    bool free = leftWheel() > 0 && replies().empty();
    send("{\"N\":122,\"H\":\"j\"}");
    std::string stats = replies();
    int offMax = atoi(stats.c_str() + stats.find(',') + 1);
    drift = 150;  // an obstacle turns the car faster than the straight hold can turn it back
    unsigned long t0 = millis();
    std::string r;
    while (r.empty() && millis() - t0 < 3000) {
      run(10);
      r = replies();
    }
    unsigned long took = millis() - t0;
    // the simulated car overshoots more than the real one (12 against 6.5 degrees): past the limit, but on its way back
    check("curve then straight: overshoot past 10 degrees, turning back -> no push stop (N:122 reports it)",
          free && offMax >= 10 && offMax <= 16, stats);
    check("pushing: twisted more than 10 degrees off course for 0.4 s -> {blocked}{B_push}", r == "{blocked}{B_push}"
          && took >= 400 && took <= 700 && leftWheel() == 0 && mode == STANDBY, r + " after " + std::to_string(took) + " ms");
    send("{\"N\":128,\"D1\":0,\"H\":\"p\"}");
    std::string off = replies();
    run(1000);
    send("{\"N\":102,\"D1\":1,\"D2\":150}");
    run(2000);
    check("N:128 D1 0 switches the push check off", off == "{p_ok}" && leftWheel() > 0 && replies().empty(), wheels());
    send("{\"N\":128,\"D1\":10,\"D2\":400}");
    drift = 0;
    physics = false;
    physicalRate = 0;
    fake::gyroZ = 0;
    reset();
  }
  {  // car 2's chip: +735 at rest, clips at 0 when turning clockwise -> trimmed on the chip at start
    fake::gyroBias = 735;
    fake::clipAtZero = true;
    fake::zTrim = 0;
    gyro::init();
    int trim = fake::zTrim;
    reset();
    physics = true;
    auto realTurn = []() {
      float real = 0;
      send("{\"N\":120,\"D1\":4,\"D2\":90,\"D3\":90,\"H\":\"t\"}");
      for (int i = 0; i < 4000; i++) {
        run(1);
        real += physicalRate / 1000;
      }
      replies();
      return real;
    };
    float zeroed = realTurn();
    send("{\"N\":125,\"D1\":160,\"H\":\"z\"}");  // reading 16000 at rest: room both ways
    std::string r = replies();
    int midTrim = fake::zTrim;
    realTurn();  // the first good turn learns the coasting
    float mid = realTurn();
    check("biased chip clipping at 0: trimmed to 0 at start, but right turns still go far too far",
          abs(trim + 367) <= 3 && zeroed > 250, "trim " + std::to_string(trim) + ", real " + std::to_string(zeroed));
    check("N:125 D1 160: trimmed to read 16000 at rest, kept in EEPROM, right turns then correct",
          r == "{z_ok}" && abs(midTrim - 7632) <= 70 && fake::eeprom[2] == 0xA6 && fake::eeprom[3] == (16000 >> 8)
          && fake::eeprom[4] == (16000 & 0xFF) && fabs(mid - 90) < 6,
          r + " trim " + std::to_string(midTrim) + ", real " + std::to_string(mid));
    fake::eeprom[2] = 0;

    // car 2's chip as it really is: 5.8 x too little, both ways
    fake::clipAtZero = false;
    fake::gyroSensitivity = 1 / 5.8;
    gyro::retrim(0);
    float weak = realTurn();
    send("{\"N\":126,\"D1\":580,\"H\":\"k\"}");
    r = replies();
    realTurn();
    float fixed = realTurn();
    check("weak chip: right turns far too far; N:126 D1 580 (gain 5.8, kept in EEPROM) fixes it",
          weak > 250 && r == "{k_ok}" && fake::eeprom[5] == 0xA7 && fake::eeprom[6] == (580 >> 8)
          && fake::eeprom[7] == (580 & 0xFF) && fabs(fixed - 90) < 6,
          "real " + std::to_string(weak) + " -> " + std::to_string(fixed));
    gyro::setGain(1);
    fake::gyroSensitivity = 1;
    fake::eeprom[5] = 0;
    physics = false;
    physicalRate = 0;
    fake::gyroZ = fake::gyroBias = fake::zTrim = 0;
    fake::clipAtZero = false;
    gyro::init();
    reset();
  }
  {  // turns always answer, also when something else ends them
    reset();
    physics = true;
    send("{\"N\":120,\"D1\":4,\"D2\":180,\"D3\":90,\"H\":\"t\"}");
    run(800);
    send("{\"N\":100}");
    std::string r = replies();
    int sofar = atoi(r.c_str() + 3);
    check("N:120 ended by N:100: {t_<angle so far>} then {ok}", r.rfind("{t_", 0) == 0 && r.find("}{ok}") != std::string::npos
          && sofar > 10 && sofar < 170 && mode == STANDBY, r);
    run(1000);
    send("{\"N\":120,\"D1\":3,\"D2\":180,\"D3\":90,\"H\":\"u\"}");
    run(800);
    send("{\"N\":102,\"D1\":1,\"D2\":100}");
    r = replies();
    check("N:120 ended by a drive command: answers, then drives", r.rfind("{u_", 0) == 0 && mode == DRIVE, r);
    send("{\"N\":120,\"D1\":3,\"D2\":90,\"D3\":90,\"H\":\"v\"}");
    run(500);
    send("{\"N\":120,\"D1\":4,\"D2\":90,\"D3\":90,\"H\":\"w\"}");
    r = replies();
    check("N:120 during a turn: the old turn answers first", r.rfind("{v_", 0) == 0 && mode == TURN, r);
    run(500);
    fake::pins[PIN_KEY] = LOW;
    run(100);
    fake::pins[PIN_KEY] = HIGH;
    run(100);
    r = replies();
    check("N:120 ended by the mode button: answers", r.rfind("{w_", 0) == 0 && mode == STANDBY, r);
    check("learned turn coasting time kept in EEPROM", fake::eeprom[8] == 0xA8
          && abs(fake::eeprom[9] - (int)lround(turnLead * 500)) < 3,
          std::to_string(fake::eeprom[9]) + " / " + std::to_string(turnLead));
    physics = false;
    physicalRate = 0;
    fake::gyroZ = 0;
    reset();
  }
  {  // N:2 / N:3 / N:102 edge cases
    send("{\"N\":2,\"D1\":9,\"D2\":100,\"T\":500,\"H\":\"x\"}");
    check("N:2 with a bad direction: {x_bad}", replies() == "{x_bad}" && mode == STANDBY);
    send("{\"N\":2,\"D1\":3,\"D2\":100,\"T\":0,\"H\":\"y\"}");
    std::string r = replies();
    run(3000);
    check("N:2 with T 0: no limit, {y_ok} at once", r == "{y_ok}" && leftWheel() == 100 && replies().empty(), r);
    send("{\"N\":102,\"D1\":1,\"D2\":0}");
    check("N:102 with speed 0 stops (standby)", mode == STANDBY && leftWheel() == 0);
    reset();
  }
  {  // gyro direction set with N:129
    fake::eeprom[0] = 0;
    send("{\"N\":129,\"D1\":-1,\"H\":\"g\"}");
    std::string r = replies();
    physics = true;
    send("{\"N\":102,\"D1\":4,\"D2\":120}");  // a spin that shows the gyro counts the "other" way
    run(1500);
    send("{\"N\":102,\"D1\":9,\"D2\":0}");
    run(500);
    check("N:129 D1 -1: direction set and kept in EEPROM, spins do not change it", r == "{g_ok}" && clockwise == -1
          && !learnSign && fake::eeprom[0] == 0xA4 && fake::eeprom[1] == 0xFF, r);
    send("{\"N\":129,\"D1\":0,\"H\":\"g\"}");
    r = replies();
    send("{\"N\":102,\"D1\":4,\"D2\":120}");
    run(1500);
    send("{\"N\":102,\"D1\":9,\"D2\":0}");
    run(500);
    send("{\"N\":129,\"D1\":5,\"H\":\"g\"}");
    check("N:129 D1 0: learning again (a spin sets it back to +1); D1 5: {g_bad}", r == "{g_ok}" && learnSign
          && clockwise == 1 && fake::eeprom[0] == 0xA5 && replies() == "{g_bad}");
    physics = false;
    physicalRate = 0;
    fake::gyroZ = 0;
    reset();
  }
  {  // straight hold PI (N:130): a steady pull to one side
    physics = true;
    drift = 15;
    auto offsetAfter = [](unsigned long ms) {
      send("{\"N\":100}");
      run(1500);
      replies();
      send("{\"N\":102,\"D1\":1,\"D2\":150}");
      float real = 0;
      for (unsigned long i = 0; i < ms; i++) {
        run(1);
        real += physicalRate / 1000;
      }
      send("{\"N\":102,\"D1\":9,\"D2\":0}");
      return real;
    };
    float p = offsetAfter(4000);
    send("{\"N\":130,\"D1\":20,\"D2\":20,\"H\":\"k\"}");
    std::string r = replies();
    float pi = offsetAfter(4000);
    check("N:130 Ki: a car pulling right ends up on course (P alone stays a few degrees off)",
          r == "{k_ok}" && p > 2 && fabs(pi) < 1, std::to_string(p) + " -> " + std::to_string(pi));
    send("{\"N\":130,\"D1\":300,\"D2\":0,\"H\":\"k\"}");
    check("N:130 out of range: {k_bad}", replies() == "{k_bad}");
    send("{\"N\":131,\"H\":\"s\"}");
    r = replies();
    int v[14] = {0};
    int got = sscanf(r.c_str(), "{s_%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d}", &v[0], &v[1], &v[2], &v[3], &v[4], &v[5],
                     &v[6], &v[7], &v[8], &v[9], &v[10], &v[11], &v[12], &v[13]);
    check("N:131: settings readout", got == 14 && v[13] == 0 && v[11] == 0 && v[12] == 10 && v[0] == 100 && v[1] == 1 && v[2] == 1 && v[3] == 20 && v[4] == 20
          && v[5] == 10 && v[6] == 400 && v[9] == 1 && v[10] == (int)lround(turnLead * 1000), r);
    send("{\"N\":130,\"D1\":20,\"D2\":0}");
    drift = 0;
    physics = false;
    physicalRate = 0;
    fake::gyroZ = 0;
    reset();
  }
  {  // LED: off by default, status colours or a fixed colour on request; a low battery always flashes red
    run(100);
    bool offAtStart = fake::ledLevel == 0 || fake::ledColour == 0;
    send("{\"N\":132,\"D1\":1,\"H\":\"l\"}");
    run(1500);
    std::string r = replies();
    bool status = fake::ledLevel > 0 && fake::ledLevel <= 10
                  && (fake::ledColour == CRGB::Blue || fake::ledColour == CRGB::Violet);
    send("{\"N\":132,\"D1\":2,\"D2\":16744448,\"H\":\"l\"}");  // 0xFF8000
    run(100);
    r += replies();
    bool colour = fake::ledColour == 0xFF8000 && fake::ledLevel == 10;
    send("{\"N\":133,\"D1\":40,\"H\":\"l\"}");
    run(100);
    r += replies();
    bool brighter = fake::ledLevel == 40;
    send("{\"N\":133,\"D1\":0,\"H\":\"l\"}");
    r += replies();
    send("{\"N\":133,\"D1\":10}");
    run(100);
    replies();
    send("{\"N\":132,\"D1\":3,\"H\":\"l\"}");
    r += replies();
    send("{\"N\":132,\"D1\":0,\"H\":\"l\"}");
    run(100);
    r += replies();
    bool off = fake::ledLevel == 0 || fake::ledColour == 0;
    setBattery(6.5);
    bool flashed = false;
    for (int i = 0; i < 9000 && !flashed; i += 20) {
      run(20);
      flashed = fake::ledColour == CRGB::Red && fake::ledLevel == 10;
    }
    setBattery(8.0);
    run(6000);
    check("N:132/133 LED: off at start, status dim, colour 0xFF8000 at brightness 10, N:133 40 brighter, 0 bad, "
          "D1 3 bad, off again; low battery flashes red (dim) when off",
          offAtStart && status && colour && brighter && off && flashed && r == "{l_ok}{l_ok}{l_ok}{l_bad}{l_bad}{l_ok}",
          r);
    replies();
  }
  {  // dead band: only standing still, on the chip's reading
    run(2000);
    send("{\"N\":102,\"D1\":1,\"D2\":150}");
    run(1000);
    fake::gyroZ = -33;  // 0.5 deg/s clockwise: a slow veer
    run(4000);
    int l = leftWheel(), r = rightWheel();
    fake::gyroZ = 0;
    check("driving: a slow veer under 1 deg/s is seen and corrected", r - l >= 4, std::to_string(l) + "/" + std::to_string(r));
    reset();
    gyro::setGain(5.8);
    run(2000);
    float before = gyro::yaw();
    fake::gyroZ = -33;  // chip noise of 0.5 deg/s, x 5.8 = 2.9 deg/s after the gain
    run(800);
    float after = gyro::yaw();
    fake::gyroZ = 0;
    check("standing still: noise under 1 deg/s on the chip is ignored, also with gain 5.8", fabs(after - before) < 0.1,
          std::to_string(after - before));
    gyro::setGain(1);
    run(2000);
    reset();
  }
  {  // without a gyro the car still drives
    fake::gyroPresent = false;
    check("no gyro found -> init() false", !gyro::init());
    send("{\"N\":102,\"D1\":1,\"D2\":100}");
    run(1000);
    check("drives straight without correction when there is no gyro", leftWheel() == 100 && rightWheel() == 100, wheels());
    reset();
    send("{\"N\":120,\"D1\":4,\"D2\":90,\"H\":\"g\"}");
    run(500);
    check("N:120 without a gyro: {g_nogyro}, no movement", replies() == "{g_nogyro}" && leftWheel() == 0);
    fake::gyroPresent = true;
  }

  {  // distance sensor: read all the time, reported with each heartbeat and on N:21
    reset();
    auto distance = []() {
      send("{Heartbeat}");
      std::string r = replies();
      size_t at = r.find("{D_");
      return at == std::string::npos ? -99 : atoi(r.c_str() + at + 3);
    };
    fake::sonarCm = -1;
    run(1000);
    int none = distance();
    fake::sonarCm = 0;
    run(300);
    int far = distance();
    fake::sonarCm = 37;
    run(300);
    int d = distance();
    send("{\"N\":21,\"H\":\"r\"}");
    std::string r = replies();
    check("distance: -1 without sensor, 0 when nothing is in range, cm otherwise; N:21",
          none == -1 && far == 0 && d == 37 && r == "{r_37}", std::to_string(none) + " " + std::to_string(far) + " " +
          std::to_string(d) + " " + r);

    fake::sonarCm = 150;
    send("{\"N\":102,\"D1\":1,\"D2\":100}");
    run(1000);
    fake::sonarCm = 25;
    run(500);
    check("range stop off by default: drives on", leftWheel() == 100 && replies().find("blocked") == std::string::npos);
    send("{\"N\":134,\"D1\":20,\"H\":\"c\"}");
    check("N:134 sets the stop distance", replies() == "{c_ok}");
    run(300);
    bool on = leftWheel() == 100;
    fake::sonarCm = 15;
    run(300);
    r = replies();
    check("range stop: forward, 2 readings closer than 20 cm -> {blocked}{B_range}", on && leftWheel() == 0
          && mode == STANDBY && r.find("{blocked}{B_range}") != std::string::npos, r + " " + wheels());
    run(600);
    send("{\"N\":102,\"D1\":2,\"D2\":100}");
    run(800);
    check("range stop: backing away is allowed", leftWheel() == -100, wheels());
    reset();
    send("{\"N\":102,\"D1\":3,\"D2\":100}");
    run(500);
    check("range stop: spinning on the spot is allowed", leftWheel() == -100 && rightWheel() == 100, wheels());
    reset();
    fake::sonarCm = 15;
    send("{\"N\":102,\"D1\":1,\"D2\":100}");
    run(300);
    check("range stop: starting forward with something close stops at once", leftWheel() == 0 && mode == STANDBY, wheels());
    fake::sonarCm = 60;
    run(600);
    send("{\"N\":1,\"D1\":0,\"D2\":80,\"D3\":1}");
    run(600);
    bool sides = leftWheel() == 80;
    fake::sonarCm = 10;
    run(300);
    check("range stop: both sides forward (N:1) stops too", sides && leftWheel() == 0, wheels());
    {  // a single stray reading does not stop the car
      fake::sonarCm = 100;
      reset();
      send("{\"N\":102,\"D1\":1,\"D2\":100}");
      run(500);
      fake::sonarCm = 5;
      run(61);  // one ping
      fake::sonarCm = 100;
      run(500);
      check("range stop: one stray reading is ignored", leftWheel() == 100, wheels());
    }
    send("{\"N\":134,\"D1\":300,\"H\":\"c\"}");
    check("N:134 out of range: {c_bad}", replies().find("{c_bad}") != std::string::npos);
    send("{\"N\":134,\"D1\":0}");
    fake::sonarCm = 0;
    reset();
  }

  printf(failures ? "\nFAILED: %d\n" : "\nALL PASSED\n", failures);
  return failures ? 1 : 0;
}
