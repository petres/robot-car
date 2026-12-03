#pragma once
// fake MPU6050: WHO_AM_I 0x68, gyro z = fake::gyroZ
#include "Arduino.h"
namespace fake { extern int gyroZ; extern bool gyroPresent; }
struct FakeWire {
  uint8_t reg = 0, out[8];
  int outLen = 0, outPos = 0, txLen = 0;
  void begin() {}
  void setClock(long) {}
  void setWireTimeout(long, bool) {}
  void beginTransmission(uint8_t) { txLen = 0; }
  void write(uint8_t b) { if (txLen++ == 0) reg = b; }
  uint8_t endTransmission(bool = true) { return fake::gyroPresent ? 0 : 2; }
  uint8_t requestFrom(uint8_t, uint8_t n) {
    if (!fake::gyroPresent) return 0;
    outLen = n; outPos = 0;
    if (reg == 0x75) out[0] = 0x68;
    if (reg == 0x47) { out[0] = (uint8_t)((fake::gyroZ >> 8) & 0xFF); out[1] = (uint8_t)(fake::gyroZ & 0xFF); }
    return n;
  }
  int read() { return outPos < outLen ? out[outPos++] : -1; }
};
extern FakeWire Wire;
