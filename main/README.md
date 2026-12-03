# UNO firmware

Firmware of the car's Arduino UNO: TB6612 motor driver, MPU6050 gyro, mode button, RGB LED, optional
camera servos, line sensor (read only). A rewrite (2026-12) of ELEGOO's `SmartRobotCarV4.0_V1_20230201` (in git history
until commit `ca6457b`), keeping its serial protocol for the commands below.

| file | |
|---|---|
| `main.ino` | modes, serial protocol, link watchdog, battery, button, LED, servo |
| `motors.cpp` | TB6612 output with soft start and pause before reversing |
| `gyro.cpp` | MPU6050 (direct I2C): heading from the z gyro, offset re-measured while standing still; jolts from the accelerometer |
| `test/` | tests on the PC with fake hardware: `main/test/run.sh` |
| `bin/flash-wifi.sh` | flash over Wi-Fi through the ESP32 (below) |

## Build and flash

FastLED comes from `addLibrary/FastLED-master.zip` (unzip it somewhere outside the sketch folder).
Shield switch on **upload** while flashing, back on **cam** to drive.

```bash
arduino-cli compile -b arduino:avr:uno --library <dir>/FastLED-master --output-dir .build/uno main
avrdude -C <avrdude.conf> -p atmega328p -c arduino -b 115200 -P /dev/ttyUSB0 -U flash:w:.build/uno/main.ino.hex:i
```

### Over Wi-Fi, through the ESP32

```bash
main/bin/flash-wifi.sh 192.168.123.52      # builds, then asks you to press the reset button
```

The script asks the ESP32 (`POST /uno-flash` with the OTA token, `camera/uno_flash.h`) to stop relaying
and switch the serial line to the bootloader's speed (115200 asked; a 16 MHz UNO really sends 117647,
which the ESP32 matches exactly; at 115200 reading the flash back broke off now and then). After a reset the UNO's bootloader (Optiboot)
waits about 1 s for an upload; pressing the reset button on the shield starts it. The ESP32 keeps sending
it lone `0x20` bytes, which Optiboot answers in pairs and which, unlike a `GET_SYNC`, cannot make it quit
(it quits on any command not followed by `0x20`, e.g. after a byte left over from its LED flash time).
Once it answers, the ESP32 keeps it awake until avrdude connects to port 102 (`-P net:<ip>:102`) and
sends its first byte; from then on the data passes through. The old firmware is read back into
`.build/uno-<ip>-backup-<time>.hex` first. The shield switch stays on "cam". A watchdog reset does not
start Optiboot, so without the button the UNO cannot be flashed this way (a wire from a free pin to RESET
would make it fully remote). `GET /uno-flash` shows the state and the first bytes in each direction.
First used on car 2 on 2026-12-03 (about 15 s for backup, write and verify).

`main/test/fake_bootloader.py` plays ESP32 + bootloader for testing the script (see its docstring).

## Behaviour

- **Soft start:** each side speeds up by at most 1 PWM step per 4 ms (0 to 250 in 1 s); slowing down and
  stopping are immediate. A side that reverses stops, waits 150 ms, then starts softly. (Current peaks at
  full speed made the battery voltage drop and reset the ESP32.)
- **Straight driving:** forward/backward hold the heading from the start of the move with the gyro
  (2 PWM steps per degree). Without a gyro the car drives without correction.
- **Gyro direction:** the correction needs to know which way the gyro counts (ELEGOO's code assumes
  one way; a module mounted the other way round makes the car steer away from its course). Every spin
  on the spot (`N:102` left/right, `N:3`, `N:120`, at least speed 50 and 30 °/s) shows it; when 0.3 s of
  spinning disagree with the stored direction, the car switches and keeps it in EEPROM (byte 0 = 0xA5,
  byte 1 = +1 or -1).
- **Heading:** each heartbeat is also answered with `{Y_<0..359>}`, degrees clockwise since the start.
- **Bumps:** the accelerometer (±4 g, x and y) minus its running average is the jolt. While driving, a
  jolt of 1 g or more (`N:121`, default 10 × 0.1 g) stops the car and sends `{blocked}`; a turn brakes
  and still answers with its angle. For 0.5 s after that, driving commands are ignored (and answered
  `{H_blocked}`), so commands already on their way do not push on into the obstacle. `N:122` tells the
  largest jolt while driving since the last `N:122`, to choose the limit. Measured on car 2 (2026-12-04):
  driving on a wooden floor reaches 0.6 g, but pressing against a cushion only 0.4 g, and the wheels
  then stall without a jolt: soft obstacles are not detected (idea: detect the stall by the missing
  vibration).
- **Gyro trim and gain:** at start the chip's own z offset register (0x17/0x18) is set so that the reading
  at rest is 0 (or the target from `N:125`). Car 2's chip (ID 0x68, looks genuine) read +11 °/s at rest and
  only about 1/5.8 of the real rotation, in both directions and every range: a "90°" turn went about 520°.
  `N:126 D1 580` (gain × 5.80, in EEPROM) fixed it: 90/180/360° turns correct by eye (2026-12-04).
- **Turning by an angle (`N:120`):** spins (with soft start) until the gyro has seen the angle minus
  what the car will coast after braking, short-brakes, waits 0.3 s and reports the measured angle.
  The coasting time is learned from each turn (starts at 0.05 s). Gives up when the car stops rotating
  (stuck) or after 2 s + 40 ms per degree. The gyro runs at ±500 °/s (fast spins exceed 250).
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
| `{Heartbeat}` | from the ESP32, once a second while a client is connected | `{V_7.62}` battery voltage, then `{Y_<0..359>}` heading (with gyro) |
| `N:102 D1 D2` | joystick: D1 1 forward, 2 backward, 3 left, 4 right (on the spot), 5 forward-left, 6 backward-left, 7 forward-right, 8 backward-right, 9 stop; D2 speed 0..255 | none |
| `N:100` | stop everything (standby) | `{ok}` |
| `N:110` | the same | `{H_ok}` |
| `N:3 D1 D2` | D1 1 left, 2 right, 3 forward, 4 backward; D2 speed | `{H_ok}` |
| `N:2 D1 D2 T` | the same for T ms, then stop (T 0: no limit) | `{H_ok}` when done |
| `N:1 D1 D2 D3` | one side: D1 0 both, 1 right, 2 left; D2 speed; D3 0 stop, 1 forward, 2 backward | `{H_ok}` |
| `N:4 D1 D2` | D1 right side, D2 left side, forward | `{H_ok}` |
| `N:5 D1 D2` | servo D1 1 pan, 2 tilt, 3 both to D2 degrees (pan 10..170, tilt 30..110) | `{H_ok}` |
| `N:106 D1` | servo step: 1 down, 2 up, 3 left, 4 right, 5 centre | `{ok}` |
| `N:120 D1 D2 D3` | turn on the spot by an angle: D1 3 left / 4 right, D2 degrees 1..360, D3 speed (0: 90) | `{H_<degrees turned>}` when done, `{H_nogyro}` without gyro |
| `N:22 D1` | line sensor D1 0 left, 1 middle, 2 right | `{H_<0..1023>}` (darker = higher) |
| `N:23` | lifted off the ground? | `{H_true}` / `{H_false}` |
| `N:121 D1` | stop on jolts of D1 × 0.1 g or more (0: off; default 10, at most 40) | `{H_ok}` |
| `N:122` | largest jolt while driving since the last `N:122`, in 0.01 g | `{H_<n>}` |
| `N:123` | gyro diagnosis, raw: chip id, DLPF, gyro and accel config, accel xyz, gyro xyz, z offset register | `{H_<11 numbers>}` |
| `N:124 D1` | gyro range 0..3 (±250, 500 (default), 1000, 2000 °/s) until the next start | `{H_ok}` |
| `N:125 D1` | trim the gyro to read D1 × 100 at rest (-300..300; car standing still, takes 0.6 s), kept in EEPROM | `{H_ok}` |
| `N:126 D1` | gyro gain D1 / 100 (50..2000) for a chip that reads too little, kept in EEPROM (byte 5 = 0xA7, 6–7 value) | `{H_ok}` |
| (from the car) | bumped into something and stopped | `{blocked}` |

Gone with the rewrite: distance sensor (`N:21`, obstacle and follow modes), line tracking (`N:101`),
IR remote, light commands (`N:7`, `N:8`, `N:105`). Sensor queries no longer end joystick driving.
