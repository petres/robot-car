"""Fake robot car for the tests: ESP32 TCP relay (heartbeats, replies) + MJPEG camera + /control.

usage: fakecar.py CAR_PORT CAM_PORT CTRL_PORT [--blackhole] [--fps N]
Prints one line per event: <t> <kind> <detail>
The camera follows /control?var=framesize (frames of that size, as JPEG headers say).
Answers N:131 (settings) with fixed values; {"N":999} makes it say {ready} (UNO restarted).
The car reports a heading that follows its N:120 turns, and bumps into something ({blocked})
0.2 s after a drive command with speed 77.
"""
import json
import os
import socket
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

T0 = time.monotonic()
args = sys.argv[1:]
CAR, CAM, CTRL = map(int, args[:3])
BLACKHOLE = '--blackhole' in args
FPS = float(args[args.index('--fps') + 1]) if '--fps' in args else 5
BOUNDARY = b'123456789000000000000987654321'


def log(kind, detail=''):
    print(f'{time.monotonic() - T0:7.3f} {kind} {detail}', flush=True)


def handle_car(conn):
    log('car-connected')
    if BLACKHOLE:
        time.sleep(3600)
        return
    conn.settimeout(0.05)
    buf, begin = '', True
    hb_ok, hb_missed, last_hb = False, 0, time.monotonic()
    pending_reply = ''
    turns = []  # (due, tag, degrees, sign, start) of N:120 turns: answered when done or (angle so far) ended by a new command
    heading = 0
    bump_at = None
    while True:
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
                        pending_reply += '{V_7.62}{Y_%d}' % heading  # the UNO's answer: battery, heading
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
                            turns.clear()
                            bump_at = None
                        if cmd.get('N') == 102 and cmd.get('D2') == 77:
                            bump_at = time.monotonic() + 0.2
                        if cmd.get('N') == 120:  # turn: ~200 deg/s, ends 1 degree short
                            deg = cmd.get('D2', 0)
                            turns.append((time.monotonic() + deg / 200 + 0.3, h, deg, 1 if cmd.get('D1') == 4 else -1,
                                          time.monotonic()))
                        elif cmd.get('N') == 22:  # line sensor: a value per side
                            pending_reply += '{%s_%d}' % (h, 160 + cmd.get('D1', 0))
                        elif cmd.get('N') == 23:
                            pending_reply += '{%s_false}' % h
                        elif cmd.get('N') == 131:  # settings readout
                            pending_reply += '{%s_580,-1,0,20,10,12,500,0,0,1,40}' % h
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
        if bump_at is not None and bump_at <= time.monotonic():
            bump_at = None
            log('bump')
            pending_reply += '{blocked}'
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


def sized_frame(width, height):
    """A JPEG-looking frame whose start-of-frame segment says width x height."""
    sof = b'\xff\xc0' + struct.pack('>HBHHB', 11, 8, height, width, 1) + b'\x01\x11\x00'
    return b'\xff\xd8' + sof + b'x' * 3000 + b'\xff\xd9'


class Cam(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith('/status'):
            body = json.dumps({'framesize': 11, 'reset_reason': 'brownout', 'uptime_s': 42,
                               'rssi': -50, 'tx_power_dbm': 13.0}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith('/control'):
            log('control', self.path)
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
                frame = (TRICKY if n % 2 else REAL) if framesize == 11 else sized_frame(*SIZES[framesize])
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
