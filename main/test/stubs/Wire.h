#pragma once
// fake MPU6050: WHO_AM_I 0x68, gyro z = fake::gyroZ + bias + offset register (0x17/0x18, 2 raw per step);
// a chip like car 2's clips the reading at 0
#include "Arduino.h"
namespace fake { extern int gyroZ, accelX, accelY, gyroBias, zTrim; extern bool gyroPresent, clipAtZero; extern float gyroSensitivity; }
struct FakeWire {
  uint8_t reg = 0, out[16];
  int outLen = 0, outPos = 0, txLen = 0;
  void begin() {}
  void setClock(long) {}
  void setWireTimeout(long, bool) {}
  void beginTransmission(uint8_t) { txLen = 0; }
  void write(uint8_t b) {
    if (txLen == 1 && reg == 0x17) fake::zTrim = (int16_t)((b << 8) | (fake::zTrim & 0xFF));
    if (txLen == 1 && reg == 0x18) fake::zTrim = (int16_t)((fake::zTrim & 0xFF00) | b);
    if (txLen++ == 0) reg = b;
  }
  static int gz() {
    int z = (int)(fake::gyroZ * fake::gyroSensitivity) + fake::gyroBias + 2 * fake::zTrim;
    return fake::clipAtZero && z < 0 ? 0 : z;
  }
  uint8_t endTransmission(bool = true) { return fake::gyroPresent ? 0 : 2; }
  uint8_t requestFrom(uint8_t, uint8_t n) {
    if (!fake::gyroPresent) return 0;
    outLen = n; outPos = 0;
    if (reg == 0x75) out[0] = 0x68;
    auto put = [&](int at, int v) { out[at] = (uint8_t)((v >> 8) & 0xFF); out[at + 1] = (uint8_t)(v & 0xFF); };
    if (reg == 0x47) put(0, gz());
    if (reg == 0x17) put(0, fake::zTrim);
    if (reg == 0x3B) {  // accel xyz, temperature, gyro xyz
      for (int i = 0; i < 14; i++) out[i] = 0;
      put(0, fake::accelX);
      put(2, fake::accelY);
      put(4, 8192);  // 1 g down
      put(12, gz());
    }
    return n;
  }
  int read() { return outPos < outLen ? out[outPos++] : -1; }
};
extern FakeWire Wire;
