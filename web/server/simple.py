"""Simple API for scripts and LLM agents: plain GET requests, documented in ../API.md (served at /).

/photo   sharp camera picture (JPEG) taken after the car has come to rest; res=low|medium|high
/move    drive in one direction for a given time, then stop (soft start, blocks until done)
/turn    turn on the spot by an angle, measured by the car's gyro (blocks until done)
/scan    look around: n photos, turning 360/n degrees between them
/drive   drive slowly for some seconds, taking a photo every second on the way
/car     the car's size and camera geometry (config "car"), also appended to the docs at /
/approach  drive up to a thing marked in a photo, following it from photo to photo
/goto, /home  drive to a position (dead reckoning; needs the distance calibration, config "distance")
/pose    estimated position since the start (or the last reset=1)
/shots/<id>.jpg  photos taken by /move, /turn (photo=1), /scan, /drive, /approach, /goto
/stop    stop at once (also ends a running move)
/look    turn the camera servo (only with config "servo": true)
/led     the UNO's RGB LED: off (the default), status colours or a fixed colour
/range   distance ahead from the ultrasonic sensor (cm)
/camera  the camera's picture settings: JPEG quality, brightness, exposure (read, or change for this run)
grid=1 on any photo draws scales on it: degrees from straight ahead along the top, pixels along the edges.
"""
import io
import itertools
import json
import math
from collections import OrderedDict
from contextlib import contextmanager
import logging
import os
import threading
import time

from flask import Response, jsonify, request, send_file

import overlay
from camera import jpeg_size
from odometry import CURVE_FACTOR, DistanceModel, Pose
from robot import led_brightness_command, led_command
from stuck import EVERY_S, WINDOW_S, StuckWatch
from stuck import change as stuck_difference
from stuck import thumb as stuck_thumb
from tracker import Tracker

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
DRIVES = tuple(d for d in DIRECTIONS if d not in SPINS)  # /drive: straight and curves; turning is /turn's job
DEFAULT_DRIVE_S, MIN_DRIVE_S, MAX_DRIVE_S = 4.0, 0.5, 10.0
DEFAULT_DRIVE_SPEED = 80
DEFAULT_EVERY, MIN_EVERY, MAX_EVERY = 1.0, 0.5, 5.0
DEFAULT_FOV_DEG = 60      # horizontal field of view of the ELEGOO camera (estimated: turning by it centres things)
PHOTO_WIDTHS = (640, 800, 1600)  # res=low, medium, high
STUCK_CHANGE = 2.0        # driving, but the picture changed less than this in 1 s (stuck.change): stuck
FRAMESIZE_FOR_WIDTH = {640: 10, 800: None, 1600: 15}  # photo width -> res (for /approach: the marked photo's)
CM_SPEED_SHORT, CM_SPEED = 80, 100   # /move?cm=: default speed below / from CM_SHORT
CM_SHORT = 15
MAX_LEG_MS = 10000        # /goto: longest drive in one go
GOTO_DONE_CM = 5          # /goto: this close counts as there
GOTO_TURN_MIN_DEG = 3     # /goto: smaller heading errors are not worth a turn
MAX_GOTO_LEGS = 4
DEFAULT_APPROACH_WIDTH = 0.35   # /approach: stop when the thing is this share of the photo wide
MAX_APPROACH_STEPS, MAX_APPROACH_S = 25, 90
APPROACH_TURN_MIN_DEG = 4       # /approach: turn towards the thing when it is this far off centre
DEFAULT_APPROACH_SPEED = 80
MEASURE_UNSURE_CM = 150   # /measure: floor distances beyond this are rough
TRACK_MARGIN_CM = 8       # /measure: a thing less than this outside the car's track counts as in the way (test
                          # drives: legs 2-7 cm outside the drawn track were hit)
# /drive?on_hit=deflect: after a hit back off, turn away, sidestep, face the old heading, drive on (at most
# MAX_DEFLECTS times); the sidestep moves the car about sin(turn) x side cm sideways
MAX_DEFLECTS = 3
DEFLECT_BACK_CM, DEFLECT_SIDE_CM, DEFLECT_TURN_DEG = 6, 16, 35
DEFLECT_SPEED, DEFLECT_TURN_MOTOR = 80, 90
DEFLECT_GUESS_CM_S = 15   # without the distance calibration
# /approach: not_closer when the box has not grown by APPROACH_GROWN since it last did, although the steps
# since then should have made it grow by APPROACH_EXPECTED (with size_cm), or after APPROACH_NOT_CLOSER_CM of
# driving (without size_cm), or APPROACH_NOT_CLOSER_STEPS steps (without the calibration). The tracker sees
# sizes only in steps of about 10 %, so a far thing does not grow visibly on one short step.
APPROACH_GROWN, APPROACH_EXPECTED = 1.05, 1.25
APPROACH_MAX_STEP_SHARE = 0.22  # a step closes at most this share of the distance (the thing grows <= 1.28 x)
APPROACH_NOT_CLOSER_CM, APPROACH_NOT_CLOSER_STEPS = 100, 4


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


def float_arg(name, default, low, high):
    raw = request.args.get(name)
    if raw is None or raw == '':
        return default
    try:
        value = float(raw)
    except ValueError:
        raise Failed(f'{name} must be a number, got {raw!r}')
    if not math.isfinite(value):
        raise Failed(f'{name} must be a number, got {raw!r}')
    return max(low, min(high, value))


# camera settings /camera can change (names and ranges as on the ESP32's /control)
CAMERA_SETTINGS = {'quality': (4, 63), 'brightness': (-2, 2), 'contrast': (-2, 2), 'saturation': (-2, 2),
                   'sharpness': (-2, 2), 'ae_level': (-2, 2), 'gainceiling': (0, 6), 'aec2': (0, 1)}


def car_geometry(car):
    """The config's "car" (sizes in cm, camera field of view in degrees) with the defaults filled in."""
    geometry = dict(car or {})
    geometry.setdefault('camera_fov_deg', DEFAULT_FOV_DEG)
    return geometry


def twist(before, after):
    """Signed heading change in degrees (-180..180, positive: turned right); None if unknown."""
    if before is None or after is None:
        return None
    return (after - before + 180) % 360 - 180


def camera_yaw(car):
    """How many degrees the camera points right of the car's heading (config camera_yaw_deg; 0 if not given)."""
    return float(car_geometry(car).get('camera_yaw_deg', 0) or 0)


def camera_ahead(car):
    """How far the camera sits ahead of the axis the car turns about (config camera_ahead_cm; default half its length:
    the car turns about its middle, the camera is at the front)."""
    g = car_geometry(car)
    if g.get('camera_ahead_cm') is not None:
        return float(g['camera_ahead_cm'])
    return float(g.get('length_cm') or 0) / 2


def car_floor(car):
    """The floor geometry for drawing it on photos (overlay.floor_view): the car's sides relative to the camera,
    camera height, horizon row; None without width_cm and camera_height_cm in the config."""
    g = car_geometry(car)
    width, height = g.get('width_cm'), g.get('camera_height_cm')
    if not width or not height:
        return None
    offset = float(g.get('camera_offset_cm', 0))  # camera right of the car's middle
    return {'left': -width / 2 - offset, 'right': width / 2 - offset, 'camera_height': float(height),
            'ahead': camera_ahead(car),
            'horizon': float(g.get('camera_horizon', 0.5)), 'offset': offset, 'yaw': camera_yaw(car),
            'car_height': float(g['height_cm']) if g.get('height_cm') else None}


def car_section(car, model=None):
    """Markdown appended to API.md at /: this car's size, what follows from it for steering, and the
    distance calibration."""
    g = car_geometry(car)
    fov = float(g['camera_fov_deg'])
    half = math.tan(math.radians(fov / 2))
    lines = ['', '## This car', '',
             'From the server\'s config (`car`); `GET /car` gives the same values as JSON.', '']
    length, width = g.get('length_cm'), g.get('width_cm')
    if length and width:
        lines.append(f'- Size: {length:g} cm long, {width:g} cm wide. A gap narrower than about {width + 4:g} cm '
                     'is too narrow to drive through.')
    if g.get('height_cm'):
        lines.append(f'- Height: {g["height_cm"]:g} cm. It gets under furniture only with at least '
                     f'{g["height_cm"] + 1:g} cm free below; the camera does not see the car\'s top, so check the '
                     'clearance before driving under something.')
    where = g.get('camera_position')
    height = g.get('camera_height_cm')
    vertical = math.degrees(2 * math.atan(half * 3 / 4))  # the photos are 4:3
    camera = f'- Camera: {where + ", " if where else ""}' + (f'{height:g} cm above the floor, ' if height else '')
    lines.append(camera + f'looking straight ahead; it sees about {fov:g}° across and {vertical:.0f}° up and down.')
    yaw = camera_yaw(car)
    if yaw:
        ahead = 0.5 - math.tan(math.radians(yaw)) / half / 2
        lines.append(f'- The camera points {abs(yaw):g}° {"right" if yaw > 0 else "left"} of the car\'s heading: '
                     f'straight ahead is at {ahead:.1%} of the photo width, not in the middle (the scales\' 0° and '
                     'dashed line mark it; angles on the scale count from the heading).')
    lines.append(f'- To face something at pixel column x of a photo w pixels wide, turn about '
                 f'(x / w − 0.5) × {fov:g}' + (f' {"+" if yaw > 0 else "−"} {abs(yaw):g}' if yaw else '') +
                 ' degrees: right if positive, left if negative (or read it off the scale).')
    ahead = camera_ahead(car)
    if ahead:
        lines.append(f'- The car turns on the spot about its middle; the camera is {ahead:g} cm ahead of that axis. '
                     'So the scale\'s angles are right for things far away, but too large for things close by: a thing '
                     f'50 cm ahead at 30° on the scale needs a turn of only '
                     f'{math.degrees(math.atan2(50 * math.sin(math.radians(30)), 50 * math.cos(math.radians(30)) + ahead)):.0f}°. '
                     'Turning also swings the camera sideways. `/measure` gives `turn_deg`, the turn that makes the car '
                     'face a point.')
    focal = ', '.join(f'{round(w / 2 / half)} at {w} px' for w in PHOTO_WIDTHS)
    lines.append(f'- Distance from size: a thing W cm wide that is p pixels wide in the photo is about W × F / p cm '
                 f'away, with F = {focal} photo width. Example: a 6.5 cm wheel 70 px wide in an 800 px photo is about '
                 f'{6.5 * 400 / half / 70:.0f} cm away.')
    if height:
        horizon = float(g.get('camera_horizon', 0.5))
        lines.append(f'- The floor shows from about {height / ((1 - horizon) * 2 * half * 3 / 4):.0f} cm in front of '
                     'the camera; anything nearer is below the picture. The horizon (eye level of the camera) is at '
                     f'{horizon:.0%} of the picture height from the top: the farther away a thing stands, the closer '
                     'its foot is to that row.')
    floor = car_floor(car)
    if floor:
        reach = width / 2 / half
        lines.append(f'- The car is wider than what the camera sees close up: its sides come into view only about '
                     f'{reach:.0f} cm ahead. A wall or leg at the left or right edge of the picture, low down, is '
                     'already beside the car or touching it.')
        lines.append(f'- Photos with scales (`grid`) show the floor in perspective: the horizon (dashed cyan), the car\'s track (two cyan lines on the floor '
                     'where its sides pass when it drives straight on; anything standing on the floor between them is '
                     'in the way) and floor distances in cm along the right edge: where a thing touches the floor, '
                     'read its distance there (on a glossy floor: where the thing meets its mirror image, not the '
                     'bottom of the reflection). The rows crowd towards the horizon: good '
                     f'to about {100 if height >= 8 else 50} cm, beyond that judge distances by size. Rocking while '
                     'driving shifts it.')
    if model is None:
        lines.append('- Distance: **not calibrated** (no config `distance`): `cm=`, `/goto`, `/home` and positions '
                     '(`pose`) are not available; judge distances from the photos.')
    else:
        speeds = ', '.join(f'{model.cm_per_s(v):.0f} cm/s at speed {v}' for v in (70, 100, 150) if v > model.p0)
        lines.append(f'- Distance: calibrated from {len(model.points)} measured moves (fit within about '
                     f'{model.error_cm:.0f} cm): {speeds} once up to speed; below speed {model.p0} the car does not '
                     f'move. Estimates get worse on another floor and with a weaker battery.')
    return '\n'.join(lines) + '\n'


def resolution():
    """Camera frame size for the request's res= (default medium: the stream's own, no switching)."""
    res = request.args.get('res', 'medium').strip().lower() or 'medium'
    if res not in RESOLUTIONS:
        raise Failed(f'res must be one of {", ".join(RESOLUTIONS)}, got {res!r}')
    return RESOLUTIONS[res]


def flag(name, default=False):
    raw = request.args.get(name, '').strip().lower()
    return default if raw == '' else raw in ('1', 'true', 'yes', 'on')


def box_arg(name='box'):
    """x1,y1,x2,y2 in pixels."""
    raw = request.args.get(name, '')
    try:
        values = [float(v) for v in raw.replace(' ', '').split(',')]
    except ValueError:
        values = []
    if len(values) != 4 or not all(math.isfinite(v) for v in values):
        raise Failed(f'{name} must be x1,y1,x2,y2 in pixels of the photo, got {raw!r}')
    x1, y1, x2, y2 = values
    return min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)


def angle_diff(target, current):
    """Signed degrees from current to target heading, -180..180 (positive: turn right)."""
    return (target - current + 180) % 360 - 180


def register(app, robot, camera, servo=False, car=None, stuck_change=STUCK_CHANGE, distance=None):
    """distance: the config's "distance" section (measured moves), see odometry.py."""
    move_lock = threading.Lock()
    interrupt = threading.Event()
    seq = itertools.count(1)
    turn_ids = itertools.count(1)
    led_ids = itertools.count(1)
    shots = OrderedDict()  # id -> {'jpeg': served, 'raw': camera frame, 'still': taken at rest, 'stopped_at': ...}
    shot_ids = itertools.count(1)
    shots_lock = threading.Lock()
    fov = float(car_geometry(car)['camera_fov_deg'])
    yaw = camera_yaw(car)
    floor = car_floor(car)
    model = DistanceModel.from_config(distance)
    pose = Pose()
    pose_state = {'restarts': robot.uno_restarts, 'note': None}
    last_drive = {'twist': None}  # the gyro's turn during the last drive that ended blocked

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

    def drawn(frame, grid, box=None):
        if not grid and box is None:
            return frame
        try:
            return overlay.annotate(frame, fov, grid=grid, box=box, floor=floor, yaw_deg=yaw)
        except Exception as e:  # not a decodable JPEG: the plain frame
            logger.warning('simple api: could not draw on the photo: %s', e)
            return frame

    def store(frame, still=True, grid=False, box=None, jpeg=None):
        """Keep a photo for /shots; returns its URL. still: taken at rest (usable for /approach).
        jpeg: the version to serve, if already drawn."""
        entry = {'jpeg': jpeg if jpeg is not None else drawn(frame, grid, box), 'raw': frame, 'still': still and not robot.is_moving(),
                 'stopped_at': robot.stopped_at}
        with shots_lock:
            shot_id = next(shot_ids)
            shots[shot_id] = entry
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

    def blocked_by(since):
        """Why the UNO stopped by itself since then: push, impact or range (its {B_<why>} after {blocked})."""
        for m in reversed(received_since(since)):
            if m['message'].startswith('{B_'):
                return m['message'][3:-1]
        return None

    def distance_ahead():
        """The distance sensor's reading now (cm; 0 nothing within ~4 m), None without sensor or report."""
        try:
            cm = robot.fresh_range()
        except Exception:
            return None
        return cm if cm is not None and cm >= 0 else None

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

    @contextmanager
    def holding(framesize):
        """Keep the camera at this frame size (None: the stream's own) for several photos: one switch."""
        try:
            hold = camera.framesize(framesize or camera.stream_framesize)
            hold.__enter__()
        except ConnectionError as e:
            raise Failed(f'camera did not switch the resolution: {e}', 503)
        try:
            yield
        finally:
            hold.__exit__(None, None, None)

    # -- position -----------------------------------------------------------

    def check_pose():
        """A restarted UNO starts its heading at 0 again: the position starts again too."""
        if robot.uno_restarts != pose_state['restarts']:
            pose_state['restarts'] = robot.uno_restarts
            pose.reset(0)
            pose_state['note'] = 'position reset: the car restarted (heading back to 0)'
            logger.info('simple api: %s', pose_state['note'])

    def pose_info():
        if model is None:
            return None
        check_pose()
        info = pose.as_dict()
        if pose_state['note']:  # said once, in the next answer
            info['note'] = pose_state['note']
            pose_state['note'] = None
        return info

    def after_move(result, photo, framesize=None, grid=False):
        """Heading, position (and a sharp photo) once the car stands still."""
        if photo:
            result['photo'] = store(settled_frame(framesize), grid=grid)
        result['heading_deg'] = heading()
        cm = distance_ahead()
        if cm is not None:
            result['range_cm'] = cm
        if model is not None:
            result['pose'] = pose_info()
        return result

    def require_model(what):
        if model is None:
            raise Failed(f'{what} needs the distance calibration (config "distance", see the README); judge '
                         'distances from the photos instead', 400)

    # -- driving --------------------------------------------------------------

    @app.errorhandler(Failed)
    def failed(e):
        return jsonify({'valid': False, 'error': str(e), **e.data}), e.status

    @app.route('/')
    def docs():
        with open(DOC_PATH, encoding='utf-8') as f:
            return Response(f.read() + car_section(car, model), mimetype='text/markdown')

    @app.route('/car')
    def car_info():
        info = {'valid': True, **car_geometry(car)}
        info['distance'] = model.describe() if model else None
        return jsonify(info)

    @app.route('/photo')
    def photo():
        raw = settled_frame(resolution())
        frame = drawn(raw, flag('grid'))
        url = store(raw, jpeg=frame)  # kept too, so /approach can refer to it
        response = send_file(io.BytesIO(frame), mimetype='image/jpeg', download_name='photo.jpg')
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Shot'] = url
        return response

    @app.route('/shots/<int:shot_id>.jpg')
    def shot(shot_id):
        with shots_lock:
            entry = shots.get(shot_id)
        if entry is None:
            raise Failed(f'no photo {shot_id} (only the last {MAX_SHOTS} are kept)', 404)
        return send_file(io.BytesIO(entry['jpeg']), mimetype='image/jpeg', download_name=f'{shot_id}.jpg')

    def drive_for(direction, ms, target, on_tick=None, watch=None):
        """Soft start, hold, stop; on_tick(now) is called about every TICK while driving, watch (StuckWatch)
        gets the camera's frames. Returns (interrupted, blocked, stuck)."""
        since = time.time()
        end = time.monotonic() + ms / 1000
        current = 0
        blocked = stuck = False
        try:
            while target > 0:
                now = time.monotonic()
                if now >= end or interrupt.is_set():
                    break
                if blocked_since(since):
                    blocked = True
                    break
                if watch is not None and camera.is_streaming() and watch.feed(now, camera.get_frame()):
                    logger.info('simple api: stuck, the picture changed by only %.1f in 1 s', watch.last_change)
                    stuck = True
                    break
                if current < target:
                    current = min(target, current + RAMP_STEP)
                    send({'N': 102, 'D1': DIRECTIONS[direction], 'D2': current})
                else:
                    robot.ping(CLIENT)  # keeps the dead-man switch from stopping the move
                if on_tick is not None:
                    on_tick(now)
                interrupt.wait(max(0, min(TICK, end - time.monotonic())))
        except ConnectionError as e:
            raise lost(e)
        finally:
            stop_driving()
        return interrupt.is_set(), blocked or blocked_since(since), stuck

    def not_closer(since):
        """True if the steps since the box last grew should have made it grow visibly."""
        if since['away'] is not None and model is not None:
            left = since['away'] - since['cm']
            return left <= 1 or since['away'] / left >= APPROACH_EXPECTED
        if model is not None:
            return since['cm'] >= APPROACH_NOT_CLOSER_CM
        return since['steps'] >= APPROACH_NOT_CLOSER_STEPS

    def still(before, after, box):
        """True if two pictures (JPEG) are as good as the same around box (x1, y1, x2, y2, widened by half
        on each side): a step that moved nothing. Around the thing: far away it is small, and a step towards
        it changes little else in the picture."""
        if stuck_change <= 0:
            return False
        x1, y1, x2, y2 = box
        w, h = x2 - x1, y2 - y1
        around = (x1 - w / 2, y1 - h / 2, x2 + w / 2, y2 + h / 2)
        a, b = stuck_thumb(before, around), stuck_thumb(after, around)
        return a is not None and b is not None and stuck_difference(a, b) < stuck_change

    def stuck_watch(direction):
        """Watch the picture while driving (not when turning on the spot: the picture always changes then)."""
        return None if direction in SPINS else StuckWatch(stuck_change, time.monotonic())

    def motor_speed(direction, speed):
        """What the motors get: turning on the spot at SPIN_FACTOR of the speed."""
        return max(1, round(speed * SPIN_FACTOR)) if direction in SPINS else speed

    def hit_info(direction):
        """Which side hit something, from the gyro's twist during the last drive that ended blocked: going
        forward, a thing held back on the right turns the car right (heading up), going backward left; None
        for curves (they turn anyway) or without a twist reading."""
        turned = last_drive.get('twist')
        if turned is None or direction not in ('forward', 'backward') or last_drive.get('by') == 'range':
            return None
        right = (turned > 0) == (direction == 'forward')
        return {'side': 'right' if right else 'left', 'twist_deg': round(turned)}

    def tracked_drive(direction, ms, target, on_tick=None, watch=None):
        """drive_for, and the estimated distance added to the position. Returns
        (interrupted, blocked, stuck, cm driven or None without calibration)."""
        check_pose()
        before = heading()  # asked now: the last report may be from before a turn
        start = time.monotonic()
        since = time.time()
        interrupted, blocked, stuck = drive_for(direction, ms, target, on_tick, watch)
        last_drive['twist'] = twist(before, heading()) if blocked else None
        last_drive['by'] = blocked_by(since) if blocked else None
        if model is None or direction in SPINS:
            return interrupted, blocked, stuck, None
        driven = (time.monotonic() - start) * 1000
        if stuck:  # the picture stopped changing about a window before it said so
            driven = max(0.0, driven - (WINDOW_S + EVERY_S) * 1000)
        speed = target if direction in ('forward', 'backward') else target * CURVE_FACTOR
        cm = model.cm(speed, driven, robot.battery_voltage())
        if direction.startswith('backward'):
            cm = -cm
        pose.add(cm, before, heading(), sure=not (stuck or (blocked and last_drive['by'] != 'range')))
        return interrupted, blocked, stuck, round(cm, 1)

    def dodge(direction, side, aim):
        """After a hit on `side` while driving `direction`: back off, turn away, sidestep, and face `aim` again,
        so the drive can go on beside the thing. False if that did not work out (blocked again, stopped)."""
        back = 'backward' if direction == 'forward' else 'forward'
        away = -DEFLECT_TURN_DEG if (side == 'right') == (direction == 'forward') else DEFLECT_TURN_DEG
        logger.info('simple api: hit on the %s, dodging', side)
        steps = [lambda: tracked_drive(back, ms_or(DEFLECT_BACK_CM, back, DEFLECT_SPEED), DEFLECT_SPEED)[1],
                 lambda: turn_towards(away, DEFLECT_TURN_MOTOR)[2],
                 lambda: tracked_drive(direction, ms_or(DEFLECT_SIDE_CM, direction, DEFLECT_SPEED), DEFLECT_SPEED)[1],
                 lambda: turn_towards(twist(heading(), aim) or 0, DEFLECT_TURN_MOTOR)[2]]
        for step in steps:
            if interrupt.is_set() or step():
                return False
        return True

    def ms_or(cm, direction, speed):
        """Milliseconds for cm with the calibration, else a guess from DEFLECT_GUESS_CM_S."""
        if model is not None:
            return ms_for_cm(cm, direction, speed)
        return round(cm / DEFLECT_GUESS_CM_S * 1000)

    def ms_for_cm(cm, direction, speed):
        effective = speed if direction in ('forward', 'backward') else speed * CURVE_FACTOR
        ms = model.ms_for(abs(cm), effective, robot.battery_voltage())
        if ms is None:
            raise Failed(f'speed {speed} is too slow to move the car (it moves from about speed {model.p0 + 1})')
        return ms

    def taking():
        if not move_lock.acquire(blocking=False):
            raise Failed('another move is running; /stop ends it', 409)

    @app.route('/move', methods=['GET', 'POST'])
    def move():
        direction = request.args.get('dir', '')
        if direction not in DIRECTIONS:
            raise Failed(f'dir must be one of {", ".join(DIRECTIONS)}, got {direction!r}')
        cm = float_arg('cm', None, 0.5, 1000)
        if cm is not None:
            require_model('cm=')
            if direction in SPINS:
                raise Failed('cm= is for driving; turn with /turn')
            speed = int_arg('speed', CM_SPEED_SHORT if cm < CM_SHORT else CM_SPEED, 0, MAX_SPEED)
            ms = ms_for_cm(cm, direction, speed)
            if ms > MAX_MS:
                raise Failed(f'{cm:g} cm is too far for one /move at speed {speed} (it takes {ms} ms, at most '
                             f'{MAX_MS}); use /goto or /drive, or a higher speed')
        else:
            ms = int_arg('ms', DEFAULT_MS, MIN_MS, MAX_MS)
            speed = int_arg('speed', DEFAULT_SPEED, 0, MAX_SPEED)
        framesize = resolution()
        target = motor_speed(direction, speed)
        taking()
        try:
            ensure_robot()
            interrupt.clear()
            logger.info('simple api: move %s %d ms speed %d', direction, ms, target)
            start = time.monotonic()
            watch = stuck_watch(direction)
            interrupted, blocked, stuck, driven = tracked_drive(direction, ms, target, watch=watch)
            result = {'valid': True, 'dir': direction, 'ms': round((time.monotonic() - start) * 1000),
                      'speed': target, 'interrupted': interrupted, 'blocked': blocked, 'stuck': stuck}
            hit = hit_info(direction) if blocked else None
            if blocked and last_drive.get('by'):
                result['blocked_by'] = last_drive['by']
            if hit:
                result['hit'] = hit
            if driven is not None:
                result['cm'] = driven
            if blocked:
                logger.info('simple api: move blocked')
            return jsonify(after_move(result, flag('photo'), framesize, flag('grid')))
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

    def turn_towards(delta, motor):
        """Turn by a signed angle (positive: right). Returns turn_by's answer, or (0, False, False) if tiny."""
        deg = min(MAX_TURN_DEG, round(abs(delta)))
        if deg < 1:
            return 0, False, False
        return turn_by('right' if delta > 0 else 'left', deg, motor)

    @app.route('/turn', methods=['GET', 'POST'])
    def turn():
        direction = request.args.get('dir', '')
        if direction not in SPINS:
            raise Failed(f'dir must be left or right, got {direction!r}')
        deg = int_arg('deg', DEFAULT_TURN_DEG, 1, MAX_TURN_DEG)
        speed = int_arg('speed', DEFAULT_TURN_SPEED, 0, MAX_SPEED)
        framesize = resolution()
        motor = max(1, round(speed * SPIN_FACTOR))
        taking()
        try:
            ensure_robot()
            interrupt.clear()
            start = time.monotonic()
            turned, interrupted, blocked = turn_by(direction, deg, motor)
            result = {'valid': True, 'dir': direction, 'deg': deg, 'turned': turned, 'speed': motor,
                      'ms': round((time.monotonic() - start) * 1000), 'interrupted': interrupted, 'blocked': blocked}
            return jsonify(after_move(result, flag('photo'), framesize, flag('grid')))
        finally:
            move_lock.release()

    @app.route('/scan', methods=['GET', 'POST'])
    def scan():
        n = int_arg('n', DEFAULT_SCAN, MIN_SCAN, MAX_SCAN)
        speed = int_arg('speed', DEFAULT_TURN_SPEED, 0, MAX_SPEED)
        framesize = resolution()
        grid = flag('grid')
        motor = max(1, round(speed * SPIN_FACTOR))
        taking()
        photos = []
        try:
            ensure_robot()
            interrupt.clear()
            logger.info('simple api: scan %d photos', n)
            start = time.monotonic()
            total, blocked = 0, False
            with holding(framesize):  # one switch for the whole scan
                for i in range(n):
                    photos.append({'turned_deg': total, 'heading_deg': None,
                                   'url': store(settled_frame(framesize), grid=grid)})
                    photos[-1]['heading_deg'] = heading()
                    if interrupt.is_set():
                        break
                    # aim at the next multiple of 360/n, so small errors do not add up; after the last photo
                    # the rest of the circle: it ends facing the way it started
                    turned, interrupted, blocked = turn_by('right', max(1, round((i + 1) * 360 / n) - total), motor)
                    total += turned or 0
                    if interrupted or blocked:
                        break
            return jsonify({'valid': True, 'n': n, 'photos': photos, 'interrupted': interrupt.is_set(),
                            'blocked': blocked, 'turned_deg': total, 'heading_deg': heading(),
                            'ms': round((time.monotonic() - start) * 1000)})
        except Failed as e:
            e.data['photos'] = photos  # what it got so far
            raise
        finally:
            move_lock.release()

    @app.route('/drive', methods=['GET', 'POST'])
    def drive():
        direction = request.args.get('dir', 'forward')
        if direction not in DRIVES:
            raise Failed(f'dir must be one of {", ".join(DRIVES)} (use /turn to turn on the spot), got {direction!r}')
        every = float_arg('every', DEFAULT_EVERY, MIN_EVERY, MAX_EVERY)
        speed = int_arg('speed', DEFAULT_DRIVE_SPEED, 0, MAX_SPEED)
        cm = float_arg('cm', None, 1, 1000)
        if cm is not None:  # as far as the floor is free, read off the photo's scales
            require_model('cm=')
            seconds = ms_for_cm(cm, direction, speed) / 1000
            if seconds > MAX_DRIVE_S:
                raise Failed(f'{cm:g} cm takes {seconds:.1f} s at speed {speed}, at most {MAX_DRIVE_S} s: drive '
                             'less far, or faster')
            seconds = max(MIN_DRIVE_S, seconds)
        else:
            seconds = float_arg('s', DEFAULT_DRIVE_S, MIN_DRIVE_S, MAX_DRIVE_S)
        on_hit = request.args.get('on_hit', 'stop')
        if on_hit not in ('stop', 'deflect'):
            raise Failed(f'on_hit must be stop or deflect, got {on_hit!r}')
        deflect = on_hit == 'deflect'
        if deflect and direction not in ('forward', 'backward'):
            raise Failed('on_hit=deflect is for straight drives (forward, backward)')
        framesize = resolution()
        grid = flag('grid')
        taking()
        photos = []
        try:
            ensure_robot()
            interrupt.clear()
            logger.info('simple api: drive %s %.1f s speed %d, a photo every %.1f s', direction, seconds, speed, every)
            with holding(framesize):
                first = store(settled_frame(framesize), grid=grid)
                photos.append({'t': 0.0, 'moving': False, 'heading_deg': heading(), 'url': first})
                start = time.monotonic()
                due = start + every
                watch = stuck_watch(direction)

                def on_tick(now):
                    nonlocal due
                    if now < due:
                        return
                    due = max(due + every, now + every / 2)  # a late photo does not bunch up the next ones
                    if camera.is_streaming():  # the newest frame from the stream, taken while driving
                        change = watch.last_change
                        photos.append({'t': round(now - start, 1), 'moving': True,
                                       'url': store(camera.get_frame(), still=False, grid=grid),
                                       'heading_deg': robot.fresh_heading(timeout=0.25),
                                       'change': None if change is None else round(change, 1)})

                aim = heading()
                remaining = seconds * 1000
                driven, hits = None, []
                while True:
                    began = time.monotonic()
                    interrupted, blocked, stuck, part = tracked_drive(direction, round(remaining), speed, on_tick,
                                                                      watch)
                    remaining -= (time.monotonic() - began) * 1000
                    if part is not None:
                        driven = (driven or 0.0) + part
                    hit = hit_info(direction) if blocked else None
                    if hit is not None:
                        hits.append({**hit, 't': round(time.monotonic() - start, 1)})
                    if not (blocked and hit and deflect and len(hits) <= MAX_DEFLECTS and not interrupted
                            and remaining > MIN_DRIVE_S * 1000):
                        break
                    if not dodge(direction, hit['side'], aim):
                        break
                    watch = stuck_watch(direction)  # a fresh start: soft start and grace again
                if driven is not None:
                    driven = round(driven, 1)
                ms = round((time.monotonic() - start) * 1000)
                last = store(settled_frame(framesize), grid=grid)
                photos.append({'t': round(time.monotonic() - start, 1), 'moving': False, 'heading_deg': heading(),
                               'url': last})
            if blocked:
                logger.info('simple api: drive blocked')
            result = {'valid': True, 'dir': direction, 'ms': ms, 'speed': speed, 'interrupted': interrupted,
                      'blocked': blocked, 'stuck': stuck, 'photos': photos, 'heading_deg': photos[-1]['heading_deg']}
            if blocked and last_drive.get('by'):
                result['blocked_by'] = last_drive['by']
            if hits:
                result['hits'] = hits
            cm_ahead = distance_ahead()
            if cm_ahead is not None:
                result['range_cm'] = cm_ahead
            if driven is not None:
                result['cm'] = driven
                result['pose'] = pose_info()
            return jsonify(result)
        except Failed as e:
            e.data['photos'] = photos  # what it got so far
            raise
        finally:
            move_lock.release()

    # -- position: /pose, /goto, /home ---------------------------------------

    @app.route('/pose', methods=['GET', 'POST'])
    def get_pose():
        if flag('reset'):
            pose.reset(heading())
            pose_state['note'] = None
            logger.info('simple api: position reset')
        return jsonify({'valid': True, 'calibrated': model is not None, 'pose': pose_info(),
                        'heading_deg': robot.heading()})

    def go_to(x, y, final_heading, speed):
        """Turn towards x, y and drive there (dead reckoning), then face final_heading (None: any).
        Returns (reason, legs) with reason one of reached, blocked, stuck, interrupted, no_gyro."""
        motor = max(1, round(DEFAULT_TURN_SPEED * SPIN_FACTOR))
        legs = []
        for _ in range(MAX_GOTO_LEGS):
            check_pose()
            distance, bearing = pose.to(x, y)
            if distance < GOTO_DONE_CM:
                break
            now = heading()
            if now is None:
                return 'no_gyro', legs
            delta = angle_diff(bearing, now)
            if abs(delta) >= GOTO_TURN_MIN_DEG:
                turned, interrupted, blocked = turn_towards(delta, motor)
                legs.append({'turned': turned if delta > 0 else -(turned or 0)})
                if interrupted or blocked:
                    return ('interrupted' if interrupted else 'blocked'), legs
            ms = min(MAX_LEG_MS, ms_for_cm(distance, 'forward', speed))
            interrupted, blocked, stuck, driven = tracked_drive('forward', ms, speed, watch=stuck_watch('forward'))
            legs.append({'cm': driven})
            if interrupted or blocked or stuck:
                return ('interrupted' if interrupted else 'blocked' if blocked else 'stuck'), legs
        if final_heading is not None:
            now = heading()
            if now is not None and abs(angle_diff(final_heading, now)) >= GOTO_TURN_MIN_DEG:
                delta = angle_diff(final_heading, now)
                turned, interrupted, blocked = turn_towards(delta, motor)
                legs.append({'turned': turned if delta > 0 else -(turned or 0)})
                if interrupted or blocked:
                    return ('interrupted' if interrupted else 'blocked'), legs
        return 'reached', legs

    def goto_answer(x, y, final_heading):
        require_model('/goto and /home')
        speed = int_arg('speed', CM_SPEED, 0, MAX_SPEED)
        framesize = resolution()
        taking()
        try:
            ensure_robot()
            interrupt.clear()
            logger.info('simple api: goto %.0f, %.0f', x, y)
            start = time.monotonic()
            reason, legs = go_to(x, y, final_heading, speed)
            remaining, _ = pose.to(x, y)
            result = {'valid': True, 'reached': reason == 'reached', 'reason': reason, 'remaining_cm': round(remaining),
                      'legs': legs, 'ms': round((time.monotonic() - start) * 1000)}
            if reason == 'no_gyro':
                raise Failed('the car has no working gyro: /goto needs it', 503, **result)
            return jsonify(after_move(result, flag('photo'), framesize, flag('grid')))
        finally:
            move_lock.release()

    @app.route('/goto', methods=['GET', 'POST'])
    def goto():
        x = float_arg('x_cm', None, -10000, 10000)
        y = float_arg('y_cm', None, -10000, 10000)
        if x is None or y is None:
            raise Failed('give x_cm and y_cm (cm from the start: y along heading 0, x to its right)')
        face = float_arg('heading_deg', None, -360, 720)
        return goto_answer(x, y, None if face is None else face % 360)

    @app.route('/home', methods=['GET', 'POST'])
    def home():
        return goto_answer(0, 0, (pose.start_heading or 0) if flag('face') else None)

    # -- /approach -------------------------------------------------------------

    def shot_for_approach():
        raw = request.args.get('shot', '')
        digits = ''.join(c for c in raw.rsplit('/', 1)[-1] if c.isdigit())
        if not digits:
            raise Failed(f'shot must be the photo the box is in (its id or URL, e.g. /shots/12.jpg), got {raw!r}')
        with shots_lock:
            entry = shots.get(int(digits))
        if entry is None:
            raise Failed(f'no photo {digits} (only the last {MAX_SHOTS} are kept)', 404)
        if not entry['still']:
            raise Failed('that photo was taken while driving; mark the thing in a photo taken at rest', 409)
        if entry['stopped_at'] != robot.stopped_at or robot.is_moving():
            raise Failed('the car has moved since that photo; take a new one (/photo, or photo=1 on a move)', 409)
        return entry['raw']

    @app.route('/approach', methods=['GET', 'POST'])
    def approach():
        box = box_arg()
        raw = shot_for_approach()
        width_share = float_arg('width', DEFAULT_APPROACH_WIDTH, 0.05, 0.95)
        size_cm = float_arg('size_cm', None, 0.5, 500)
        stop_cm = float_arg('cm', None, 1, 1000)
        speed = int_arg('speed', DEFAULT_APPROACH_SPEED, 0, MAX_SPEED)
        grid = flag('grid')
        if stop_cm is not None and size_cm is None:
            raise Failed('cm= needs size_cm= (how wide the thing really is), to tell its distance from its size')
        try:
            tracker = Tracker(raw, box)
        except ValueError as e:
            raise Failed(str(e))
        except OSError as e:
            raise Failed(f'that photo cannot be read ({e}); take a new one', 409)
        width, height = tracker.size
        framesize = FRAMESIZE_FOR_WIDTH.get(width)
        focal_px = overlay.focal(width, fov)
        motor = max(1, round(DEFAULT_TURN_SPEED * SPIN_FACTOR))
        taking()
        steps = []
        try:
            ensure_robot()
            interrupt.clear()
            logger.info('simple api: approach %s', box)
            start = time.monotonic()
            reason = 'max_steps'
            frame = raw
            since = {'width': None, 'away': None, 'cm': 0.0, 'steps': 0}  # since the box last grew
            with holding(framesize):
                for _ in range(MAX_APPROACH_STEPS):
                    x1, y1, x2, y2 = tracker.box
                    seen = x2 - x1
                    away = size_cm * focal_px / seen if size_cm else None
                    if interrupt.is_set():
                        reason = 'interrupted'
                    elif y2 >= height - 2 or (x1 <= 1 and x2 >= width - 2):
                        reason = 'too_close'  # it fills the picture or reaches below it
                    elif (stop_cm is not None and away <= stop_cm) or (stop_cm is None and seen >= width_share * width):
                        reason = 'reached'
                    elif time.monotonic() - start > MAX_APPROACH_S:
                        reason = 'timeout'
                    if reason != 'max_steps':
                        break
                    off = overlay.degrees_at((x1 + x2) / 2, width, fov, yaw)
                    expect = None
                    if abs(off) >= APPROACH_TURN_MIN_DEG:
                        turned, interrupted, blocked = turn_towards(off, motor)
                        steps.append({'turned': turned if off > 0 else -(turned or 0)})
                        expect = overlay.column_at(0, width, fov, yaw)
                        if blocked:
                            reason = 'blocked'
                            break
                    else:
                        if model is not None and away is not None:
                            goal = stop_cm if stop_cm is not None else size_cm * focal_px / (width_share * width)
                            # at most ~1.3 times bigger after the step: the tracker looks for up to 1.35
                            step_cm = max(3.0, min(60.0, 0.6 * (away - goal), APPROACH_MAX_STEP_SHARE * away))
                            ms = min(MAX_MS, ms_for_cm(step_cm, 'forward', speed))
                        else:  # no distance: steps by how far it still has to grow
                            share = seen / (width_share * width)
                            ms = 900 if share < 0.4 else 600 if share < 0.7 else 350
                        before, before_box = frame, tracker.visible_box()
                        interrupted, blocked, stuck, driven = tracked_drive('forward', ms, speed,
                                                                            watch=stuck_watch('forward'))
                        steps.append({'ms': ms} if driven is None else {'ms': ms, 'cm': driven})
                        if blocked or stuck:
                            reason = 'blocked' if blocked else 'stuck'
                            break
                    for attempt in range(3):  # a frame broken on the way does not end the approach
                        frame = settled_frame(framesize)
                        try:
                            found = tracker.find(frame, expect)
                            break
                        except OSError as e:
                            logger.info('simple api: approach: unreadable frame (%s)', e)
                    else:
                        raise Failed('the camera sends unreadable pictures', 503)
                    if found is None:
                        reason = 'lost'
                        break
                    steps[-1]['box'] = list(tracker.visible_box())
                    if expect is None:  # a step forward: did it come closer?
                        if still(before, frame, before_box):  # steps are too short for the watch on the way
                            if steps[-1].get('cm'):  # it went nowhere
                                now = heading()
                                pose.add(-steps[-1]['cm'], now, now, sure=False)
                                steps[-1]['cm'] = 0.0
                            reason = 'stuck'
                            break
                        if since['width'] is None:
                            since.update(width=seen, away=away)
                        since['cm'] += steps[-1].get('cm') or 0.0
                        since['steps'] += 1
                        now_width = found[2] - found[0]
                        if now_width >= since['width'] * APPROACH_GROWN:
                            since.update(width=now_width, away=size_cm * focal_px / now_width if size_cm else None,
                                         cm=0.0, steps=0)
                        elif not_closer(since):
                            reason = 'not_closer'  # it follows a patch that does not grow: lost, or pushing
                            break
            seen = tracker.visible_box()
            result = {'valid': True, 'reached': reason == 'reached', 'reason': reason, 'box': list(seen),
                      'steps': steps, 'ms': round((time.monotonic() - start) * 1000),
                      'photo': store(frame, grid=grid, box=None if reason == 'lost' else seen)}
            if size_cm:
                result['distance_cm'] = round(size_cm * focal_px / (tracker.box[2] - tracker.box[0]))
            result['heading_deg'] = heading()
            if model is not None:
                result['pose'] = pose_info()
            return jsonify(result)
        except Failed as e:
            e.data['steps'] = steps
            raise
        finally:
            move_lock.release()

    @app.route('/measure', methods=['GET', 'POST'])
    def measure():
        """Where a point of a photo is, from the camera geometry: direction, distance (where the thing stands on
        the floor, or from its real width), sideways from the car's middle, height above the floor, and
        whether it is in the car's way."""
        raw = request.args.get('shot', '')
        digits = ''.join(c for c in raw.rsplit('/', 1)[-1] if c.isdigit())
        if not digits:
            raise Failed(f'shot must be a photo (its id or URL, e.g. /shots/12.jpg), got {raw!r}')
        with shots_lock:
            entry = shots.get(int(digits))
        if entry is None:
            raise Failed(f'no photo {digits} (only the last {MAX_SHOTS} are kept)', 404)
        size = jpeg_size(entry['raw'])
        if not size:
            raise Failed('that photo cannot be read', 409)
        w, h = size
        x = float_arg('x', None, -10 * w, 11 * w)
        y = float_arg('y', None, -10 * h, 11 * h)
        if x is None or y is None:
            raise Failed('give x and y: a point of the photo in pixels (the scales on its edges help)')
        foot_y = float_arg('foot_y', None, 0, h)
        x2 = float_arg('x2', None, -10 * w, 11 * w)
        width_cm = float_arg('width_cm', None, 0.1, 1000)
        return jsonify({'valid': True, **measure_point(w, h, x, y, foot_y, x2, width_cm)})

    def measure_point(w, h, x, y, foot_y=None, x2=None, width_cm=None):
        f = overlay.focal(w, fov)
        bearing = overlay.degrees_at(x, w, fov, yaw)
        result = {'bearing_deg': round(bearing, 1)}
        distance = None
        if width_cm is not None and x2 is not None and abs(x2 - x) >= 1:
            distance, result['distance_from'] = width_cm * f / abs(x2 - x), 'width'
        elif floor is not None:
            horizon = floor['horizon'] * h
            row = foot_y if foot_y is not None else y
            if row > horizon + 0.5:
                distance, result['distance_from'] = floor['camera_height'] * f / (row - horizon), 'floor'
                if distance > MEASURE_UNSURE_CM:
                    result['note'] = (f'the floor scale is rough beyond {MEASURE_UNSURE_CM} cm (a few pixels make '
                                      'a big difference): better from the width of a thing of known size')
            else:
                result['note'] = ('at or above the horizon: that point is not on the floor; give foot_y (where the '
                                  'thing stands on the floor) or x2 + width_cm (its width)')
        else:
            result['note'] = 'no camera height in the config: give x2 + width_cm for a distance'
        if distance is None:
            return result
        side = distance * math.tan(math.radians(bearing))  # right of the camera, across the heading
        result.update(distance_cm=round(distance), side_cm=round(side + (floor['offset'] if floor else 0), 1))
        if floor is not None:
            result['height_cm'] = round(floor['camera_height'] + (floor['horizon'] * h - y) * distance / f, 1)
            # how far outside the car's track (where its sides pass driving straight on); negative: in the way
            outside = max(floor['left'] - side, side - floor['right'])
            result['outside_track_cm'] = round(outside, 1)
            result['in_the_way'] = bool(outside < TRACK_MARGIN_CM and (
                floor['car_height'] is None or result['height_cm'] < floor['car_height'] + 1))
        if floor is not None:  # the car turns about its middle, the camera is ahead of it
            across = side + floor['offset']
            result['turn_deg'] = round(math.degrees(math.atan2(across, distance + floor['ahead'])), 1)
        if x2 is not None and result.get('distance_from') != 'width':
            result['width_cm'] = round(abs(x2 - x) * distance / f, 1)
        return result

    @app.route('/stop', methods=['GET', 'POST'])
    def stop():
        interrupt.set()
        ensure_robot()
        send({'N': 100})
        logger.info('simple api: stop')
        return jsonify({'valid': True})

    @app.route('/camera', methods=['GET', 'POST'])
    def camera_settings():
        """Read the camera's picture settings, or change some (kept until this server restarts; for good:
        config stream.controls)."""
        changes = {}
        for var, (low, high) in CAMERA_SETTINGS.items():
            if request.args.get(var, '') != '':
                changes[var] = int_arg(var, None, low, high)
        try:
            for var, val in changes.items():
                camera.set_control(var, val)
            board = camera.settings()
        except ConnectionError as e:
            raise Failed(f'camera board: {e}', 503)
        result = {'valid': True, **{k: board.get(k) for k in CAMERA_SETTINGS}}
        if changes:
            result['changed'] = changes
            logger.info('simple api: camera %s', changes)
        return jsonify(result)

    @app.route('/range')
    def get_range():
        ensure_robot()
        cm = robot.fresh_range()
        if cm is None:
            raise Failed('no distance report from the car (UNO firmware without the distance sensor?)', 503)
        if cm < 0:
            raise Failed('the car has no distance sensor (no echo)', 404)
        result = {'valid': True, 'range_cm': cm, 'heading_deg': robot.heading()}
        if cm == 0:
            result['note'] = 'nothing within about 4 m (or a surface at a slant that sends the echo away)'
        return jsonify(result)

    @app.route('/led', methods=['GET', 'POST'])
    def led():
        value = request.args.get('color') or request.args.get('colour') or request.args.get('mode', '')
        brightness = request.args.get('brightness', '')
        commands = []
        try:
            if value:
                commands.append(led_command(value))
            if brightness:
                commands.append(led_brightness_command(brightness))
        except ValueError as e:
            raise Failed(str(e))
        if not commands:
            raise Failed('give mode=off|status, color=rrggbb and/or brightness=1..255')
        ensure_robot()
        for command in commands:
            tag = f'led{next(led_ids)}'
            since = time.time()
            try:
                send({**command, 'H': tag})
            except ConnectionError as e:
                raise lost(e)
            until = time.monotonic() + 1.5
            answer = None
            while answer is None and time.monotonic() < until:
                time.sleep(0.05)
                answer = reply_to(tag, since)
            if answer is None:
                raise Failed('the car did not answer (older UNO firmware without LED control?)', 504)
            if answer != 'ok':
                raise Failed(f'the car refused: {answer}', 502)
        logger.info('simple api: led %s brightness %s', value, brightness)
        result = {'valid': True}
        if value:
            result['led'] = value.strip().lower()
        if brightness:
            result['brightness'] = int(brightness)
        return jsonify(result)

    if servo:
        @app.route('/look', methods=['GET', 'POST'])
        def look():
            angle = int_arg('angle', 90, 0, 180)
            ensure_robot()
            send({'N': 5, 'D1': 1, 'D2': angle})
            time.sleep(0.4)  # let the servo get there before the next photo
            logger.info('simple api: look %d', angle)
            return jsonify({'valid': True, 'angle': angle})
