# Robot car API

A small robot car with a camera, driven over HTTP. All calls are plain GET requests
(POST works too) and answer JSON, except `/photo` and `/shots/…`, which answer a JPEG.

Base URL: the backend itself, `http://127.0.0.1:8888` while developing on milo (`pixi run back`),
or `<page>/api` behind the web page's proxy (e.g. `http://localhost:8000/api`). This page is `GET /`.

The car connects on the first call; nothing to set up. When the car's camera board restarts (a
weak battery or a current peak can do that), calls wait up to 10 s for it to come back.

## Calls

| call | what it does |
|---|---|
| `GET /photo?res=medium` | a picture taken just now (JPEG), from the camera at the front of the car; right after a move it waits until the car has rested for 0.7 s, so the picture is sharp. `res`: see below |
| `GET /move?dir=forward&ms=500&speed=100` | drive, then stop. Answers when the car has stopped. |
| `GET /turn?dir=left&deg=90` | turn on the spot by an angle, measured by the car's gyro. Answers when done. |
| `GET /scan?n=8` | look around: `n` photos (2 to 12), turning right by 360/`n` degrees between them |
| `GET /shots/12.jpg` | a photo taken by `/move`, `/turn` (with `photo=1`) or `/scan`; the last 40 are kept |
| `GET /stop` | stop at once (also ends a running `/move`, `/turn` or `/scan`) |
| `GET /look?angle=90` | only on a car with a camera servo (otherwise 404): turn the camera, 90 = straight ahead, 0 and 180 = the two sides |
| `GET /status` | connection state, `battery_v` (battery voltage), `heading_deg` (gyro heading, see below) |

`/move` parameters:

- `dir`: `forward`, `backward`, `left`, `right` (turn on the spot), `forward-left`,
  `forward-right`, `backward-left`, `backward-right` (curves)
- `ms`: how long to drive, 50 to 3000 milliseconds (default 500). Longer values are cut to 3000.
- `speed`: 0 to 250 (default 100). Below about 50 the car may not move at all. Turns on the
  spot run at 60 % of it. The car starts softly, reaching full speed after up to 1 s.

- `photo=1`: take a sharp photo once the car has stopped; the answer links it as `photo`
- `res`: resolution of that photo, see below

Answer: `{"valid": true, "dir": "forward", "ms": 503, "speed": 100, "interrupted": false, "blocked": false,
"heading_deg": 87}` (with `photo=1` also `"photo": "/shots/12.jpg"`, relative to the base URL).

`blocked: true`: the car ran into something and stopped by itself: driving straight, the obstacle
twisted it off course and held it there. Back off or turn before driving on. A head-on hit on a
flat wall does not twist the car and is usually **not** noticed, so check the photo: a wall filling
the picture, or a picture that did not change after a move, means the car is stuck.

`res` (for `/photo`, and for `/move`, `/turn`, `/scan` photos):

- `low`: 640 × 480, the smallest file; enough to see where walls and doorways are
- `medium` (default): 800 × 600, the live stream's own picture, the quickest
- `high`: 1600 × 1200, much more detail (small or distant things, text); takes about 1–2 s longer,
  because the camera switches its mode and lets the exposure settle first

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

Errors answer `{"valid": false, "error": "..."}` with status 400 (bad parameter), 404 (photo no
longer kept), 409 (a move is already running) or 503 (car or camera not reachable, or the connection
was lost during a move: the car has stopped, try again).

## How far does it go?

Turns with `/turn` are measured (see above). Nothing measures distance (there is no working
distance sensor): how far a `/move` goes depends on the floor and the battery and has not been
calibrated yet. Move in small steps and take a photo after each to see what changed.

## Example

```bash
curl -s 'http://127.0.0.1:8888/photo' -o photo.jpg       # look
curl -s 'http://127.0.0.1:8888/turn?dir=left&deg=45'      # turn 45 degrees left
curl -s 'http://127.0.0.1:8888/move?dir=forward&ms=800&speed=120&photo=1'
curl -s 'http://127.0.0.1:8888/shots/1.jpg' -o photo.jpg  # the photo taken after the move
curl -s 'http://127.0.0.1:8888/scan?n=8'                  # look around
```

## Safety

- Every move ends with a stop, and is at most 3 s long; a turn gives up after 2 s + 40 ms per degree.
- The car stops by itself when it bumps into something (`blocked`).
- If this server or the connection to the car goes away mid-move, the car stops on its own
  within a few seconds.
- The web page can drive at the same time; the last command wins. Do not run two agents on one car.
