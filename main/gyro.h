// MPU6050 (GY-521): heading from the z gyro (driving straight, turning by an angle) and jolts from
// the accelerometer (bumping into something). The gyro's zero offset is measured at start and again
// whenever the car stands still.
#ifndef GYRO_H
#define GYRO_H

#include <Arduino.h>

namespace gyro {

bool init();               // false: no gyro found (the car then drives without correction)
void update(bool still);   // call from loop(); still: the motors are off
float yaw();               // degrees since start, same sign as in the ELEGOO firmware (the steering correction relies on it)
float rate();              // degrees per second, latest reading (same sign as yaw())
float jolt();              // g: horizontal acceleration minus its recent average, latest reading
float joltX();             // g: the latest jolt per axis, signed (x, y of the chip)
float joltY();
uint16_t readings();       // counts the readings (one every 10 ms), to tell a new one
bool ok();
void setRestTarget(int target);  // before init(): raw reading at rest to trim the chip to (default 0)
bool retrim(int target);         // trim again now (the car must stand still, takes ~0.5 s)
void setGain(float gain);        // readings x gain, for a chip that reads too little
float getGain();
int getRestTarget();
uint8_t getRange();
bool setRange(uint8_t range);  // 0..3: +-250, 500 (default), 1000, 2000 deg/s; until the next start
// for finding problems: chip id, the three config registers as read back, raw accel xyz and gyro xyz
bool raw(uint8_t *config /* 4: id, dlpf, gyro, accel */, int16_t *values /* 7: + z offset register */);

}  // namespace gyro

#endif
