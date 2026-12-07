# UNO firmware

Firmware of the car's Arduino UNO: TB6612 motor driver, MPU6050 gyro, mode button, RGB LED, optional
camera servos, line sensor (read only). A rewrite (2026-12) of ELEGOO's `SmartRobotCarV4.0_V1_20230201` (in git history
until commit `ca6457b`), keeping its serial protocol for the commands below.

| file | |
|---|---|
| `main.ino` | modes, serial protocol, link watchdog, battery, button, LED, servo |
| `motors.cpp` | TB6612 output with soft start and pause before reversing |
| `sonar.cpp` | ultrasonic distance sensor (HC-SR04, shield port: trigger D13, echo D12), pinged every 60 ms, echo timed by a pin change interrupt (never blocks the loop) |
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

Disconnect the web server from the car first (`POST /api/disconnect`, on pepi
`curl -X POST 127.0.0.1:8781/api/disconnect` for rc1, 8782 for rc2): its camera stream loads the
ESP32's Wi-Fi, and a stall of about 1 s makes the bootloader give up (on 2026-12-05 five tries on car 1
broke off while the stream ran, the first one without it went through). Keep the wheels off the ground:
a write that breaks off leaves a half-written program.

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
would make it fully remote; not D12/D13, the distance sensor uses them). `GET /uno-flash` shows the state and the first bytes in each direction.
First used on car 2 on 2026-12-03 (about 15 s for backup, write and verify).

`main/test/fake_bootloader.py` plays ESP32 + bootloader for testing the script (see its docstring).

## Behaviour

- **Soft start:** each side speeds up by at most 1 PWM step per 4 ms (0 to 250 in 1 s); slowing down and
  stopping are immediate. A side that reverses stops, waits 150 ms, then starts softly. (Current peaks at
  full speed made the battery voltage drop and reset the ESP32.)
- **Straight driving:** forward/backward hold the heading from the start of the move with the gyro:
  2 PWM steps per degree off course, plus optionally (`N:130`, off by default) an integral part per
  degree-second, which takes out a steady pull to one side (P alone leaves the car a few degrees
  off course; the integral part is limited to 60 PWM steps). Without a gyro the car drives without correction.
- **Per-car settings:** the web server sends the car's settings from its config (`uno` in
  `web/deploy/rc*.json`, see `web/README.md`) after connecting and whenever the UNO says `{ready}`
  (it restarted), so they need not live only in EEPROM. `N:131` reads them back.
- **Gyro direction:** the correction needs to know which way the gyro counts (ELEGOO's code assumes
  one way; a module mounted the other way round makes the car steer away from its course). Every spin
  on the spot (`N:102` left/right, `N:3`, `N:120`, at least speed 50 and 30 °/s) shows it; when 0.3 s of
  spinning disagree with the stored direction, the car switches and keeps it in EEPROM (byte 0 = 0xA5,
  byte 1 = +1 or -1). `N:129 D1 1` / `-1` sets it instead and stops the learning (byte 0 = 0xA4);
  `N:129 D1 0` learns again. Until it is known, a wrong direction makes the car steer away from its
  course and the push check stop it.
- **Heading:** each heartbeat is also answered with `{Y_<0..359>}`, degrees clockwise since the start.
- **Bumps** (`{blocked}` plus the reason `{B_push}` or `{B_impact}`; a turn brakes and still answers with
  its angle; for 0.5 s after that, driving commands are ignored and answered `{H_blocked}`, so commands
  already on their way do not push on into the obstacle):
  - **Pushing (on by default):** driving straight (forward/backward, speed 60 or more), the car is
    10° or more off course for 0.4 s (`N:128`): something holds it and twists it, and the straight
    hold cannot bring it back. When the car turns back towards the course by 2° (the overshoot after
    a curve), the time starts again.
  - **Distance sensor (off by default, `N:134`):** driving forward (also forward curves and both sides
    forward with `N:1`/`N:4`), two readings in a row (60 ms apart) closer than the limit:
    `{blocked}{B_range}`. Backing away and turning on the spot are always allowed. A single stray
    echo does not stop the car. The sensor looks straight ahead in a cone of about 15°, from its own
    height: thin chair legs and things lower than the sensor can go unseen.
  - **Impact (off by default):** a single accelerometer reading (x/y minus its running average) over
    the limit (`N:121`), except within 300 ms of a sudden speed change (a side starting, stopping,
    reversing or dropping by 25 at once, as when steering): the car jerks by itself then.
  - Measured on car 1 (2026-12-04 evening, speed 120, `N:127` recording, `.build/rec/`): wall hits are
    one sharp reading of 2.6–3.2 g with the next one already low, and the car then twists against
    the wall (10–35° off course within 0.5 s); a cushion gives only 1.1 g, but 16° off course after
    2.7 s. Free driving: course error at most 6.5°, jolts usually up to 1.8 g but once 3.8 g (cause
    unknown), so the impact check stays off. Less vibration while pushing is real but too weak to
    tell (free driving has quiet stretches too). Car 2 (2026-12-04 night): free driving 0.6 g,
    cushion 0.4 g. Car 1 (rc1) 2026-12-06 night, blind driving in the dark at speed 130 with 2.4 g:
    15 impact stops and 8 push stops; since then rc1's config sets `impact_g` 2.4.
- **Gyro trim and gain:** at start the chip's own z offset register (0x17/0x18) is set so that the reading
  at rest is 0 (or the target from `N:125`). Car 2's chip (ID 0x68, looks genuine) read +11 °/s at rest and
  only about 1/5.8 of the real rotation, in both directions and every range: a "90°" turn went about 520°.
  `N:126 D1 580` (gain × 5.80, in EEPROM) fixed it: 90/180/360° turns correct by eye (2026-12-04).
- **Turning by an angle (`N:120`):** spins (with soft start) until the gyro has seen the angle minus
  what the car will coast after braking, short-brakes, waits 0.3 s and reports the measured angle.
  The coasting time is learned from each turn (starts at 0.05 s) and kept in EEPROM (byte 8 = 0xA8,
  byte 9 in 2 ms units; written when it moved by 6 ms or more). Gives up when the car stops rotating
  (stuck) or after 2 s + 40 ms per degree. A turn always answers: when something else ends it (stop,
  another drive or turn command, the button, the link watchdog) with the angle so far.
  The gyro runs at ±500 °/s (fast spins exceed 250).
- **Gyro noise:** standing still, turning slower than 1 °/s on the chip's own reading (before the gain)
  counts as noise. While driving every reading counts, so the straight hold also sees a slow veer.
- **Link watchdog:** the ESP32 passes on its client's heartbeat once a second. After the first one,
  driving stops when no message arrives for 2 s. `N:100` (sent by the ESP32 when its client leaves)
  switches the watchdog off again, so clients without heartbeats work as before.
- **Battery:** measured every 20 ms and smoothed; below 7.0 V for 5 s the LED flashes red every 3 s
  (also when the LED is off), until the voltage is above 7.2 V again.
- **LED:** off after a start. `N:132` switches it: status colours (standby breathing violet, blue
  while a client is connected, driving violet) or a fixed colour. `N:133` sets the brightness (10 of
  255 after a start) for every mode and the low battery flash.
- **Mode button:** stop.
- Nothing blocks the loop: a servo move runs in the background (powered for 0.5 s).
- `{ready}` is sent once after a start, so a reset of the UNO shows up in the web page's received list.

## Serial protocol (9600 baud, from the ESP32)

Messages are flat JSON objects in `{}`. `H` is an optional tag echoed in the reply.

| command | meaning | reply |
|---|---|---|
| `{Heartbeat}` | from the ESP32, once a second while a client is connected | `{V_7.62}` battery voltage, then `{Y_<0..359>}` heading (with gyro), then `{D_<cm>}` distance ahead (0 nothing within ~4 m, −1 no sensor; since 2026-12-07) |
| `N:102 D1 D2` | joystick: D1 1 forward, 2 backward, 3 left, 4 right (on the spot), 5 forward-left, 6 backward-left, 7 forward-right, 8 backward-right, 9 stop; D2 speed 0..255 (0: stop) | none |
| `N:100` | stop everything (standby) | `{ok}` |
| `N:110` | the same | `{H_ok}` |
| `N:3 D1 D2` | D1 1 left, 2 right, 3 forward, 4 backward; D2 speed | `{H_ok}`; `{H_bad}` for a bad D1 |
| `N:2 D1 D2 T` | the same for T ms, then stop (T 0: no limit) | `{H_ok}` when done (T 0: at once); `{H_bad}` for a bad D1 |
| `N:1 D1 D2 D3` | one side: D1 0 both, 1 right, 2 left; D2 speed; D3 0 stop, 1 forward, 2 backward | `{H_ok}` |
| `N:4 D1 D2` | D1 right side, D2 left side, forward | `{H_ok}` |
| `N:5 D1 D2` | servo D1 1 pan, 2 tilt, 3 both to D2 degrees (pan 10..170, tilt 30..110) | `{H_ok}` |
| `N:106 D1` | servo step: 1 down, 2 up, 3 left, 4 right, 5 centre | `{ok}` |
| `N:120 D1 D2 D3` | turn on the spot by an angle: D1 3 left / 4 right, D2 degrees 1..360, D3 speed (0: 90) | `{H_<degrees turned>}` when done or ended early, `{H_nogyro}` without gyro |
| `N:22 D1` | line sensor D1 0 left, 1 middle, 2 right | `{H_<0..1023>}` (darker = higher) |
| `N:23` | lifted off the ground? | `{H_true}` / `{H_false}` |
| `N:21` | distance sensor | `{H_<cm>}` (0 nothing within ~4 m, −1 no sensor) |
| `N:134 D1` | driving forward: stop when the distance sensor reads closer than D1 cm (0 off, the default; up to 200), until restart | `{H_ok}` / `{H_bad}`; the stop: `{blocked}{B_range}` |
| `N:121 D1` | impact: stop on a jolt of D1 × 0.1 g or more (0: off, the default; at most 40) | `{H_ok}` |
| `N:122` | since the last `N:122`: largest jolt the impact check saw (0.01 g) and largest course error driving straight (degrees) | `{H_<jolt>,<degrees>}` |
| `N:128 D1 D2` | pushing: stop when driving straight D1 degrees off course (0: off; default 10) for D2 ms (default 400; 0 keeps it) | `{H_ok}` |
| `N:127 D1` | recording for tuning: D1 1 on / 0 off; while the motors run, every 100 ms `{J_<left>,<right>,<vibration rms>,<peak>,<x mean>,<y mean>,<turn °/s>,<battery 0.01 V>}` (jolts in 0.01 g; skipped if the serial buffer is full) | `{H_ok}` |
| `N:123` | gyro diagnosis, raw: chip id, DLPF, gyro and accel config, accel xyz, gyro xyz, z offset register | `{H_<11 numbers>}` |
| `N:124 D1` | gyro range 0..3 (±250, 500 (default), 1000, 2000 °/s) until the next start | `{H_ok}` |
| `N:125 D1` | trim the gyro to read D1 × 100 at rest (-300..300; car standing still, takes 0.6 s), kept in EEPROM (byte 2 = 0xA6, 3–4 value). Blocks the UNO meanwhile: messages sent during it are lost (64-byte receive buffer), so wait for the answer | `{H_ok}` |
| `N:126 D1` | gyro gain D1 / 100 (50..2000) for a chip that reads too little, kept in EEPROM (byte 5 = 0xA7, 6–7 value) | `{H_ok}` |
| `N:129 D1` | gyro direction: 1 / -1 set it (spins no longer change it), 0 learn it from spins again; kept in EEPROM | `{H_ok}` / `{H_bad}` |
| `N:130 D1 D2` | straight hold: D1 Kp × 10 (PWM steps per degree, default 20), D2 Ki × 10 (per degree-second, default 0); 0..200 each, until the next start | `{H_ok}` / `{H_bad}` |
| `N:131` | settings: gain × 100, direction, learning (1/0), Kp × 10, Ki × 10, push degrees, push ms, impact (0.1 g), rest target / 100, gyro range, turn coasting ms, LED mode, LED brightness, range stop cm | `{H_<14 numbers>}` (13 before 2026-12-07: no range stop; 11 before 2026-12-06: no LED fields) |
| `N:132 D1 D2` | LED: D1 0 off (the default after a start), 1 status colours, 2 fixed colour D2 = 0xRRGGBB as a number (e.g. 16744448 = orange), until the next start | `{H_ok}` / `{H_bad}` |
| `N:133 D1` | LED brightness 1..255 (10 after a start), for every mode and the low battery flash, until the next start | `{H_ok}` / `{H_bad}` |
| (from the car) | bumped into something and stopped | `{blocked}` |

Gone with the rewrite: distance sensor (`N:21`, obstacle and follow modes), line tracking (`N:101`),
IR remote, light commands (`N:7`, `N:8`, `N:105`). Sensor queries no longer end joystick driving.
