# Robot car API

A small robot car with a camera, driven over HTTP. All calls are plain GET requests
(POST works too) and answer JSON, except `/photo` and `/shots/…`, which answer a JPEG.

Base URL: the backend itself, `http://127.0.0.1:8888` while developing on milo (`pixi run back`),
or `<page>/api` behind the web page's proxy (e.g. `http://localhost:8000/api`). This page is `GET /`.

The car connects on the first call; nothing to set up. When the car's camera board restarts (a
weak battery or a current peak can do that), calls wait up to 10 s for it to come back.

The same calls are also MCP tools (see "MCP" below): an agent that speaks MCP gets the photos
right in the answers.

## Calls

| call | what it does |
|---|---|
| `GET /photo?res=medium&grid=1` | a picture taken just now (JPEG), from the camera at the front of the car; right after a move it waits until the car has rested for 0.7 s, so the picture is sharp. `res`, `grid`: see below. It is also kept: the header `X-Shot` names it (for `/approach`) |
| `GET /move?dir=forward&ms=500&speed=100` | drive, then stop. Answers when the car has stopped. |
| `GET /turn?dir=left&deg=90` | turn on the spot by an angle, measured by the car's gyro. Answers when done. |
| `GET /scan?n=8` | look around: `n` photos (2 to 12), turning right by 360/`n` degrees between them, and on to the start direction after the last (it ends facing the way it started; `heading_deg` in the answer) |
| `GET /drive?dir=forward&s=4&every=1` | drive slowly for `s` seconds (or `cm` far, with the distance calibration), taking a photo every `every` seconds on the way; the way to explore. `on_hit=deflect`: after a hit back off, sidestep away from it, face the old heading and drive on; `hits` in the answer |
| `GET /measure?shot=/shots/12.jpg&x=410&y=330` | where a point of a photo is, from the camera geometry: `bearing_deg`, `distance_cm` (from `foot_y`, the row where the thing stands on the floor, default `y`; or from `x2` + `width_cm`, its real width), `side_cm` (right of the car's middle), `height_cm` above the floor, `outside_track_cm` (negative: inside the car's track), `in_the_way`; also `width_cm` with `x2` |
| `GET /approach?shot=/shots/12.jpg&box=410,220,470,300` | drive up to a thing marked in a photo: turns towards it and steps closer, following it from photo to photo |
| `GET /goto?x_cm=50&y_cm=120` | drive to a position (cm from the start), by dead reckoning; needs the distance calibration |
| `GET /home` | drive back to the start (`face=1`: and turn the way it faced there) |
| `GET /pose` | the estimated position; `reset=1` makes the current place the start |
| `GET /car` | the car's size and camera geometry, also listed under "This car" at the end of this page |
| `GET /led?mode=off` | the RGB LED on top of the car: `mode=off` (the default) or `status` (violet / blue: shows standby and driving), or a colour `color=ff8000`; `brightness=1..255` (default 10, also for the red low-battery flash). It does not light the way: it points up |
| `GET /shots/12.jpg` | a photo taken by `/photo`, `/move`, `/turn`, `/goto` (with `photo=1`), `/scan`, `/drive`, `/approach`; the last 40 are kept |
| `GET /stop` | stop at once (also ends a running `/move`, `/turn` or `/scan`) |
| `GET /look?angle=90` | only on a car with a camera servo (otherwise 404): turn the camera, 90 = straight ahead, 0 and 180 = the two sides |
| `GET /camera?quality=8` | the camera's picture settings; give some to change them until the server restarts: `quality` (JPEG, 4..63, lower = better and bigger, 10 by default), `brightness`, `contrast`, `saturation`, `sharpness`, `ae_level` (exposure) −2..2, `gainceiling` 0..6 and `aec2` 0/1 (dark rooms). Without values: the current ones |
| `GET /range` | only on a car with the ultrasonic distance sensor: `range_cm`, the distance straight ahead (0: nothing within about 4 m) |
| `GET /status` | connection state, `battery_v` (battery voltage), `heading_deg` (gyro heading, see below), `range_cm` (distance sensor; -1: none, null: older firmware) |

`/move` parameters:

- `dir`: `forward`, `backward`, `left`, `right` (turn on the spot), `forward-left`,
  `forward-right`, `backward-left`, `backward-right` (curves)
- `cm`: how far to drive (instead of `ms`); only with the distance calibration (see "This car"),
  default speed 80 below 15 cm, else 100. Refused if it would take longer than 3 s.
- `ms`: how long to drive, 50 to 3000 milliseconds (default 500). Longer values are cut to 3000.
- `speed`: 0 to 250 (default 100). Very low speeds do not move the car (with the calibration, "This car"
  says from which speed it moves). Turns on the spot run at 60 % of it. The car starts softly, reaching full speed after up to 1 s.

- `photo=1`: take a sharp photo once the car has stopped; the answer links it as `photo`
- `res`, `grid`: resolution of that photo and scales on it, see below

Answer: `{"valid": true, "dir": "forward", "ms": 503, "speed": 100, "interrupted": false, "blocked": false,
"stuck": false, "heading_deg": 87}` (with `photo=1` also `"photo": "/shots/12.jpg"`, relative to the base URL;
with the distance calibration also `"cm": 18.5` (estimated distance driven, negative backwards) and
`"pose": {"x_cm": 12, "y_cm": 40, "error_cm": 6}`, see "Position").

`blocked: true`: the car stopped by itself; `blocked_by` says why: `push` (driving straight, an obstacle
twisted it off course and held it there), `impact` (a jolt) or `range` (a car with the distance sensor:
something closer ahead than its stop distance, config `uno.range_stop_cm`; it stopped before touching it).
Back off or turn before driving on. A car with the distance sensor adds `range_cm` (distance straight ahead
after the stop) to the answers of `/move`, `/turn`, `/drive`, `/goto` and `/home`.

`stuck: true`: the car stopped because its camera picture hardly changed for over a second although it
was driving, typically pushing head-on against a wall or furniture (which does not twist it, so it is
not `blocked`). It needs about 2.5 s of driving to notice, so short moves never say `stuck`. A picture
that is dark or shows a plain wall can look unchanged too: then back off a little or turn and look.
Also check the photos yourself: a wall filling the picture, or a picture that did not change after a
move, means the car is stuck.

`res` (for `/photo`, and for `/move`, `/turn`, `/scan` photos):

- `low`: 640 × 480, the smallest file; enough to see where walls and doorways are
- `medium` (default): 800 × 600, the live stream's own picture, the quickest
- `high`: 1600 × 1200, much more detail (small or distant things, text); takes about 1–2 s longer,
  because the camera switches its mode and lets the exposure settle first

`grid=1` (for every photo): scales drawn on the photo: along the top edge the angle from straight
ahead (−30° … +30°; turn by the angle read there to face a thing, + is right), a dashed line down the
middle, and pixel positions along the bottom and left edges (to give a box for `/approach`). With the
car's size in the config also the floor in cyan: the horizon (dashed), the car's track (two lines where its
sides pass when it drives straight on) and floor distances in cm along the right edge (where a thing stands
on the floor; good to about 50 cm with a camera 2.5 cm high), and in pink the car's outline (its width and height) standing 20, 50 and
100 cm ahead: what reaches into an outline would hit the car there. See "This car".

`/turn` parameters:

- `dir`: `left` (counter-clockwise, seen from above) or `right`
- `deg`: 1 to 360 (default 90)
- `speed`: as for `/move` (default 150); a turn on the spot runs at 60 % of it
- `photo=1`: as for `/move`

Answer: `{"valid": true, "dir": "left", "deg": 90, "turned": 88, "speed": 90, "ms": 1210, "interrupted": false,
"blocked": false, "heading_deg": 359}`.
`turned` is the angle the gyro measured after the car came to rest; it is usually within a few
degrees of `deg` (the car learns how far it coasts after braking and remembers it). Much less than
asked means the car got stuck (it gives up when it stops rotating). After `/stop` it is the angle
turned until then (`interrupted: true`). 503 if the car has no working gyro: then use `/move` with `left`/`right`.

`heading_deg` (in `/move`, `/turn`, `/scan` and `/status`): the direction the car faces, in degrees
clockwise from where it pointed when it was switched on (0 to 359). It drifts by a few degrees over
minutes, so use it to compare directions within one session, not as a compass. `null` without a
working gyro.

`/scan` parameters: `n` (default 8), `speed` (as for `/turn`), `res` (for all its photos). It takes a photo, turns, takes the next,
and ends after the last photo, about 360 - 360/`n` degrees further right (one more `/turn` of 360/`n`
brings it back to the start). Each turn aims at the next multiple of 360/`n` from the start, so small
errors do not add up. With 8 photos it takes about 20 s.

Answer: `{"valid": true, "n": 4, "photos": [{"turned_deg": 0, "heading_deg": 12, "url": "/shots/20.jpg"},
{"turned_deg": 89, "heading_deg": 101, "url": "/shots/21.jpg"}, ...], "interrupted": false, "blocked": false}`

`/drive` parameters:

- `dir`: `forward` (default), `backward`, or a curve: `forward-left`, `forward-right`, `backward-left`,
  `backward-right` (no turning on the spot: use `/turn`)
- `s`: how long to drive, 0.5 to 10 seconds (default 4)
- `every`: seconds between photos while driving, 0.5 to 5 (default 1)
- `speed`: as for `/move`, default 80 (slow)
- `res`: resolution of all its photos, as above; `low` is plenty for finding the way

It takes a sharp photo before starting, the newest camera frame every `every` seconds while driving,
and a sharp photo once the car has stopped and rested. Driving straight, the car holds its heading by
the gyro. The photos taken while driving can be blurred, especially in dim light; the last one is
always sharp. It stops early on `/stop`, when `blocked` or when `stuck` (see `/move`).

Answer: `{"valid": true, "dir": "forward", "ms": 4012, "speed": 80, "interrupted": false, "blocked": false,
"stuck": false, "heading_deg": 91, "photos": [{"t": 0.0, "moving": false, "heading_deg": 90, "url": "/shots/30.jpg"},
{"t": 1.0, "moving": true, "heading_deg": 90, "change": null, "url": "/shots/31.jpg"}, ...,
{"t": 4.8, "moving": false, ...}]}` (`t`: seconds since the start; `change`: how much the picture changed
in the last second, 0..255, `null` in the first 1.2 s; below 2 counts as stuck).

`/approach` parameters:

- `shot`: the photo the thing is marked in, e.g. `/shots/12.jpg`; it must be taken at rest and the car
  must not have moved since (`/photo`, `photo=1` of a move, the last photo of `/drive`)
- `box`: `x1,y1,x2,y2` around the thing, in pixels of that photo (the `grid` scales help)
- `width`: stop when the thing fills this share of the picture width (default 0.35), or
- `size_cm` + `cm`: how wide the thing really is, and stop this many cm before it
- `speed` (default 80), `grid` (for the last photo)

It turns towards the thing when it is more than 4° off centre, otherwise steps closer (by distance with
`size_cm` and the calibration, else by its size in the picture), takes a photo after each step and finds the
thing again (it may reach out of the picture, at least half of it must stay in). Ends with `reason`:
`reached`, `too_close` (it reaches below the picture or fills it), `lost` (not found again: look and mark
it anew), `stuck` (the picture did not change on a step: pushing against something), `not_closer` (the
box did not grow although the car drove closer: by a quarter with `size_cm`, else over 1 m; it follows
something else, e.g. a plain wall or door: look and mark it anew, preferably with some detail in the box), `blocked`, `interrupted` (`/stop`),
`timeout` (90 s) or `max_steps` (25). It drives straight at the thing and does not steer around
obstacles: check the way in the photo first (chair and table legs!).

Answer: `{"valid": true, "reached": true, "reason": "reached", "box": [300, 120, 520, 330], "photo":
"/shots/31.jpg", "steps": [{"turned": 15, "box": [...]}, {"ms": 900, "cm": 12.1, "box": [...]}, ...],
"distance_cm": 61, "heading_deg": 104, "pose": {...}}` (`box`: where it is in the last photo, which shows
it framed; `distance_cm` with `size_cm`).

Errors answer `{"valid": false, "error": "..."}` with status 400 (bad parameter), 404 (photo no
longer kept), 409 (a move is already running) or 503 (car or camera not reachable, or the connection
was lost during a move: the car has stopped, try again).

## How far does it go?

Turns with `/turn` are measured by the gyro. Distances are estimated: nothing measures them (no
distance sensor, no wheel sensors). With the distance calibration (listed under "This car" at the end),
the server knows how far the car goes at a speed in a given time, so `/move?cm=` works and answers say
how far the car went (`cm`). The estimate is off on another floor, with a weak battery, and when the car
pushes against something. Without the calibration: judge distances from the photos (see "This car").

## Position: `/pose`, `/goto`, `/home`

With the distance calibration the server keeps an estimated position: `x_cm`, `y_cm` from the start,
`y` along heading 0 (where the car faced when it was switched on), `x` to the right of it. Each move adds
its estimated distance in the direction of the gyro heading. `error_cm` is a rough guess of how far off it
may be: 10 % of the distance driven, plus 15 cm for each move that ended `blocked` or `stuck`. A restart of
the car's controller sets heading and position back to 0 (`pose.note` says so, once, in the next answer).

- `GET /pose` → `{"valid": true, "calibrated": true, "pose": {"x_cm": 12, "y_cm": 40, "error_cm": 6,
  "start_heading_deg": 69}, "heading_deg": 87}`; `reset=1` makes the current place and direction the start
  (the heading stays the gyro's; `start_heading_deg` is where the car faced at the start).
- `GET /goto?x_cm=…&y_cm=…` turns towards the point and drives there (stops early when `blocked` or
  `stuck`), optionally `heading_deg=` to face at the end, `speed` (default 100), `photo=1`, `res`, `grid`.
  Answer: `{"valid": true, "reached": true, "reason": "reached", "remaining_cm": 2, "legs": [{"turned": -41},
  {"cm": 57.6}], "pose": {...}, "heading_deg": 90}`.
- `GET /home`: `/goto` to 0, 0; with `face=1` it then also turns to the direction the car had at the start
  (`start_heading_deg`).

Use it to come back to places, not for precision: after a few metres it is off by tens of cm. Check with
photos when it matters.

## Steering tips

- **Explore with `/drive`**: drive slowly (speed 70–100) for 3–5 s with a photo every second, look at
  the photos, then decide. That covers ground much faster than a photo after every short `/move`.
- **Measure instead of guessing**: `/measure` with a photo point gives distance, side and height (e.g.
  the underside of a chair rail: will the car fit under it?). The car needs about 8 cm beside its track.
- **Hits**: answers say which side hit (`hit` / `hits`: `side`, `twist_deg`, from the gyro). Back off and
  turn away from that side; `/drive?on_hit=deflect` does that by itself (up to 3 times per drive).
- **Never drive farther than the floor is free**: before each leg find the first thing standing in the
  track (between the cyan lines: chair and table legs, cables), read its distance off the cm scale where it
  touches the floor (beyond about 50 cm: from its size), and drive with `cm=` to stop well before it. On a
  glossy floor a thing's mirror image continues below it: its foot is where thing and mirror image meet, not
  the bottom of the reflection (that reads much too near). Without a distance sensor `/drive` does not stop
  for things in the way; it only notices a hit afterwards, if at all.
- **Distance sensor** (if the car has one: `range_cm` in `/status`): it measures straight ahead in a narrow
  cone (about ±15°) from its own height, and forward driving stops by itself before things closer than the
  stop distance (`blocked_by: range`). Use `range_cm` to check the camera's distance estimates and walls ahead;
  it misses thin chair legs, things lower than the sensor, soft fabric and surfaces at a slant (the echo
  goes away: reads too far or 0). Things beside the track still need the photo.
- **Use `grid=1`** on photos: read the angle of a thing off the top scale and `/turn` by it (far things; the car
  turns about its middle, behind the camera, so for things close by take `turn_deg` from `/measure`). Anything
  on the floor between the cyan track lines is in the way; the right edge says how far (cm).
- **Mind the width**: the car's sides are outside the picture for the first few cm; a wall at the edge
  of the picture low down already touches it. Keep things outside the track lines.
- **Drive to things with `/approach`**: mark the thing with a box in a photo; the server turns and steps
  towards it by itself, much faster than turn, move, photo by hand. When it says `lost`, look and mark it
  again.
- **Aim with `/turn`**: to drive to something by hand, turn toward it first (angle from the scale, or
  pixel column → angle, see "This car"), then drive straight. Check again with a photo after each leg.
- **Come back with `/goto` and `/home`** (with the distance calibration): note `pose` where something is.
- **Use `heading_deg`** to keep or come back to a direction: note it when you see something, and
  `/turn` by the difference later. Left is counter-clockwise, so turning left makes it smaller.
- **Use `/scan` only when lost**: it takes 20 s for 8 photos.
- **Near obstacles go slowly and briefly**: the camera sees nothing closer than a few cm, and a
  head-on hit is noticed only after a while (`stuck`, not `blocked`). If two photos in a row look the
  same although the car drove, it is stuck: back off.
- **Dark rooms**: photos get noisy and things show mainly by bright colours or lights. Stay at
  `medium` (the default): `low` comes out about 3 times darker in dim light (measured on rc1), `high`
  darker too. The foot of a thing (where it touches the floor) often vanishes in the dark: then judge
  its distance by its size.
- **Errors**: a 503 during a move usually means the camera board restarted (the battery sagged when
  the motors started); the car has stopped. Wait a few seconds and repeat. `battery_v` in `/status`
  below about 7 V makes that more likely, and the car slower.
- **Gaps**: the car needs its width plus a few cm (see "This car"); a gap of p pixels at a distance d
  cm is about p × d / F cm wide.

## Example

```bash
curl -s 'http://127.0.0.1:8888/photo' -o photo.jpg       # look
curl -s 'http://127.0.0.1:8888/turn?dir=left&deg=45'      # turn 45 degrees left
curl -s 'http://127.0.0.1:8888/move?dir=forward&ms=800&speed=120&photo=1'
curl -s 'http://127.0.0.1:8888/shots/1.jpg' -o photo.jpg  # the photo taken after the move
curl -s 'http://127.0.0.1:8888/scan?n=8'                  # look around
curl -s 'http://127.0.0.1:8888/drive?s=4'                # drive slowly 4 s, a photo every second
curl -sD- 'http://127.0.0.1:8888/photo?grid=1' -o p.jpg   # photo with scales; X-Shot: /shots/7.jpg
curl -s 'http://127.0.0.1:8888/approach?shot=/shots/7.jpg&box=410,220,470,300'  # drive up to it
curl -s 'http://127.0.0.1:8888/home'                      # back to the start (distance calibration)
```

## MCP

`POST /mcp` speaks the Model Context Protocol (Streamable HTTP, plain JSON answers, no sessions). Tools:
`look`, `drive`, `move`, `turn`, `scan`, `approach`, `goto`, `home`, `pose`, `status`, `stop`, `led` (and
`pan_camera` with a camera servo), with the parameters above. Photos come inline as images, with the
scales unless `grid` is false; the server's instructions carry the steering tips and "This car". In
Claude Code:

```bash
claude mcp add --transport http rc1 https://rc1.dach.abteil.org/api/mcp
```

## Safety

- Every move ends with a stop, and is at most 3 s long (`/drive` and each leg of `/goto`: 10 s); a turn gives up
  after 2 s + 40 ms per degree; `/approach` ends after 90 s.
- The car stops by itself when it bumps into something (`blocked`), and a car with the distance sensor before
  something close ahead (`blocked_by: range`).
- If this server or the connection to the car goes away mid-move, the car stops on its own
  within a few seconds.
- The web page can drive at the same time; the last command wins. Do not run two agents on one car.
