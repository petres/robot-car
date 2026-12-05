"""Simple API for scripts and LLM agents: plain GET requests, documented in ../API.md (served at /).

/photo   sharp camera picture (JPEG) taken after the car has come to rest; res=low|medium|high
/move    drive in one direction for a given time, then stop (soft start, blocks until done)
/turn    turn on the spot by an angle, measured by the car's gyro (blocks until done)
/scan    look around: n photos, turning 360/n degrees between them
/shots/<id>.jpg  photos taken by /move, /turn (photo=1) and /scan
/stop    stop at once (also ends a running /move, /turn or /scan)
/look    turn the camera servo (only with config "servo": true)
"""
import io
import itertools
import json
from collections import OrderedDict
import logging
import os
import threading
import time

from flask import Response, jsonify, request, send_file

logger = logging.getLogger('api')

DOC_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'API.md')

# firmware rocker directions (N:102 D1)
DIRECTIONS = {
    'forward': 1,
    'backward': 2,
    'left': 3,            # turn on the spot
    'right': 4,
    'forward-left': 5,
    'backward-left': 6,
    'forward-right': 7,
    'backward-right': 8,
}
ROCKER_STOP = 9
SPINS = ('left', 'right')

DEFAULT_MS, MIN_MS, MAX_MS = 500, 50, 3000
DEFAULT_SPEED, MAX_SPEED = 100, 250
SPIN_FACTOR = 0.6   # turning on the spot at this share of the speed (as the web page does)
RAMP_STEP = 20      # soft start: speed + 20 per TICK, like the web page (current peaks brown out the camera)
TICK = 0.08         # s
CLIENT = 'simple-api'
DEFAULT_TURN_DEG, MAX_TURN_DEG = 90, 360
DEFAULT_TURN_SPEED = 150  # x SPIN_FACTOR = 90 on the motors
TURN_COMMAND = 120        # UNO firmware: D1 3 left / 4 right, D2 degrees, D3 speed; answers {H_<degrees turned>}
BLOCKED = '{blocked}'     # UNO firmware: stopped by itself (pushing against something, or a jolt if switched on)
STOPPED_TURN_S = 0.5      # a turn ended by /stop answers with the angle so far: wait this long for it
SETTLE_S = 0.7            # after a stop the car rocks and the picture is blurred this long
RECONNECT_S = 10          # a brownout restarts the camera board (car link + camera); it is back after a few s
MAX_SHOTS = 40            # photos kept for /shots
DEFAULT_SCAN, MIN_SCAN, MAX_SCAN = 8, 2, 12
# photo resolutions (res=...) -> camera frame size (camera.FRAMESIZES); None: the stream's own (800x600)
RESOLUTIONS = {'low': 10, 'medium': None, 'high': 15}  # 640x480, 800x600, 1600x1200


class Failed(Exception):
    def __init__(self, message, status=400, **data):
        super().__init__(message)
        self.status = status
        self.data = data


def int_arg(name, default, low, high):
    raw = request.args.get(name)
    if raw is None or raw == '':
        return default
    try:
        value = int(float(raw))
    except ValueError:
        raise Failed(f'{name} must be a number, got {raw!r}')
    return max(low, min(high, value))


def resolution():
    """Camera frame size for the request's res= (default medium: the stream's own, no switching)."""
    res = request.args.get('res', 'medium').strip().lower() or 'medium'
    if res not in RESOLUTIONS:
        raise Failed(f'res must be one of {", ".join(RESOLUTIONS)}, got {res!r}')
    return RESOLUTIONS[res]


def flag(name):
    return request.args.get(name, '').strip().lower() in ('1', 'true', 'yes', 'on')


def register(app, robot, camera, servo=False):
    move_lock = threading.Lock()
    interrupt = threading.Event()
    seq = itertools.count(1)
    turn_ids = itertools.count(1)
    shots = OrderedDict()  # id -> JPEG
    shot_ids = itertools.count(1)
    shots_lock = threading.Lock()

    def send(command):
        robot.send(json.dumps(command, separators=(',', ':')), client=CLIENT, seq=next(seq))

    def stop_driving():
        try:
            send({'N': 102, 'D1': ROCKER_STOP, 'D2': 0})
        except (ConnectionError, ValueError):
            pass  # disconnected: the ESP32 / UNO stop on their own

    def retrying(what, working, connect):
        """Connect unless working(); retry for RECONNECT_S: after a brownout the camera board needs a few
        seconds. connect() raises or returns whether it worked."""
        if working():
            return
        deadline = time.monotonic() + RECONNECT_S
        while True:
            error = None
            try:
                if connect():
                    return
            except Exception as e:
                error = e
            if time.monotonic() >= deadline:
                raise Failed(f'{what} not reachable: {error or "no answer"}', 503)
            logger.info('simple api: %s not reachable yet (%s), retrying', what, error)
            time.sleep(1)

    def ensure_robot():
        def connect():
            robot.connect()
            return robot.is_connected()
        retrying('car', robot.is_alive, connect)

    def ensure_camera():
        def connect():
            camera.connect()
            return True
        retrying('camera', camera.is_streaming, connect)

    def lost(e):
        return Failed(f'car connection lost: {e}. The camera board probably restarted (weak battery or a current '
                      'peak); the car has stopped. Try again.', 503)

    def settled_frame(framesize=None):
        """A frame taken after the car has come to rest and after this call: sharp, and not from before a move.
        framesize: another camera frame size for this photo (RESOLUTIONS), None: the stream's own."""
        for attempt in range(2):
            ensure_camera()
            wait = robot.stopped_at + SETTLE_S - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                with camera.framesize(framesize or camera.stream_framesize):
                    frame = camera.next_frame()
            except ConnectionError as e:
                raise Failed(f'camera did not switch the resolution: {e}', 503)
            if frame is not None and camera.is_streaming():
                return frame
            logger.info('simple api: camera stopped sending pictures, reconnecting')
        raise Failed('camera stopped sending pictures', 503)

    def store(frame):
        with shots_lock:
            shot_id = next(shot_ids)
            shots[shot_id] = frame
            while len(shots) > MAX_SHOTS:
                shots.popitem(last=False)
        return f'{request.script_root}/shots/{shot_id}.jpg'

    def received_since(since):
        for _ in range(3):  # the receive thread may append while we copy
            try:
                return [m for m in tuple(robot.received) if m['time'] >= since]
            except RuntimeError:
                continue
        return []

    def blocked_since(since):
        return any(m['message'] == BLOCKED for m in received_since(since))

    def reply_to(tag, since):
        """Value of the car's answer {<tag>_<value>}, or None."""
        prefix = '{' + tag + '_'
        for m in reversed(received_since(since)):
            if m['message'].startswith(prefix):
                return m['message'][len(prefix):-1]
        return None

    def heading():
        try:
            return robot.fresh_heading()
        except Exception:
            return None

    def after_move(result, photo, framesize=None):
        """Heading (and a sharp photo) once the car stands still."""
        if photo:
            result['photo'] = store(settled_frame(framesize))
        result['heading_deg'] = heading()
        return result

    @app.errorhandler(Failed)
    def failed(e):
        return jsonify({'valid': False, 'error': str(e), **e.data}), e.status

    @app.route('/')
    def docs():
        with open(DOC_PATH, encoding='utf-8') as f:
            return Response(f.read(), mimetype='text/markdown')

    @app.route('/photo')
    def photo():
        response = send_file(io.BytesIO(settled_frame(resolution())), mimetype='image/jpeg', download_name='photo.jpg')
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.route('/shots/<int:shot_id>.jpg')
    def shot(shot_id):
        with shots_lock:
            frame = shots.get(shot_id)
        if frame is None:
            raise Failed(f'no photo {shot_id} (only the last {MAX_SHOTS} are kept)', 404)
        return send_file(io.BytesIO(frame), mimetype='image/jpeg', download_name=f'{shot_id}.jpg')

    def drive_for(direction, ms, target):
        """Soft start, hold, stop. Returns (interrupted, blocked)."""
        since = time.time()
        end = time.monotonic() + ms / 1000
        current = 0
        blocked = False
        try:
            while target > 0:
                now = time.monotonic()
                if now >= end or interrupt.is_set():
                    break
                if blocked_since(since):
                    blocked = True
                    break
                if current < target:
                    current = min(target, current + RAMP_STEP)
                    send({'N': 102, 'D1': DIRECTIONS[direction], 'D2': current})
                else:
                    robot.ping(CLIENT)  # keeps the dead-man switch from stopping the move
                interrupt.wait(min(TICK, end - now))
        except ConnectionError as e:
            raise lost(e)
        finally:
            stop_driving()
        return interrupt.is_set(), blocked or blocked_since(since)

    @app.route('/move', methods=['GET', 'POST'])
    def move():
        direction = request.args.get('dir', '')
        if direction not in DIRECTIONS:
            raise Failed(f'dir must be one of {", ".join(DIRECTIONS)}, got {direction!r}')
        ms = int_arg('ms', DEFAULT_MS, MIN_MS, MAX_MS)
        speed = int_arg('speed', DEFAULT_SPEED, 0, MAX_SPEED)
        framesize = resolution()
        target = round(speed * SPIN_FACTOR) if direction in SPINS else speed
        if not move_lock.acquire(blocking=False):
            raise Failed('another move is running; /stop ends it', 409)
        try:
            ensure_robot()
            interrupt.clear()
            logger.info('simple api: move %s %d ms speed %d', direction, ms, target)
            start = time.monotonic()
            interrupted, blocked = drive_for(direction, ms, target)
            result = {'valid': True, 'dir': direction, 'ms': round((time.monotonic() - start) * 1000),
                      'speed': target, 'interrupted': interrupted, 'blocked': blocked}
            if blocked:
                logger.info('simple api: move blocked')
            return jsonify(after_move(result, flag('photo'), framesize))
        finally:
            move_lock.release()

    def turn_by(direction, deg, motor):
        """Turn by the gyro. Returns (degrees turned or None, interrupted, blocked)."""
        tag = f'turn{next(turn_ids)}'  # echoed by the car; at most 15 characters
        answer = None
        since = time.time()
        try:
            logger.info('simple api: turn %s %d deg speed %d', direction, deg, motor)
            # the car gives up after 2 s + 40 ms per degree, then waits 0.3 s
            end = time.monotonic() + 3 + deg * 0.05
            send({'N': TURN_COMMAND, 'D1': DIRECTIONS[direction], 'D2': deg, 'D3': motor, 'H': tag})
            while time.monotonic() < end and not interrupt.is_set():
                answer = reply_to(tag, since)
                if answer is not None:
                    break
                robot.ping(CLIENT)  # keeps the dead-man switch from stopping the turn
                interrupt.wait(TICK)
        except ConnectionError as e:
            raise lost(e)
        finally:
            stop_driving()
        if answer is None and interrupt.is_set():  # the stop ended the turn: the car answers with the angle so far
            until = time.monotonic() + STOPPED_TURN_S
            while answer is None and time.monotonic() < until:
                time.sleep(0.05)
                answer = reply_to(tag, since)
        blocked = blocked_since(since) or answer == 'blocked'
        if answer == 'nogyro':
            raise Failed('the car has no working gyro, use /move', 503)
        if answer == 'blocked':
            return 0, interrupt.is_set(), True
        if answer is None and not interrupt.is_set():
            raise Failed('the car did not report the turn (connection trouble or older UNO firmware)', 504)
        try:
            return (int(answer) if answer is not None else None), interrupt.is_set(), blocked
        except ValueError:
            raise Failed(f'unexpected answer from the car: {answer!r}', 502)

    @app.route('/turn', methods=['GET', 'POST'])
    def turn():
        direction = request.args.get('dir', '')
        if direction not in SPINS:
            raise Failed(f'dir must be left or right, got {direction!r}')
        deg = int_arg('deg', DEFAULT_TURN_DEG, 1, MAX_TURN_DEG)
        speed = int_arg('speed', DEFAULT_TURN_SPEED, 0, MAX_SPEED)
        framesize = resolution()
        motor = max(1, round(speed * SPIN_FACTOR))
        if not move_lock.acquire(blocking=False):
            raise Failed('another move is running; /stop ends it', 409)
        try:
            ensure_robot()
            interrupt.clear()
            start = time.monotonic()
            turned, interrupted, blocked = turn_by(direction, deg, motor)
            result = {'valid': True, 'dir': direction, 'deg': deg, 'turned': turned, 'speed': motor,
                      'ms': round((time.monotonic() - start) * 1000), 'interrupted': interrupted, 'blocked': blocked}
            return jsonify(after_move(result, flag('photo'), framesize))
        finally:
            move_lock.release()

    @app.route('/scan', methods=['GET', 'POST'])
    def scan():
        n = int_arg('n', DEFAULT_SCAN, MIN_SCAN, MAX_SCAN)
        speed = int_arg('speed', DEFAULT_TURN_SPEED, 0, MAX_SPEED)
        framesize = resolution()
        motor = max(1, round(speed * SPIN_FACTOR))
        if not move_lock.acquire(blocking=False):
            raise Failed('another move is running; /stop ends it', 409)
        photos = []
        try:
            ensure_robot()
            interrupt.clear()
            logger.info('simple api: scan %d photos', n)
            start = time.monotonic()
            total, blocked = 0, False
            try:
                hold = camera.framesize(framesize or camera.stream_framesize)  # one switch for the whole scan
                hold.__enter__()
            except ConnectionError as e:
                raise Failed(f'camera did not switch the resolution: {e}', 503)
            try:
                for i in range(n):
                    photos.append({'turned_deg': total, 'heading_deg': None, 'url': store(settled_frame(framesize))})
                    photos[-1]['heading_deg'] = heading()
                    if i == n - 1 or interrupt.is_set():
                        break
                    # aim at the next multiple of 360/n, so small errors do not add up
                    turned, interrupted, blocked = turn_by('right', max(1, round((i + 1) * 360 / n) - total), motor)
                    total += turned or 0
                    if interrupted or blocked:
                        break
            finally:
                hold.__exit__(None, None, None)
            return jsonify({'valid': True, 'n': n, 'photos': photos, 'interrupted': interrupt.is_set(),
                            'blocked': blocked, 'ms': round((time.monotonic() - start) * 1000)})
        except Failed as e:
            e.data['photos'] = photos  # what it got so far
            raise
        finally:
            move_lock.release()

    @app.route('/stop', methods=['GET', 'POST'])
    def stop():
        interrupt.set()
        ensure_robot()
        send({'N': 100})
        logger.info('simple api: stop')
        return jsonify({'valid': True})

    if servo:
        @app.route('/look', methods=['GET', 'POST'])
        def look():
            angle = int_arg('angle', 90, 0, 180)
            ensure_robot()
            send({'N': 5, 'D1': 1, 'D2': angle})
            time.sleep(0.4)  # let the servo get there before the next photo
            logger.info('simple api: look %d', angle)
            return jsonify({'valid': True, 'angle': angle})
