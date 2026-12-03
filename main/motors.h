// Two motor sides on the TB6612 driver, with a soft start: a side speeds up by at most
// 1 PWM step per RAMP_MS (0 -> 250 in 1 s); slowing down and stopping happen at once.
// A side that changes direction stops first and waits REVERSE_PAUSE_MS. Current peaks from
// starting or reversing at full speed make the battery voltage drop and reset the ESP32.
#ifndef MOTORS_H
#define MOTORS_H

#include <Arduino.h>

namespace motors {

const uint8_t RAMP_MS = 4;
const uint16_t REVERSE_PAUSE_MS = 150;

void init();
// signed speeds -255..255, positive = forward
void set(int left, int right);
void stop();          // both sides off at once (driver in standby, wheels coast)
void brake();         // both sides off at once, short brake (for stopping at an angle)
void update();        // call from loop()
bool idle();          // both sides stopped and nothing to do
int left();           // speeds applied right now
int right();

}  // namespace motors

#endif
