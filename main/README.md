# UNO firmware

Firmware of the car's Arduino UNO: TB6612 motor driver, MPU6050 gyro, mode button, RGB LED, optional
camera servos, line sensor (read only). A rewrite (2026-12) of ELEGOO's `SmartRobotCarV4.0_V1_20230201` (in git history
until commit `ca6457b`), keeping its serial protocol for the commands below.

| file | |
|---|---|
| `main.ino` | modes, serial protocol, link watchdog, battery, button, LED, servo |
| `motors.cpp` | TB6612 output with soft start and pause before reversing |
| `gyro.cpp` | heading from the MPU6050 z gyro (direct I2C), offset re-measured while standing still |
| `test/` | tests on the PC with fake hardware: `main/test/run.sh` |

## Build and flash

FastLED comes from `addLibrary/FastLED-master.zip` (unzip it somewhere outside the sketch folder).
Shield switch on **upload** while flashing, back on **cam** to drive.

```bash
arduino-cli compile -b arduino:avr:uno --library <dir>/FastLED-master --output-dir .build/uno main
avrdude -C <avrdude.conf> -p atmega328p -c arduino -b 115200 -P /dev/ttyUSB0 -U flash:w:.build/uno/main.ino.hex:i
```

## Behaviour

- **Soft start:** each side speeds up by at most 1 PWM step per 4 ms (0 to 250 in 1 s); slowing down and
  stopping are immediate. A side that reverses stops, waits 150 ms, then starts softly. (Current peaks at
  full speed made the battery voltage drop and reset the ESP32.)
- **Straight driving:** forward/backward hold the heading from the start of the move with the gyro
  (2 PWM steps per degree). Without a gyro the car drives without correction.
- **Link watchdog:** the ESP32 passes on its client's heartbeat once a second. After the first one,
  driving stops when no message arrives for 2 s. `N:100` (sent by the ESP32 when its client leaves)
  switches the watchdog off again, so clients without heartbeats work as before.
- **Battery:** measured every 20 ms and smoothed; below 7.0 V for 5 s the LED flashes red every 3 s,
  until the voltage is above 7.2 V again.
- **LED:** standby breathing violet (blue while a client is connected), driving violet.
- **Mode button:** stop.
- Nothing blocks the loop: a servo move runs in the background (powered for 0.5 s).
- `{ready}` is sent once after a start, so a reset of the UNO shows up in the web page's received list.

## Serial protocol (9600 baud, from the ESP32)

Messages are flat JSON objects in `{}`. `H` is an optional tag echoed in the reply.

| command | meaning | reply |
|---|---|---|
| `{Heartbeat}` | from the ESP32, once a second while a client is connected | `{V_7.62}` battery voltage |
| `N:102 D1 D2` | joystick: D1 1 forward, 2 backward, 3 left, 4 right (on the spot), 5 forward-left, 6 backward-left, 7 forward-right, 8 backward-right, 9 stop; D2 speed 0..255 | none |
| `N:100` | stop everything (standby) | `{ok}` |
| `N:110` | the same | `{H_ok}` |
| `N:3 D1 D2` | D1 1 left, 2 right, 3 forward, 4 backward; D2 speed | `{H_ok}` |
| `N:2 D1 D2 T` | the same for T ms, then stop (T 0: no limit) | `{H_ok}` when done |
| `N:1 D1 D2 D3` | one side: D1 0 both, 1 right, 2 left; D2 speed; D3 0 stop, 1 forward, 2 backward | `{H_ok}` |
| `N:4 D1 D2` | D1 right side, D2 left side, forward | `{H_ok}` |
| `N:5 D1 D2` | servo D1 1 pan, 2 tilt, 3 both to D2 degrees (pan 10..170, tilt 30..110) | `{H_ok}` |
| `N:106 D1` | servo step: 1 down, 2 up, 3 left, 4 right, 5 centre | `{ok}` |
| `N:22 D1` | line sensor D1 0 left, 1 middle, 2 right | `{H_<0..1023>}` (darker = higher) |
| `N:23` | lifted off the ground? | `{H_true}` / `{H_false}` |

Gone with the rewrite: distance sensor (`N:21`, obstacle and follow modes), line tracking (`N:101`),
IR remote, light commands (`N:7`, `N:8`, `N:105`). Sensor queries no longer end joystick driving.
