"""TCP link to the car's ESP32, which relays `{...}` messages to the UNO over serial.

The ESP32 sends `{Heartbeat}` every second and drops the connection (and stops the
car with `{"N":100}`) when it misses 3 of ours. That only covers this server going
away, not the browser, so a dead-man switch here stops the car when the browser that
last sent a driving command stops pinging.

Per-car UNO settings (config "uno": gyro gain and direction, straight hold, bump checks) are
sent after connecting and again whenever the UNO says {ready} (it restarted and lost them).
"""
import itertools
import json
import logging
import queue
import re
import socket
import threading
import time
from collections import deque

logger = logging.getLogger('robot')

HEARTBEAT = '{Heartbeat}'
STOP = '{"N":100}'  # firmware: clear all functions, standby
VOLTAGE_PREFIX = '{V_'  # our UNO firmware answers each heartbeat with the battery voltage: {V_7.62}
HEADING_PREFIX = '{Y_'  # ... and the gyro heading, degrees clockwise 0..359: {Y_270}
RANGE_PREFIX = '{D_'    # ... and the distance sensor, cm ahead: {D_37} (0 nothing within ~4 m, -1 no sensor)
BLOCKED = '{blocked}'   # the UNO stopped by itself: it bumped into something
READY = '{ready}'       # the UNO (re)started
SETTINGS_TAG = re.compile(r'^\{(cfg\d+)_(.*)\}$')  # answers to the settings, tagged cfg<n>
SETTING_TIMEOUT = 2.0   # s per setting (N:125 blocks the UNO for about 0.7 s)

MOVING_COMMANDS = {1, 2, 3, 4, 102, 120}  # motor control, car control, rocker, turn by an angle
STOPPING_COMMANDS = {100, 110}
ROCKER_STOP = 9

MAX_PARTIAL = 1024  # drop an unterminated message longer than this


def parse_command(message):
    """The command as a dict, or None for text that is not a JSON object."""
    try:
        cmd = json.loads(message)
    except (TypeError, ValueError):
        return None
    return cmd if isinstance(cmd, dict) else None


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def moving_after(cmd):
    """True if the command makes the car drive, False if it stops it, None if neither."""
    if cmd is None:
        return None
    n = _as_int(cmd.get('N'))
    if n in STOPPING_COMMANDS:
        return False
    if n == 102:
        return not (_as_int(cmd.get('D1')) == ROCKER_STOP or _as_int(cmd.get('D2')) == 0)
    if n in MOVING_COMMANDS:
        return True
    return None


UNO_KEYS = {'gyro_gain', 'gyro_sign', 'gyro_range', 'gyro_rest', 'straight_kp', 'straight_ki',
            'push_deg', 'push_ms', 'impact_g', 'led', 'led_brightness', 'range_stop_cm'}
LED_MODES = {'off': 0, 'status': 1}  # N:132 D1; 2: fixed colour D2 = 0xRRGGBB


def led_command(value):
    """N:132 for "off", "status" or a colour "#rrggbb" / "rrggbb". Raises ValueError."""
    text = str(value).strip().lower()
    if text in LED_MODES:
        return {'N': 132, 'D1': LED_MODES[text]}
    colour = text.removeprefix('#')
    if len(colour) == 6 and all(c in '0123456789abcdef' for c in colour):
        return {'N': 132, 'D1': 2, 'D2': int(colour, 16)}
    raise ValueError(f'LED must be off, status or a colour like #ff8000, got {value!r}')


def led_brightness_command(value):
    """N:133 for an LED brightness 1..255 (the UNO starts with 10). Raises ValueError."""
    try:
        level = int(value)
    except (TypeError, ValueError):
        level = 0
    if not 1 <= level <= 255:
        raise ValueError(f'LED brightness must be 1 to 255, got {value!r}')
    return {'N': 133, 'D1': level}


def uno_settings(uno):
    """UNO commands for the config's "uno" section, as (name, command) in sending order.

    gyro_gain (N:126, x100, EEPROM), gyro_sign 1/-1/0 = learn (N:129, EEPROM), gyro_range 0..3 (N:124),
    straight_kp / straight_ki (N:130, x10), push_deg / push_ms (N:128), impact_g (N:121, x10; 0 off),
    led off / status / #rrggbb (N:132; the UNO starts with it off), led_brightness 1..255 (N:133, 10),
    range_stop_cm 0..200 (N:134: driving forward, stop when the distance sensor reads closer; 0 off), gyro_rest (N:125, raw reading / 100 at rest; last: it blocks the UNO for ~0.7 s and needs the car
    standing still). Unknown keys raise ValueError, so a typo does not go unnoticed.
    """
    uno = uno or {}
    unknown = set(uno) - UNO_KEYS
    if unknown:
        raise ValueError(f'unknown "uno" settings: {", ".join(sorted(unknown))} (known: {", ".join(sorted(UNO_KEYS))})')
    commands = []
    if 'gyro_range' in uno:
        commands.append(('gyro_range', {'N': 124, 'D1': int(uno['gyro_range'])}))
    if 'gyro_gain' in uno:
        commands.append(('gyro_gain', {'N': 126, 'D1': round(float(uno['gyro_gain']) * 100)}))
    if 'gyro_sign' in uno:
        sign = int(uno['gyro_sign'])
        if sign not in (-1, 0, 1):
            raise ValueError(f'gyro_sign must be 1, -1 or 0 (learn), got {sign}')
        commands.append(('gyro_sign', {'N': 129, 'D1': sign}))
    if 'straight_kp' in uno or 'straight_ki' in uno:
        commands.append(('straight', {'N': 130, 'D1': round(float(uno.get('straight_kp', 2)) * 10),
                                      'D2': round(float(uno.get('straight_ki', 0)) * 10)}))
    if 'push_deg' in uno or 'push_ms' in uno:
        commands.append(('push', {'N': 128, 'D1': int(uno.get('push_deg', 10)), 'D2': int(uno.get('push_ms', 400))}))
    if 'impact_g' in uno:
        commands.append(('impact', {'N': 121, 'D1': round(float(uno['impact_g']) * 10)}))
    if 'led' in uno:
        commands.append(('led', led_command(uno['led'])))
    if 'led_brightness' in uno:
        commands.append(('led_brightness', led_brightness_command(uno['led_brightness'])))
    if 'range_stop_cm' in uno:
        cm = int(uno['range_stop_cm'])
        if not 0 <= cm <= 200:
            raise ValueError(f'range_stop_cm must be 0 (off) to 200, got {cm}')
        commands.append(('range_stop', {'N': 134, 'D1': cm}))
    if 'gyro_rest' in uno:
        commands.append(('gyro_rest', {'N': 125, 'D1': int(uno['gyro_rest'])}))
    return commands


SETTINGS_FIELDS = ('gyro_gain', 'gyro_sign', 'gyro_learning', 'straight_kp', 'straight_ki', 'push_deg', 'push_ms',
                   'impact_g', 'gyro_rest', 'gyro_range', 'turn_coast_ms', 'led', 'led_brightness',  # led*: since 2026-12-06
                   'range_stop_cm')  # since 2026-12-07
SETTINGS_SCALE = {'gyro_gain': 100, 'straight_kp': 10, 'straight_ki': 10, 'impact_g': 10}


def parse_settings(value):
    """The UNO's N:131 answer as a dict (None if it does not look like one)."""
    try:
        numbers = [int(v) for v in value.split(',')]
    except (AttributeError, ValueError):
        return None
    if len(numbers) not in (len(SETTINGS_FIELDS) - 3, len(SETTINGS_FIELDS) - 1, len(SETTINGS_FIELDS)):  # older firmware
        return None
    out = {}
    for name, n in zip(SETTINGS_FIELDS, numbers):
        out[name] = n / SETTINGS_SCALE[name] if name in SETTINGS_SCALE else n
    out['gyro_learning'] = bool(out['gyro_learning'])
    if 'led' in out:
        out['led'] = {0: 'off', 1: 'status', 2: 'colour'}.get(out['led'], out['led'])
    return out


def split_messages(buffer):
    """Split received text into complete `{...}` messages and the unfinished rest.

    Mirrors the ESP32: a message starts at `{` and ends at the next `}`; text
    outside braces is ignored.
    """
    messages = []
    while True:
        start = buffer.find('{')
        if start < 0:
            return messages, ''
        end = buffer.find('}', start)
        if end < 0:
            rest = buffer[start:]
            return messages, rest if len(rest) <= MAX_PARTIAL else ''
        messages.append(buffer[start:end + 1])
        buffer = buffer[end + 1:]


class Robot:
    def __init__(self, host, port, heartbeat_period=1.0, alive_timeout=2.5,
                 deadman_timeout=1.0, connect_timeout=3.0, uno=None):
        self.settings = uno_settings(uno)
        self.host = host
        self.port = port
        self.heartbeat_period = heartbeat_period
        self.alive_timeout = alive_timeout
        self.deadman_timeout = deadman_timeout
        self.connect_timeout = connect_timeout

        self._lock = threading.Lock()        # connect/disconnect
        self._state_lock = threading.Lock()  # seq, pings, moving
        self._sock = None
        self._stop = threading.Event()
        self._stop.set()
        self._threads = []
        self._send_q = queue.Queue()

        self._last_heartbeat = None
        self._seq = {}      # client -> last accepted sequence number
        self._pings = {}    # client -> monotonic time of last ping or command
        self._driver = None  # client that sent the last driving command
        self._moving = False

        self.received = deque(maxlen=50)
        self.deadman_stops = 0
        self._battery = None  # (volts, monotonic time)
        self._heading = None  # (degrees, monotonic time)
        self._heading_cond = threading.Condition()
        self._range = None    # (cm, monotonic time)
        self.stopped_at = 0.0  # monotonic time the car was last told to stop (or stopped by itself)

        self.uno_restarts = 0     # {ready} seen while connected
        self._settings_state = {'state': 'none' if not self.settings else 'pending'}
        self._settings_run = 0    # a newer run ends an older one
        self._tags = itertools.count(1)
        self._replies = {}        # cfg<n> -> answer
        self._reply_cond = threading.Condition()

    # -- state ------------------------------------------------------------

    def is_connected(self):
        return self._sock is not None and not self._stop.is_set()

    def is_alive(self):
        last = self._last_heartbeat
        return self.is_connected() and last is not None and time.monotonic() - last < self.alive_timeout

    def is_moving(self):
        return self._moving

    def status(self):
        return {
            'is_alive': self.is_alive(),
            'is_connected': self.is_connected(),
            'moving': self._moving,
            'deadman_stops': self.deadman_stops,
            'battery_v': self.battery_voltage(),
            'heading_deg': self.heading(),
            'range_cm': self.range_cm(),
            'uno_settings': dict(self._settings_state),
            'uno_restarts': self.uno_restarts,
        }

    def battery_voltage(self):
        """Latest battery voltage reported by the UNO (None if none in the last 5 s)."""
        b = self._battery
        return b[0] if b is not None and time.monotonic() - b[1] < 5 else None

    def heading(self):
        """Latest gyro heading, degrees clockwise 0..359 (None without gyro or report in the last 5 s)."""
        h = self._heading
        return h[0] if h is not None and time.monotonic() - h[1] < 5 else None

    def range_cm(self):
        """Latest distance ahead from the ultrasonic sensor in cm: 0 nothing within ~4 m, -1 no sensor; None without a
        report in the last 5 s (older UNO firmware)."""
        r = self._range
        return r[0] if r is not None and time.monotonic() - r[1] < 5 else None

    def fresh_range(self, timeout=0.5):
        """Ask the UNO for the distance now (it reports it with each heartbeat answer) and wait for it."""
        asked = time.monotonic()
        try:
            self._send_q.put(HEARTBEAT)
        except Exception:
            return self.range_cm()
        with self._heading_cond:
            self._heading_cond.wait_for(lambda: self._range is not None and self._range[1] >= asked, timeout)
        return self.range_cm()

    def fresh_heading(self, timeout=0.5):
        """Ask the UNO for its heading now (it reports it with each heartbeat answer) and wait for it."""
        asked = time.monotonic()
        try:
            self._send_q.put(HEARTBEAT)
        except Exception:
            return self.heading()
        with self._heading_cond:
            self._heading_cond.wait_for(lambda: self._heading is not None and self._heading[1] >= asked, timeout)
        return self.heading()

    def _set_moving(self, moving):
        """Call with _state_lock held."""
        if self._moving and not moving:
            self.stopped_at = time.monotonic()
        self._moving = moving

    # -- connection -------------------------------------------------------

    def connect(self):
        with self._lock:
            if self.is_alive():
                logger.info('not connecting, already alive')
                return
            self._disconnect_locked()
            logger.info('connecting to %s:%s', self.host, self.port)
            try:
                sock = socket.create_connection((self.host, self.port), timeout=self.connect_timeout)
            except OSError as e:
                logger.warning('connecting failed: %s', e)
                raise ConnectionError(f'car {self.host}:{self.port}: {e}') from e
            sock.settimeout(0.5)  # lets the receive thread notice a stop request

            stop = threading.Event()
            send_q = queue.Queue()
            with self._state_lock:
                self._seq.clear()
                self._pings.clear()
                self._driver = None
                self._moving = False
            self._last_heartbeat = None
            with self._reply_cond:
                self._replies.clear()  # late answers from an earlier connection
            self._sock, self._stop, self._send_q = sock, stop, send_q
            self._threads = [
                threading.Thread(target=self._recv_loop, args=(sock, stop), name='robot-recv', daemon=True),
                threading.Thread(target=self._send_loop, args=(sock, stop, send_q), name='robot-send', daemon=True),
            ]
            for t in self._threads:
                t.start()
            self._apply_settings_later('connected')

    # -- per-car settings -------------------------------------------------

    def _apply_settings_later(self, why):
        """Send the settings in a thread (they wait for the UNO's answers). Call with _lock held or from recv."""
        if not self.settings:
            return
        self._settings_run += 1
        run, stop, send_q = self._settings_run, self._stop, self._send_q
        threading.Thread(target=self._apply_settings, args=(run, stop, send_q, why), name='robot-settings',
                         daemon=True).start()

    def _request(self, stop, send_q, command, timeout):
        """Send a command tagged cfg<n> and wait for its answer; None on timeout or disconnect."""
        tag = f'cfg{next(self._tags)}'
        send_q.put(json.dumps({**command, 'H': tag}, separators=(',', ':')) + '\n')
        deadline = time.monotonic() + timeout
        with self._reply_cond:
            while tag not in self._replies and not stop.is_set():
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._reply_cond.wait(min(left, 0.2))
            return self._replies.pop(tag, None)

    def _apply_settings(self, run, stop, send_q, why):
        """One message at a time: the UNO's receive buffer holds only 64 bytes, and N:125 blocks it."""
        self._settings_state = {'state': 'pending'}
        errors = []
        for name, command in self.settings:
            if stop.is_set() or run != self._settings_run:
                return
            answer = self._request(stop, send_q, command, SETTING_TIMEOUT)
            if answer != 'ok':
                errors.append(f'{name}: {answer or "no answer (older UNO firmware?)"}')
        if stop.is_set() or run != self._settings_run:
            return
        readback = parse_settings(self._request(stop, send_q, {'N': 131}, SETTING_TIMEOUT))
        self._settings_state = {'state': 'failed' if errors else 'ok', 'errors': errors, 'uno': readback,
                                'time': time.time()}
        if errors:
            logger.warning('UNO settings (%s): %s', why, '; '.join(errors))
        else:
            logger.info('UNO settings sent (%s): %s', why, readback)

    def disconnect(self):
        with self._lock:
            self._disconnect_locked()

    def _disconnect_locked(self):
        self._stop.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)  # unblocks recv/send at once
            except OSError:
                pass
        for t in self._threads:
            t.join(timeout=2)
            if t.is_alive():
                logger.warning('thread %s did not stop', t.name)
        if sock is not None:
            sock.close()
            logger.info('disconnected')
        self._sock = None
        self._threads = []
        self._last_heartbeat = None
        self._set_moving(False)

    # -- commands from the browser ---------------------------------------

    def send(self, message, client=None, seq=None):
        """Queue a message for the car. Returns False if it was dropped as out of order."""
        if not self.is_connected():
            raise ConnectionError('car not connected')
        if not isinstance(message, str) or not message.strip():
            raise ValueError('empty message')
        moving = moving_after(parse_command(message))
        with self._state_lock:
            if client is not None and seq is not None:
                last = self._seq.get(client)
                if last is not None and seq <= last:
                    logger.info('dropping out-of-order message %s from %s (last %s): %s', seq, client, last, message)
                    return False
                self._seq[client] = seq
            self._pings[client] = time.monotonic()
            if moving is not None:
                self._set_moving(moving)
                if moving:
                    self._driver = client
            self._send_q.put(message if message.endswith('\n') else message + '\n')
        logger.info('send %s', message.strip())
        return True

    def ping(self, client=None):
        with self._state_lock:
            self._pings[client] = time.monotonic()

    def _check_deadman(self, send_q):
        with self._state_lock:
            if not self._moving:
                return
            last = self._pings.get(self._driver, 0)
            silent = time.monotonic() - last
            if silent <= self.deadman_timeout:
                return
            self._set_moving(False)
            self.deadman_stops += 1
            send_q.put(STOP)
        logger.warning('no keepalive from %s for %.1f s while driving: stopping the car', self._driver, silent)

    # -- threads ------------------------------------------------------------

    def _write(self, sock, stop, message):
        try:
            sock.sendall(message.encode())
            return True
        except OSError as e:
            if not stop.is_set():
                logger.warning('sending failed, closing connection: %s', e)
                stop.set()
            return False

    def _send_loop(self, sock, stop, send_q):
        last_heartbeat = 0.0
        while not stop.is_set():
            now = time.monotonic()
            if now - last_heartbeat >= self.heartbeat_period:
                if not self._write(sock, stop, HEARTBEAT):
                    break
                last_heartbeat = now
            self._check_deadman(send_q)
            try:
                message = send_q.get(timeout=0.05)
            except queue.Empty:
                continue
            if not self._write(sock, stop, message):
                break

    def _recv_loop(self, sock, stop):
        buffer = ''
        while not stop.is_set():
            try:
                data = sock.recv(1024)
            except socket.timeout:
                continue
            except OSError as e:
                if not stop.is_set():
                    logger.warning('receiving failed: %s', e)
                break
            if not data:
                if not stop.is_set():
                    logger.warning('car closed the connection')
                break
            messages, buffer = split_messages(buffer + data.decode(errors='replace'))
            for m in messages:
                if m == HEARTBEAT:
                    self._last_heartbeat = time.monotonic()
                elif m.startswith(VOLTAGE_PREFIX):
                    try:
                        self._battery = (float(m[len(VOLTAGE_PREFIX):-1]), time.monotonic())
                    except ValueError:
                        logger.warning('bad voltage message %s', m)
                elif m.startswith(HEADING_PREFIX):
                    try:
                        heading = (int(m[len(HEADING_PREFIX):-1]), time.monotonic())
                    except ValueError:
                        logger.warning('bad heading message %s', m)
                        continue
                    with self._heading_cond:
                        self._heading = heading
                        self._heading_cond.notify_all()
                elif m.startswith(RANGE_PREFIX):
                    try:
                        reading = (int(m[len(RANGE_PREFIX):-1]), time.monotonic())
                    except ValueError:
                        logger.warning('bad distance message %s', m)
                        continue
                    with self._heading_cond:
                        self._range = reading
                        self._heading_cond.notify_all()
                elif SETTINGS_TAG.match(m):
                    tag, value = SETTINGS_TAG.match(m).groups()
                    with self._reply_cond:
                        self._replies[tag] = value
                        self._reply_cond.notify_all()
                else:
                    if m == READY:
                        self.uno_restarts += 1
                        logger.warning('the UNO restarted ({ready}): heading back to 0, sending the settings again')
                        if self._stop is stop:
                            self._apply_settings_later('UNO restarted')
                    if m == BLOCKED:
                        logger.warning('the car bumped into something and stopped')
                        with self._state_lock:
                            self._set_moving(False)
                    logger.info('received %s', m)
                    self.received.append({'time': time.time(), 'message': m})
        stop.set()
        if self._stop is stop:
            self._last_heartbeat = None
            self._set_moving(False)
