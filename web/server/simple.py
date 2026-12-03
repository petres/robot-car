"""Simple API for scripts and LLM agents: plain GET requests, documented in ../API.md (served at /).

/photo   fresh camera picture (JPEG)
/move    drive in one direction for a given time, then stop (soft start, blocks until done)
/stop    stop at once (also ends a running /move)
/look    turn the camera servo (only with config "servo": true)
"""
import io
import itertools
import json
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


class Failed(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def int_arg(name, default, low, high):
    raw = request.args.get(name)
    if raw is None or raw == '':
        return default
    try:
        value = int(float(raw))
    except ValueError:
        raise Failed(f'{name} must be a number, got {raw!r}')
    return max(low, min(high, value))


def register(app, robot, camera, servo=False):
    move_lock = threading.Lock()
    interrupt = threading.Event()
    seq = itertools.count(1)

    def send(command):
        robot.send(json.dumps(command, separators=(',', ':')), client=CLIENT, seq=next(seq))

    def ensure_robot():
        if robot.is_alive():
            return
        try:
            robot.connect()
        except Exception as e:
            raise Failed(f'car not reachable: {e}', 503)
        if not robot.is_connected():
            raise Failed('car not reachable', 503)

    def ensure_camera():
        if camera.is_streaming():
            return
        try:
            camera.connect()
        except Exception as e:
            raise Failed(f'camera not reachable: {e}', 503)

    @app.errorhandler(Failed)
    def failed(e):
        return jsonify({'valid': False, 'error': str(e)}), e.status

    @app.route('/')
    def docs():
        with open(DOC_PATH, encoding='utf-8') as f:
            return Response(f.read(), mimetype='text/markdown')

    @app.route('/photo')
    def photo():
        ensure_camera()
        # a frame that was taken after this request came in (not one from before a move):
        # skip the one being transferred right now and take the next
        _, frame_id = camera.wait_frame(None, 0)
        for _ in range(2):
            frame, frame_id = camera.wait_frame(frame_id, 3)
        if not camera.is_streaming():
            raise Failed('camera stopped sending pictures', 503)
        response = send_file(io.BytesIO(frame), mimetype='image/jpeg', download_name='photo.jpg')
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.route('/move', methods=['GET', 'POST'])
    def move():
        direction = request.args.get('dir', '')
        if direction not in DIRECTIONS:
            raise Failed(f'dir must be one of {", ".join(DIRECTIONS)}, got {direction!r}')
        ms = int_arg('ms', DEFAULT_MS, MIN_MS, MAX_MS)
        speed = int_arg('speed', DEFAULT_SPEED, 0, MAX_SPEED)
        target = round(speed * SPIN_FACTOR) if direction in SPINS else speed
        if not move_lock.acquire(blocking=False):
            raise Failed('another move is running; /stop ends it', 409)
        try:
            ensure_robot()
            interrupt.clear()
            logger.info('simple api: move %s %d ms speed %d', direction, ms, target)
            start = time.monotonic()
            end = start + ms / 1000
            current = 0
            while target > 0:
                now = time.monotonic()
                if now >= end or interrupt.is_set():
                    break
                if current < target:
                    current = min(target, current + RAMP_STEP)
                    send({'N': 102, 'D1': DIRECTIONS[direction], 'D2': current})
                else:
                    robot.ping(CLIENT)  # keeps the dead-man switch from stopping the move
                interrupt.wait(min(TICK, end - now))
        except ConnectionError as e:
            raise Failed(f'car connection lost: {e}', 503)
        finally:
            try:
                send({'N': 102, 'D1': ROCKER_STOP, 'D2': 0})
            except (ConnectionError, ValueError):
                pass  # disconnected: the ESP32 / UNO stop on their own
            move_lock.release()
        return jsonify({'valid': True, 'dir': direction, 'ms': round((time.monotonic() - start) * 1000),
                        'speed': target, 'interrupted': interrupt.is_set()})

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
