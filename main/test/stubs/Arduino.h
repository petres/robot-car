// Stand-in for the Arduino core, for testing the firmware on the PC (see ../run.sh).
#pragma once
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <algorithm>
#include <string>

using std::max;
using std::min;

typedef bool boolean;
#define HIGH 1
#define LOW 0
#define INPUT 0
#define OUTPUT 1
#define INPUT_PULLUP 2
#define A0 14
#define A1 15
#define A2 16
#define A3 17
// AVR registers used by sonar.cpp: PINB bit 4 = D12 (the echo pin), pin change interrupt setup
#define _BV(b) (1 << (b))
#define PB4 4
#define PINB ((uint8_t)(fake::pins[12] ? _BV(PB4) : 0))
#define PCINT4 4
#define PCIE0 0
extern uint8_t PCMSK0, PCICR;
#define ISR(vector) void isr_##vector()
#define constrain(v, lo, hi) ((v) < (lo) ? (lo) : ((v) > (hi) ? (hi) : (v)))

namespace fake {
extern unsigned long now_us;
extern int pins[32];      // digital levels written / to be read
extern int pwm[32];       // analogWrite values
extern int analog[32];    // analogRead values
extern std::string serialIn, serialOut;
extern bool triggered;    // a pulse on D13 ended (the distance sensor's trigger)
}  // namespace fake

inline unsigned long millis() { return fake::now_us / 1000; }
inline unsigned long micros() { return fake::now_us; }
inline void delay(unsigned long ms) { fake::now_us += ms * 1000; }
inline void delayMicroseconds(unsigned int us) { fake::now_us += us; }
inline void noInterrupts() {}
inline void interrupts() {}
inline void pinMode(uint8_t, uint8_t) {}
inline void digitalWrite(uint8_t pin, uint8_t v) {
  if (pin == 13 && fake::pins[13] && !v) fake::triggered = true;
  fake::pins[pin] = v;
}
inline int digitalRead(uint8_t pin) { return fake::pins[pin]; }
inline void analogWrite(uint8_t pin, int v) { fake::pwm[pin] = v; }
inline int analogRead(uint8_t pin) { return fake::analog[pin]; }

class __FlashStringHelper;
#define F(s) (reinterpret_cast<const __FlashStringHelper *>(s))

struct FakeSerial {
  void begin(long) {}
  int availableForWrite() { return 63; }
  int available() { return (int)fake::serialIn.size(); }
  int read() {
    if (fake::serialIn.empty()) return -1;
    char c = fake::serialIn[0];
    fake::serialIn.erase(0, 1);
    return (unsigned char)c;
  }
  void print(char c) { fake::serialOut += c; }
  void print(const char *s) { fake::serialOut += s; }
  void print(const __FlashStringHelper *s) { fake::serialOut += reinterpret_cast<const char *>(s); }
  void print(int v) { fake::serialOut += std::to_string(v); }
  void print(long v) { fake::serialOut += std::to_string(v); }
  void print(double v) {
    char b[32];
    snprintf(b, sizeof b, "%.2f", v);
    fake::serialOut += b;
  }
};
extern FakeSerial Serial;
