# Robot car API

A small robot car with a camera, driven over HTTP. All calls are plain GET requests
(POST works too) and answer JSON, except `/photo`, which answers a JPEG.

Base URL: the backend itself, `http://127.0.0.1:8888` while developing on milo (`pixi run back`),
or `<page>/api` behind the web page's proxy (e.g. `http://localhost:8000/api`). This page is `GET /`.

The car connects on the first call; nothing to set up.

## Calls

| call | what it does |
|---|---|
| `GET /photo` | a picture taken just now (JPEG), from the camera at the front of the car |
| `GET /move?dir=forward&ms=500&speed=100` | drive, then stop. Answers when the car has stopped. |
| `GET /stop` | stop at once (also ends a running `/move`) |
| `GET /look?angle=90` | only on a car with a camera servo (otherwise 404): turn the camera, 90 = straight ahead, 0 and 180 = the two sides |
| `GET /status` | connection state, `battery_v` (battery voltage, when the car reports it) |

`/move` parameters:

- `dir`: `forward`, `backward`, `left`, `right` (turn on the spot), `forward-left`,
  `forward-right`, `backward-left`, `backward-right` (curves)
- `ms`: how long to drive, 50 to 3000 milliseconds (default 500). Longer values are cut to 3000.
- `speed`: 0 to 250 (default 100). Below about 50 the car may not move at all. Turns on the
  spot run at 60 % of it. The car starts softly, reaching full speed after up to 1 s.

Answer: `{"valid": true, "dir": "forward", "ms": 503, "speed": 100, "interrupted": false}`

Errors answer `{"valid": false, "error": "..."}` with status 400 (bad parameter), 409 (a move
is already running) or 503 (car or camera not reachable).

## How far does it go?

Nothing measures distance or angle (there is no working distance sensor), and how far a
move goes depends on the floor and the battery; it has not been calibrated yet.
Move in small steps and take a photo after each to see what changed.

## Example

```bash
curl -s 'http://127.0.0.1:8888/photo' -o photo.jpg       # look
curl -s 'http://127.0.0.1:8888/move?dir=left&ms=300'      # turn a little
curl -s 'http://127.0.0.1:8888/move?dir=forward&ms=800&speed=120'
curl -s 'http://127.0.0.1:8888/photo' -o photo.jpg        # look again
```

## Safety

- Every move ends with a stop, and is at most 3 s long.
- If this server or the connection to the car goes away mid-move, the car stops on its own
  within a few seconds.
- The web page can drive at the same time; the last command wins. Do not run two agents on one car.
