#include "gyro.h"

#include <Wire.h>

namespace gyro {

const uint8_t ADDRESS = 0x68;
const uint8_t REG_DLPF = 0x1A, REG_GYRO_CONFIG = 0x1B, REG_GYRO_Z = 0x47, REG_PWR_MGMT_1 = 0x6B, REG_WHO_AM_I = 0x75;
const float LSB_PER_DPS = 131.0;   // +-250 deg/s range
const uint8_t PERIOD_MS = 10;
const float DEAD_BAND_DPS = 1.0;   // slower turning counts as noise
const uint8_t ZERO_SAMPLES = 100;  // 1 s of standing still ...
const int ZERO_SPREAD = 40;        // ... with readings this close together: new offset

static bool found = false;
static float offset = 0, heading = 0;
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

static bool readZ(int *z) {
  uint8_t b[2];
  if (!readRegisters(REG_GYRO_Z, b, 2)) {
    return false;
  }
  *z = (int16_t)((b[0] << 8) | b[1]);
  return true;
}

bool init() {
  Wire.begin();
  Wire.setClock(400000);
  Wire.setWireTimeout(3000, true);  // a stuck bus must not hang the car
  uint8_t id = 0;
  // clones answer with different ids (0x68, 0x70, 0x72, 0x98, ...): anything but no answer
  found = readRegisters(REG_WHO_AM_I, &id, 1) && id != 0x00 && id != 0xFF
          && writeRegister(REG_PWR_MGMT_1, 0x01)   // wake up, clock from the x gyro
          && writeRegister(REG_GYRO_CONFIG, 0x00)  // +-250 deg/s
          && writeRegister(REG_DLPF, 0x03);        // 44 Hz low pass
  if (!found) {
    return false;
  }
  delay(50);
  long sum = 0;
  int z;
  for (uint8_t i = 0; i < ZERO_SAMPLES; i++) {
    if (readZ(&z)) {
      sum += z;
    }
    delay(2);
  }
  offset = (float)sum / ZERO_SAMPLES;
  lastMicros = micros();
  return true;
}

void update(bool still) {
  if (!found || millis() - lastRead < PERIOD_MS) {
    return;
  }
  lastRead = millis();
  int z;
  if (!readZ(&z)) {
    return;
  }
  unsigned long now = micros();
  float dt = (now - lastMicros) / 1e6;
  lastMicros = now;

  float rate = -(z - offset) / LSB_PER_DPS;
  if (fabs(rate) > DEAD_BAND_DPS) {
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
bool ok() { return found; }

}  // namespace gyro
