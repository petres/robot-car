// Heading from the MPU6050 (GY-521) z gyro, for driving straight.
// The gyro's zero offset is measured at start and again whenever the car stands still.
#ifndef GYRO_H
#define GYRO_H

#include <Arduino.h>

namespace gyro {

bool init();               // false: no gyro found (the car then drives without correction)
void update(bool still);   // call from loop(); still: the motors are off
float yaw();               // degrees since start, same sign as in the ELEGOO firmware (the steering correction relies on it)
bool ok();

}  // namespace gyro

#endif
