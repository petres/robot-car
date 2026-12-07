# web interface

as replacement for the (closed source) mobile app, we implemented a simple
web interface for controlling the robot car. only this part of the repo can
be licensed and is lincensed under the license GNU GPLv3.

```
browser ──HTTP──> server (flask, :8888) ──TCP :100──> ESP32 ──serial──> UNO (motors, servo, sensors)
                          └──────────────HTTP :81 (MJPEG)──> ESP32 camera
```

## development

[pixi](https://pixi.sh) provides python, node and the python packages (`pixi.toml`):

```bash
cd client && pixi run npm install   # once
pixi run back                       # backend on 127.0.0.1:8888 (flask, debug)
pixi run front                      # frontend on :8000, proxies /api to :8888
```

`server/instance/config.json` holds the car's address (template:
`config.template.json`, `config-ap.json` for the car's own access point; pepi: `deploy/`):

| key | meaning |
|---|---|
| `host` | car (ESP32) address |
| `api.port` | TCP port of the ESP32's message relay (100) |
| `stream.port`, `stream.path` | MJPEG stream (81, `stream`) |
| `stream.control_port` | camera settings endpoint `/control` (80) |
| `stream.rotate180` | flip the picture on the camera after connecting (car mount is upside down) |
| `stream.controls` | more camera settings sent after connecting, e.g. `{"gainceiling": 4, "aec2": 1}` for dark rooms (names as in the ESP32's `/control`: `gainceiling` 0..6, `aec2` night exposure, `ae_level` -2..2, `brightness` -2..2, `quality`, `framesize`) |
| `servo` | the car has a camera servo: servo buttons and keys on the page, `/look` in the simple API (false) |
| `deadman_ms` | stop the car when the browser that drives it has not pinged for this long (1000) |
| `stuck_change` | `/move` and `/drive` stop with `stuck: true` when the car drives but its picture changes less than this in 1 s (mean grey-level difference of 40×30 thumbnails, 0..255; default 2, 0: off) |
| `distance` | distance calibration: `{"battery_v": 7.8, "measured": [[speed, ms, cm], ...]}`, moves measured with a tape measure (see below). Enables `cm=`, `/goto`, `/home`, positions (`pose`); without it these are off |
| `car` | the car's size and camera geometry for agents, listed at the end of the API docs (`/`) and at `/car` (all optional): `length_cm`, `width_cm`, `height_cm`, `camera_height_cm`, `camera_position` (text, e.g. "front centre"), `camera_fov_deg` (horizontal field of view, 60), `camera_offset_cm` (camera right of the car's middle, 0), `camera_ahead_cm` (how far the camera sits ahead of the axis the car turns on the spot about, default half of `length_cm`; for `/measure` `turn_deg`, tools/freespace.py and build_map), `camera_yaw_deg` (how far the camera points right of the car's heading, 0; measure: drive straight and find the point everything moves away from; its column is straight ahead), `camera_horizon` (row of the horizon as a share of the photo height, 0.5 for a level camera; rc1 0.625, read off photos: where the floor meets far walls). With `width_cm` and `camera_height_cm` the scales (`grid=1`, web app "scales") also show the floor in perspective: horizon, the car's track, floor distances in cm |
| `line_sensor` | the car's line sensor is connected: line readout on the detail page (true) |
| `uno` | per-car settings for the UNO, sent after connecting and again when the UNO restarts (`{ready}`), one at a time, each waiting for its answer; read back with `N:131`, shown in `/status` as `uno_settings` and on the detail page. Keys (all optional, unknown keys are an error): |
| `uno.gyro_gain` | gyro gain for a chip that reads too little (car 2: 5.8), `N:126`, also kept in EEPROM |
| `uno.gyro_sign` | gyro direction 1 / -1 (no more learning from spins) or 0 (learn), `N:129`, EEPROM |
| `uno.straight_kp`, `uno.straight_ki` | straight hold: PWM steps per degree off course (2) and per degree-second (0: off), `N:130` |
| `uno.push_deg`, `uno.push_ms` | push stop: this far off course driving straight for this long (10, 400; deg 0: off), `N:128` |
| `uno.impact_g` | impact stop on a jolt of this many g (0: off, the default), `N:121` |
| `uno.led` | the UNO's RGB LED: `off` (what the UNO starts with), `status` (breathing violet / blue standby, violet driving) or a colour `#rrggbb`, `N:132`; a low battery flashes red in every mode |
| `uno.led_brightness` | LED brightness 1..255 for every mode and the low battery flash (the UNO starts with 10), `N:133` |
| `uno.range_stop_cm` | driving forward, stop when the ultrasonic distance sensor reads closer than this (cm, 0: off, the default), `N:134`; answers say `blocked_by: range` (rc1 since 2026-12-07: 12) |
| `uno.gyro_range` | 0..3: ±250, 500 (default), 1000, 2000 °/s, `N:124` |
| `uno.gyro_rest` | trim the chip to read this × 100 at rest, `N:125` (sent last: blocks the UNO for ~0.7 s, the car must stand still); EEPROM |
| `log_level`, `log_dir` | log file `robot-car.log` (rotated, 3 × 1 MB), default dir `instance/` |

`ROBOT_CAR_CONFIG=/path/config.json` overrides the config file.

## client (frontend)

stack: js, webpack, vue, vuex, tailwind

- `/` full screen camera with joystick (bottom right), camera servo buttons; arrow keys
  drive (two keys = diagonal), `a`/`s` turn the camera
- both pages: status line with car/camera connection, battery voltage (red below 7.0 V) and the
  car's Wi-Fi signal (yellow below −60 dBm, red below −70 dBm)
- `/detail` connect/disconnect, buttons, speed slider, line sensor, direct messages,
  replies from the car, camera board status (uptime, last reset reason, Wi-Fi signal)
- `src/drive.js` holds the driving logic for both pages; `src/motion.js` shapes the commands:
  - soft start: speed rises by at most 20 per command, one command per 80 ms (0 → 120 in
    about 0.5 s); slowing down and stopping happen at once
  - a change that turns a motor the other way (forward → backward, forward → spin) sends
    stop, waits 200 ms, then starts softly
  - the same command is not sent twice in a row

  Current peaks from full-speed starts and reversals can brown out the camera board (it
  reboots and the connection drops); the detail page shows `last reset: brownout` in red then.

## server (backend)

stack: python, flask

- `robot.py`: TCP connection to the ESP32. Messages are `{...}` (JSON for commands,
  `{Heartbeat}` both ways every second; the ESP32 stops the car after 3 missed heartbeats).
  One thread sends (heartbeats + queued commands), one receives and splits the byte stream
  into messages.
- `camera.py`: reads the MJPEG stream in a thread and keeps the latest frame; `/stream`
  passes on each new frame once.
- `api.py`: endpoints, all under `/api` behind the proxy:

| endpoint | |
|---|---|
| `GET /status` | `is_alive`, `is_streaming`, `moving`, `deadman_stops`, `battery_v` (UNO's answer to heartbeats), `heading_deg`, `uno_settings` (`state` none/pending/ok/failed, `errors`, `uno`: the settings read back), `uno_restarts`, last 20 `received` messages |
| `GET /config` | the config |
| `POST /connect`, `POST /disconnect` | car first, then camera (a missing camera does not block the car) |
| `POST /send` `{message, client, seq}` | queue a message; per client, a `seq` not higher than the last one is dropped (`dropped: true`), so a late move cannot overtake a stop |
| `POST /ping` `{client}` | keepalive; the page sends one every 250 ms |
| `GET /stream`, `GET /img` | camera (MJPEG / single JPEG) |
| `GET /board` | camera board: `reset_reason`, `uptime_s`, `rssi`, `tx_power_dbm` (its `/status`); also logged on connect |
| `GET /log` | log file |

### simple API for scripts and LLM agents

`server/simple.py`: plain GET calls `/photo` (fresh JPEG, taken after the car has rested 0.7 s),
`/move?dir=…&ms=…&speed=…` (drive for a while with soft start, then stop; ends early with
`blocked: true` when the UNO reports a bump), `/turn?dir=left&deg=90` (turn by the gyro, UNO command
`N:120`, answers with the measured angle), `photo=1` on both (link to a sharp photo under `/shots/`),
`/scan?n=8` (photos all around), `/drive?s=4` (drive slowly, a photo every second on the way), `/car`
(geometry from config `car`), `/led?mode=off|status` / `/led?color=ff8000` / `/led?brightness=10`, `/stop` and, with config `servo`, `/look?angle=…`. They connect by
themselves and retry for 10 s (camera board restarting after a brownout); answers carry the gyro
heading (`heading_deg`, also in `/status`). Documentation for the agent: [API.md](API.md), also served at `/` of the backend.

More for agents (Pillow does the image work):

- `grid=1` on any photo (`overlay.py`): degree scale along the top, pixel scales along the edges.
- `/approach?shot=…&box=…` (`tracker.py`): template matching on 160/320 px grey pictures, stop-and-go
  (turn towards the thing, step closer, sharp photo, find it again), a thing may reach out of the picture.
- `cm=`, `/pose`, `/goto`, `/home` (`odometry.py`): a distance model fitted to the measured moves of config
  `distance` (soft start 1 PWM step per 4 ms, v = k·(pwm − p0), coast; battery scales k), dead reckoning with
  the gyro heading. Reset when the UNO restarts (`{ready}`: heading back to 0).
- stuck detection (`stuck.py`, config `stuck_change`).
- `/mcp` (`mcp_server.py`): the same calls as MCP tools, Streamable HTTP with plain JSON answers, written by
  hand (no SDK); tools call the routes in-process and attach the photos as images.

#### distance calibration

On the floor the car will drive on, battery charged (note `battery_v` from `/api/status`): for speeds
70, 100 and 150, drive `/api/move?dir=forward&speed=<v>&ms=1000` and `…&ms=2000` and measure how far
the front moved (cm). Put the six results into the config, e.g.

```json
"distance": {"battery_v": 7.8, "measured": [[70, 1000, 9], [70, 2000, 19], [100, 1000, 15],
                                           [100, 2000, 33], [150, 1000, 28], [150, 2000, 60]]}
```

and deploy. `/api/car` shows the fitted model (`p0`: the speed from which it moves, `fit_error_cm`).

### safety

The car keeps executing the last driving command until it gets another one. It is stopped
when:

- the page sends stop: joystick released or cancelled, arrow keys released, window loses
  focus, tab hidden, page closed
- the server's dead-man switch fires: no ping from the client that sent the last driving
  command for `deadman_ms` (closed laptop, lost Wi-Fi, crashed page). A driving command
  sent without `client` (e.g. with curl) is stopped after `deadman_ms` as well.
- the server goes away: the ESP32 stops the car after 3 s without heartbeats
- the ESP32 hangs, reboots or loses power (brownout): the UNO stops after 2 s without a
  message from it. Our ESP32 firmware passes the heartbeats on to the UNO, and our UNO
  firmware (`main/`, "link watchdog") answers each with the battery voltage `{V_7.62}`.
  The watchdog is armed by the first heartbeat and disarmed by `{"N":100}`, so an UNO
  with this firmware still works with the original ESP32 firmware.

The UNO firmware also ramps up itself and pauses before reversing (`main/README.md`), so
clients that send full speed at once (curl, other apps) do not cause current peaks either.

## tests

`tests/fakecar.py` plays the car: the ESP32's TCP relay (heartbeats, `{H_ok}` replies,
stop after 3 missed heartbeats) and its camera (MJPEG in the firmware's format, `/control`).
The backend and browser tests check what actually reaches it:

```bash
pixi run test-motion    # motion.js with a fake clock: ramps, reversal pause, no repeats
pixi run test-backend   # API: ordering, dead-man switch, no replay, message splitting, stream,
                        # car/camera offline, car that never answers
pixi run test-ui        # headless Chrome (google-chrome-stable, or CHROME=...): keys, joystick,
                        # ramps, reversal, touch cancel, blur, blocked pings, frozen tab,
                        # closed tab, detail page
```

Logs and config of the last run are in `tests/.work/` (git-ignored). `test-ui` runs its own
backend and dev server on 18888/18000 (`API_PORT`/`DEV_PORT` of `client/build/dev.js`), so it
works next to a running `back`/`front`; it also needs 9333, 18100, 18180 and 18181.

## deployment (pepi)

One container per car on pepi (rootless Docker of the `petres-apps` account, `~/docker/robot-car`),
same image (`Dockerfile`: page build + backend; `server/wsgi.py` serves the page at `/` and the
backend under `/api`, like the dev setup):

| car | container | port | URL |
|---|---|---|---|
| car 1, esp32-rc1 (.51) | `rc1` | 127.0.0.1:8781 | https://rc1.dach.abteil.org |
| car 2, esp32-rc2 (.52) | `rc2` | 127.0.0.1:8782 | https://rc2.dach.abteil.org |

```bash
bin/deploy-pepi.sh   # rsync web/ to apps.pepi:docker/robot-car, build, restart both containers
```

Configs per car: `deploy/rc1.json`, `deploy/rc2.json`; compose file `deploy/compose.yml`; logs in the
volumes `robot-car_logs-rc1/-rc2`. Caddy site (`deploy/caddy`, on pepi in
`/etc/caddy/sites-available/robot-car`): home network and VPN without login, otherwise basic auth.
The agent API is at `https://rcN.dach.abteil.org/api/` (docs at that address).

The ESP32 serves one TCP client at a time: while pepi's backend is connected to a car, a dev
backend on the laptop cannot drive it (disconnect one of them first).
