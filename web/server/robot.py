"""TCP link to the car's ESP32, which relays `{...}` messages to the UNO over serial.

The ESP32 sends `{Heartbeat}` every second and drops the connection (and stops the
car with `{"N":100}`) when it misses 3 of ours. That only covers this server going
away, not the browser, so a dead-man switch here stops the car when the browser that
last sent a driving command stops pinging.
"""
import json
import logging
import queue
import socket
import threading
import time
from collections import deque

logger = logging.getLogger('robot')

HEARTBEAT = '{Heartbeat}'
STOP = '{"N":100}'  # firmware: clear all functions, standby
VOLTAGE_PREFIX = '{V_'  # our UNO firmware answers each heartbeat with the battery voltage: {V_7.62}

MOVING_COMMANDS = {1, 2, 3, 4, 101, 102}  # motor control, car control, mode switch, rocker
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
                 deadman_timeout=1.0, connect_timeout=3.0):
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
        }

    def battery_voltage(self):
        """Latest battery voltage reported by the UNO (None if none in the last 5 s)."""
        b = self._battery
        return b[0] if b is not None and time.monotonic() - b[1] < 5 else None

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
            self._sock, self._stop, self._send_q = sock, stop, send_q
            self._threads = [
                threading.Thread(target=self._recv_loop, args=(sock, stop), name='robot-recv', daemon=True),
                threading.Thread(target=self._send_loop, args=(sock, stop, send_q), name='robot-send', daemon=True),
            ]
            for t in self._threads:
                t.start()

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
        self._moving = False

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
                self._moving = moving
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
            self._moving = False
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
                else:
                    logger.info('received %s', m)
                    self.received.append({'time': time.time(), 'message': m})
        stop.set()
        if self._stop is stop:
            self._last_heartbeat = None
            self._moving = False
