"""Fake robot car for the tests: ESP32 TCP relay (heartbeats, replies) + MJPEG camera + /control.

usage: fakecar.py CAR_PORT CAM_PORT CTRL_PORT [--blackhole] [--fps N]
Prints one line per event: <t> <kind> <detail>
The camera follows /control?var=framesize (frames of that size, as JPEG headers say).
Answers N:131 (settings) with fixed values; {"N":999} makes it say {ready} (UNO restarted).
The car reports a heading that follows its N:120 turns, and bumps into something ({blocked})
0.2 s after a drive command with speed 77, twisting by BUMP_TWIST degrees (a hit on its right side), and
stops for its distance sensor ({blocked}{B_range}, no twist) 0.2 s after one with speed 76. The distance
sensor reads RANGE_CM. While it drives, the camera's picture changes (a bar
moving across), except at speed 78: then it is stuck against a wall and the picture stays the same.
Standing still, the camera shows a small room: a chequered target 20 cm wide at x 60, y 200 cm (y along
heading 0, x to its right), seen from where the car is. The car moves by a speed model (soft start 1 PWM
step per 4 ms, v = 0.3 cm/s * (pwm - 40)) and logs "world <x> <y> <heading>" after each stop.
"""
import io
import json
import math
import os
import random
import socket
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image, ImageDraw

T0 = time.monotonic()
args = sys.argv[1:]
CAR, CAM, CTRL = map(int, args[:3])
BLACKHOLE = '--blackhole' in args
FPS = float(args[args.index('--fps') + 1]) if '--fps' in args else 5
BOUNDARY = b'123456789000000000000987654321'


def log(kind, detail=''):
    print(f'{time.monotonic() - T0:7.3f} {kind} {detail}', flush=True)


def handle_car(conn):
    global driving
    log('car-connected')
    if BLACKHOLE:
        time.sleep(3600)
        return
    conn.settimeout(0.05)
    buf, begin = '', True
    hb_ok, hb_missed, last_hb = False, 0, time.monotonic()
    pending_reply = ''
    turns = []  # (due, tag, degrees, sign, start) of N:120 turns: answered when done or (angle so far) ended by a new command
    heading = world['heading']
    bump_at = None
    bump_by = 'push'
    motion = {'dir': 0, 'target': 0, 'pwm': 0.0, 't': time.monotonic()}
    while True:
        step_world(motion, heading)
        try:
            data = conn.recv(1024)
            if not data:
                log('car-client-closed')
                break
            for c in data.decode():
                if begin and c == '{':
                    begin = False
                if not begin and c != ' ':
                    buf += c
                if not begin and c == '}':
                    begin = True
                    if buf == '{Heartbeat}':
                        hb_ok = True
                        pending_reply += '{V_7.62}{Y_%d}{D_%d}' % (heading, RANGE_CM)  # battery, heading, distance
                    else:
                        log('cmd', buf)
                        try:
                            cmd = json.loads(buf)
                        except ValueError:
                            cmd = {}
                        h = cmd.get('H')
                        if cmd.get('N') in (100, 102, 120):
                            for _, tag, deg, sign, start in turns:  # as the UNO: an ended turn answers with the angle so far
                                part = min(deg - 1, int((time.monotonic() - start) * 200))
                                pending_reply += '{%s_%d}' % (tag, part)
                                heading = (heading + sign * part) % 360
                                world['heading'] = heading
                            turns.clear()
                            bump_at = None
                        if cmd.get('N') in (100, 120) or (cmd.get('N') == 102 and (cmd.get('D1') == 9 or not cmd.get('D2'))):
                            if driving:
                                log('world', '%.1f %.1f %d' % (world['x'], world['y'], heading))
                            driving = 0
                            motion.update(target=0, pwm=0.0)
                        elif cmd.get('N') == 102:
                            driving = cmd.get('D2', 0)
                            motion.update(dir=cmd.get('D1'), target=driving)
                        if cmd.get('N') == 102 and cmd.get('D2') in (76, 77):
                            bump_at = time.monotonic() + 0.2
                            bump_by = 'range' if cmd.get('D2') == 76 else 'push'
                        if cmd.get('N') == 120:  # turn: ~200 deg/s, ends 1 degree short
                            deg = cmd.get('D2', 0)
                            turns.append((time.monotonic() + deg / 200 + 0.3, h, deg, 1 if cmd.get('D1') == 4 else -1,
                                          time.monotonic()))
                        elif cmd.get('N') == 22:  # line sensor: a value per side
                            pending_reply += '{%s_%d}' % (h, 160 + cmd.get('D1', 0))
                        elif cmd.get('N') == 23:
                            pending_reply += '{%s_false}' % h
                        elif cmd.get('N') == 131:  # settings readout
                            pending_reply += '{%s_580,-1,0,20,10,12,500,0,0,1,40,0,10,15}' % h
                        elif cmd.get('N') == 21:  # distance sensor
                            pending_reply += '{%s_%d}' % (h, RANGE_CM)
                        elif (cmd.get('N') == 132 and cmd.get('D1') not in (0, 1, 2)) or (
                                cmd.get('N') == 133 and not 1 <= cmd.get('D1', 0) <= 255):
                            pending_reply += '{%s_bad}' % h
                        elif cmd.get('N') == 998:  # test hook: the car is put back to the start
                            world.update(x=0.0, y=0.0, heading=0)
                            heading = 0
                            pending_reply += '{ok}'
                        elif cmd.get('N') == 999:  # test hook: the UNO restarts
                            pending_reply += '{ready}'
                        else:
                            pending_reply += '{' + h + '_ok}' if h else '{ok}'
                    buf = ''
        except socket.timeout:
            pass
        for t in [t for t in turns if t[0] <= time.monotonic()]:
            turns.remove(t)
            pending_reply += '{%s_%d}' % (t[1], t[2] - 1)
            heading = (heading + t[3] * (t[2] - 1)) % 360
            world['heading'] = heading
            log('world', '%.1f %.1f %d' % (world['x'], world['y'], heading))
        if bump_at is not None and bump_at <= time.monotonic():
            bump_at = None
            if bump_by == 'push':
                heading = (heading + BUMP_TWIST) % 360  # hit on the right side going forward: it turns right
                world['heading'] = heading
            log('bump', bump_by)
            pending_reply += '{blocked}{B_%s}' % bump_by
        if time.monotonic() - last_hb > 1:
            # glue the heartbeat and pending replies into one packet on purpose
            conn.sendall(('{Heartbeat}' + pending_reply).encode())
            pending_reply = ''
            hb_missed = 0 if hb_ok else hb_missed + 1
            hb_ok = False
            last_hb = time.monotonic()
            if hb_missed > 3:
                log('car-heartbeat-lost')
                break
        elif pending_reply:
            conn.sendall(pending_reply.encode())
            pending_reply = ''
    log('car-stop', '{"N":100}')
    driving = 0
    conn.close()


def car_server():
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(('127.0.0.1', CAR))
    s.listen()
    while True:
        conn, _ = s.accept()
        threading.Thread(target=handle_car, args=(conn,), daemon=True).start()


# a valid-looking JPEG whose bytes contain a header end and the boundary
TRICKY = b'\xff\xd8' + b'\r\n\r\n--' + BOUNDARY + b'\r\nContent-Type: image/jpeg\r\n\r\n' + b'x' * 5000 + b'\xff\xd9'
FRAME_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'server', 'assets', 'dummy-800x600.jpg')
with open(FRAME_PATH, 'rb') as f:
    REAL = f.read()
SIZES = {6: (320, 240), 10: (640, 480), 11: (800, 600), 15: (1600, 1200)}
framesize = 11
driving = 0  # speed of the last drive command, 0: standing
world = {'x': 0.0, 'y': 0.0, 'heading': 0}
BUMP_TWIST = 15
quality = 10  # the camera board's JPEG quality (/control var=quality)
RANGE_CM = 87
TARGET = (60.0, 200.0, 20.0, 30.0)  # x, y, width, height in cm
FOCAL = 400 / math.tan(math.radians(30))  # 60 degrees across, 800 px
K, P0 = 0.3, 40  # cm/s per PWM step above P0


def step_world(motion, heading):
    """Move the fake car: soft start like the UNO, v = K * (pwm - P0); stuck at speed 78."""
    now = time.monotonic()
    dt, motion['t'] = now - motion['t'], now
    if motion['target'] <= 0:
        return
    motion['pwm'] = min(motion['target'], motion['pwm'] + dt / 0.004)
    v = K * max(0.0, motion['pwm'] - P0)
    if motion['target'] == 78 or motion['dir'] not in (1, 2, 5, 6, 7, 8):
        return
    if motion['dir'] in (5, 6, 7, 8):  # curves: one side at half speed
        v = K * max(0.0, motion['pwm'] * 0.75 - P0)
    sign = -1 if motion['dir'] in (2, 6, 8) else 1
    world['x'] += sign * v * dt * math.sin(math.radians(heading))
    world['y'] += sign * v * dt * math.cos(math.radians(heading))


BACKGROUND = Image.new('RGB', (800, 600), (70, 70, 70))
_draw = ImageDraw.Draw(BACKGROUND)
_rnd = random.Random(3)
for _ in range(90):
    _x, _y, _c = _rnd.randrange(800), _rnd.randrange(600), _rnd.randrange(40, 180)
    _draw.rectangle([_x, _y, _x + _rnd.randrange(10, 50), _y + _rnd.randrange(10, 50)], fill=(_c, _c, _c))
_scene_cache = {}


def scene_box():
    """Where the target is in the picture (x1, y1, x2, y2), or None if out of view."""
    tx, ty, tw, th = TARGET
    dx, dy = tx - world['x'], ty - world['y']
    d = math.hypot(dx, dy)
    rel = (math.degrees(math.atan2(dx, dy)) - world['heading'] + 180) % 360 - 180
    if abs(rel) > 40 or d < 5:
        return None
    cx = 400 + FOCAL * math.tan(math.radians(rel))
    w = tw * FOCAL / d
    return (cx - w / 2, 300 - FOCAL * (th - 2) / d, cx + w / 2, 300 + FOCAL * 2 / d)


def scene_frame():
    box = scene_box()
    key = None if box is None else tuple(round(v) for v in box)
    if key not in _scene_cache:
        img = BACKGROUND.copy()
        if box is not None:
            d = ImageDraw.Draw(img)
            x1, y1, x2, y2 = box
            d.rectangle([x1, y1, x2, y2], fill=(220, 40, 40))
            for i in range(4):
                for j in range(6):
                    if (i + j) % 2:
                        d.rectangle([x1 + i * (x2 - x1) / 4, y1 + j * (y2 - y1) / 6, x1 + (i + 1) * (x2 - x1) / 4,
                                     y1 + (j + 1) * (y2 - y1) / 6], fill=(20, 20, 160))
        out = io.BytesIO()
        img.save(out, 'JPEG', quality=80)
        _scene_cache.clear()
        _scene_cache[key] = out.getvalue()
    return _scene_cache[key]


def bar_frame(i):
    """800x600 JPEG with a white bar at a place that moves with i: what a driving car sees."""
    img = Image.new('RGB', (800, 600), (40, 40, 40))
    x = (i * 70) % 800
    ImageDraw.Draw(img).rectangle([x, 100, x + 120, 500], fill=(230, 230, 230))
    out = io.BytesIO()
    img.save(out, 'JPEG', quality=70)
    return out.getvalue()


MOVING = [bar_frame(i) for i in range(12)]


def sized_frame(width, height):
    """A JPEG-looking frame whose start-of-frame segment says width x height."""
    sof = b'\xff\xc0' + struct.pack('>HBHHB', 11, 8, height, width, 1) + b'\x01\x11\x00'
    return b'\xff\xd8' + sof + b'x' * 3000 + b'\xff\xd9'


class Cam(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        global quality
        if self.path.startswith('/status'):
            body = json.dumps({'framesize': 11, 'quality': quality, 'reset_reason': 'brownout', 'uptime_s': 42,
                               'rssi': -50, 'tx_power_dbm': 13.0}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith('/control'):
            log('control', self.path)
            if 'var=quality' in self.path:
                quality = int(self.path.rsplit('val=', 1)[1])
            if 'var=framesize' in self.path:
                global framesize
                framesize = int(self.path.rsplit('val=', 1)[1])
            self.send_response(200)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header('Content-Type', 'multipart/x-mixed-replace;boundary=' + BOUNDARY.decode())
        self.end_headers()
        n = 0
        try:
            while True:
                if framesize != 11:
                    frame = sized_frame(*SIZES[framesize])
                elif n % 4 == 1:
                    frame = TRICKY
                elif driving and driving != 78:
                    frame = MOVING[n % len(MOVING)]
                elif driving:
                    frame = REAL
                else:
                    frame = scene_frame()
                self.wfile.write(b'Content-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n' % len(frame))
                self.wfile.write(frame)
                self.wfile.write(b'\r\n--' + BOUNDARY + b'\r\n')
                self.wfile.flush()
                n += 1
                time.sleep(1 / FPS)
        except (BrokenPipeError, ConnectionResetError):
            log('cam-client-closed', f'after {n} frames')


threading.Thread(target=car_server, daemon=True).start()
for port in {CAM, CTRL}:
    threading.Thread(target=ThreadingHTTPServer(('127.0.0.1', port), Cam).serve_forever, daemon=True).start()
log('ready', f'car {CAR} cam {CAM} ctrl {CTRL} blackhole={BLACKHOLE}')
while True:
    time.sleep(1)
