// Ultrasonic distance sensor (HC-SR04 on ELEGOO's shield port: trigger D13, echo D12), facing
// straight ahead. Measures all the time without blocking the loop: a ping every PING_MS, the echo
// pulse timed by a pin change interrupt.
#pragma once
#include <Arduino.h>

namespace sonar {

void init();
void update();  // call from loop(): starts the next ping, finishes the last one

// latest distance in cm: > 0 a reading, 0 nothing within range (about 4 m), -1 no sensor (no echo
// pulse at all for a while)
int cm();
// readings in a row closer than `limit` cm (counts up to 255; a far or missing reading resets it)
uint8_t closer(int limit);
uint16_t readings();  // counts up with every finished ping (to see that a new one came in)

}  // namespace sonar
