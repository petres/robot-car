#include "gyro.h"

#include <Wire.h>

namespace gyro {

const uint8_t ADDRESS = 0x68;
const uint8_t REG_DLPF = 0x1A, REG_GYRO_CONFIG = 0x1B, REG_ACCEL_CONFIG = 0x1C, REG_ACCEL_X = 0x3B,
              REG_GYRO_Z = 0x47, REG_PWR_MGMT_1 = 0x6B, REG_WHO_AM_I = 0x75, REG_Z_TRIM = 0x17;
const float TRIM_LSB_PER_DPS = 32.8;  // the offset registers count in +-1000 deg/s units
const float LSB_PER_G = 8192.0;    // +-4 g range
const float JOLT_AVERAGE = 0.1;    // weight of a new reading in the average (10 ms readings)
static uint8_t range = 1;          // 0..3: +-250, 500, 1000, 2000 deg/s (spins at full speed exceed 250)
static float lsbPerDps = 65.5;
static float gain = 1.0;           // some chips are far less sensitive than specified (car 2: x 5.8)
const uint8_t PERIOD_MS = 10;
const float DEAD_BAND_DPS = 1.0;   // standing still: slower turning (before the gain) counts as noise
const uint8_t ZERO_SAMPLES = 100;  // 1 s of standing still ...
const int ZERO_SPREAD = 30;        // ... with readings this close together: new offset

static bool found = false;
static float offset = 0, heading = 0, lastRate = 0;
static float averageX = 0, averageY = 0, lastJolt = 0, joltDx = 0, joltDy = 0;
static uint16_t readingCount = 0;
static bool averaged = false;
static unsigned long lastRead = 0, lastMicros = 0;
static long zeroSum = 0;
static int zeroMin, zeroMax;
static uint8_t zeroCount = 0;

static bool writeRegister(uint8_t reg, uint8_t value) {
  Wire.beginTransmission(ADDRESS);
  Wire.write(reg);
  Wire.write(value);
  return Wire.endTransmission() == 0;
}

static bool readRegisters(uint8_t reg, uint8_t *buffer, uint8_t count) {
  Wire.beginTransmission(ADDRESS);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0 || Wire.requestFrom(ADDRESS, count) != count) {
    return false;
  }
  for (uint8_t i = 0; i < count; i++) {
    buffer[i] = Wire.read();
  }
  return true;
}

static int16_t word(const uint8_t *b) { return (int16_t)((b[0] << 8) | b[1]); }

static bool readZ(int *z) {
  uint8_t b[2];
  if (!readRegisters(REG_GYRO_Z, b, 2)) {
    return false;
  }
  *z = word(b);
  return true;
}

// accelerometer x, y and gyro z in one read (0x3B..0x48: accel xyz, temperature, gyro xyz)
static bool readAll(int *ax, int *ay, int *z) {
  uint8_t b[14];
  if (!readRegisters(REG_ACCEL_X, b, 14)) {
    return false;
  }
  *ax = word(b);
  *ay = word(b + 2);
  *z = word(b + 12);
  return true;
}

static float averageZ(uint8_t samples) {
  long sum = 0;
  uint8_t n = 0;
  int z;
  for (uint8_t i = 0; i < samples; i++) {
    if (readZ(&z)) {
      sum += z;
      n++;
    }
    delay(2);
  }
  return n ? (float)sum / n : 0;
}

static int restTarget = 0;

// Some chips read far off zero at rest (car 2: +11 deg/s) and clip at about 0 when turning against
// it, so fast clockwise turns are lost. The chip's own offset register moves the reading at rest to
// restTarget (0, or the middle of the range for such a chip); the software offset takes it off again.
static void trimZero() {
  uint8_t b[2];
  if (!readRegisters(REG_Z_TRIM, b, 2)) {
    return;
  }
  int trim = word(b);
  for (uint8_t i = 0; i < 4; i++) {
    float z = averageZ(40) - restTarget;
    if (fabs(z) < 2 * lsbPerDps) {  // within 2 deg/s: the rest is the software offset's job
      return;
    }
    trim = constrain(trim - (long)lround(z * TRIM_LSB_PER_DPS / lsbPerDps), -32768L, 32767L);
    if (!writeRegister(REG_Z_TRIM, (uint8_t)(trim >> 8)) || !writeRegister(REG_Z_TRIM + 1, (uint8_t)(trim & 0xFF))) {
      return;
    }
    delay(20);
  }
}

bool init() {
  Wire.begin();
  Wire.setClock(400000);
  Wire.setWireTimeout(3000, true);  // a stuck bus must not hang the car
  uint8_t id = 0;
  // clones answer with different ids (0x68, 0x70, 0x72, 0x98, ...): anything but no answer
  found = readRegisters(REG_WHO_AM_I, &id, 1) && id != 0x00 && id != 0xFF
          && writeRegister(REG_PWR_MGMT_1, 0x01)   // wake up, clock from the x gyro
          && writeRegister(REG_GYRO_CONFIG, range << 3)
          && writeRegister(REG_ACCEL_CONFIG, 0x08) // +-4 g
          && writeRegister(REG_DLPF, 0x03);        // 44 Hz low pass
  if (!found) {
    return false;
  }
  delay(50);
  trimZero();
  offset = averageZ(ZERO_SAMPLES);
  lastMicros = micros();
  return true;
}

void update(bool still) {
  if (!found || millis() - lastRead < PERIOD_MS) {
    return;
  }
  lastRead = millis();
  int ax, ay, z;
  if (!readAll(&ax, &ay, &z)) {
    return;
  }
  float x = ax / LSB_PER_G, y = ay / LSB_PER_G;
  if (!averaged) {
    averageX = x;
    averageY = y;
    averaged = true;
  }
  joltDx = x - averageX;
  joltDy = y - averageY;
  lastJolt = sqrt(joltDx * joltDx + joltDy * joltDy);
  readingCount++;
  averageX += (x - averageX) * JOLT_AVERAGE;
  averageY += (y - averageY) * JOLT_AVERAGE;
  unsigned long now = micros();
  float dt = (now - lastMicros) / 1e6;
  lastMicros = now;

  // the dead band only while standing still, and on the chip's own reading (before the gain, which
  // would blow the noise up past it): while driving it would hide a slow veer from the straight hold
  float chipRate = -(z - offset) / lsbPerDps;
  float rate = chipRate * gain;
  lastRate = rate;
  if (!still || fabs(chipRate) > DEAD_BAND_DPS) {
    heading += rate * dt;
  }

  if (!still) {
    zeroCount = 0;
    return;
  }
  if (zeroCount == 0) {
    zeroSum = 0;
    zeroMin = zeroMax = z;
  }
  zeroSum += z;
  zeroMin = min(zeroMin, z);
  zeroMax = max(zeroMax, z);
  if (++zeroCount == ZERO_SAMPLES) {
    if (zeroMax - zeroMin <= ZERO_SPREAD) {
      offset = (float)zeroSum / ZERO_SAMPLES;
    }
    zeroCount = 0;
  }
}

float yaw() { return heading; }
float rate() { return lastRate; }
float jolt() { return lastJolt; }
float joltX() { return joltDx; }
float joltY() { return joltDy; }
uint16_t readings() { return readingCount; }
bool ok() { return found; }

void setRestTarget(int target) { restTarget = target; }
void setGain(float g) { gain = g; }
float getGain() { return gain; }
int getRestTarget() { return restTarget; }
uint8_t getRange() { return range; }

bool retrim(int target) {
  if (!found) {
    return false;
  }
  restTarget = target;
  trimZero();
  offset = averageZ(ZERO_SAMPLES);
  zeroCount = 0;
  lastMicros = micros();
  return true;
}

bool setRange(uint8_t r) {
  if (!found || r > 3 || !writeRegister(REG_GYRO_CONFIG, r << 3)) {
    return false;
  }
  float lsb = 131.0 / (1 << r);
  offset *= lsb / lsbPerDps;  // the zero offset is re-measured anyway once the car stands still
  lsbPerDps = lsb;
  range = r;
  zeroCount = 0;
  return true;
}

bool raw(uint8_t *config, int16_t *values) {
  uint8_t b[14];
  if (!readRegisters(REG_WHO_AM_I, config, 1) || !readRegisters(REG_DLPF, config + 1, 3)
      || !readRegisters(REG_Z_TRIM, b, 2)) {
    return false;
  }
  values[6] = word(b);
  if (!readRegisters(REG_ACCEL_X, b, 14)) {
    return false;
  }
  for (uint8_t i = 0; i < 3; i++) {
    values[i] = word(b + 2 * i);          // accel x y z
    values[3 + i] = word(b + 8 + 2 * i);  // gyro x y z (after the temperature)
  }
  return true;
}

}  // namespace gyro
