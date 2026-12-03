#pragma once
#include "Arduino.h"
namespace fake { extern int servoAngle[32]; extern bool servoAttached[32]; }
class Servo {
  int pin = -1;
 public:
  void attach(int p) { pin = p; fake::servoAttached[p] = true; }
  void write(int a) { if (pin >= 0) fake::servoAngle[pin] = a; }
  void detach() { if (pin >= 0) fake::servoAttached[pin] = false; }
};
