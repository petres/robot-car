"""Reads the ESP32's MJPEG stream (port 81) in a thread and keeps the latest frame."""
import logging
import os
import threading
import time

import requests

logger = logging.getLogger('camera')

DUMMY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'dummy-800x600.jpg')
JPEG_START = b'\xff\xd8'
MAX_BUFFER = 2_000_000  # resynchronise if no frame boundary shows up in this many bytes


def read_dummy():
    with open(DUMMY_PATH, 'rb') as f:
        return f.read()


def parse_part(buf, boundary):
    """Take one part off the front of an MJPEG buffer.

    Returns (jpeg or None, bytes consumed); (None, 0) means "wait for more data".
    Uses Content-Length when the part has one (the ESP32 firmware sends it), so
    frame bytes that happen to look like a header end or boundary do not cut a frame.
    The ESP32 sends its first frame without a leading boundary, so the header block
    may or may not start with one.
    """
    header_end = buf.find(b'\r\n\r\n')
    if header_end < 0:
        return None, 0
    body_start = header_end + 4
    length = None
    for line in bytes(buf[:header_end]).split(b'\r\n'):
        name, _, value = line.partition(b':')
        if name.strip().lower() == b'content-length':
            try:
                length = int(value.strip())
            except ValueError:
                pass
    if length is not None:
        if len(buf) < body_start + length:
            return None, 0
        frame = bytes(buf[body_start:body_start + length])
        consumed = body_start + length
    else:
        nxt = buf.find(b'--' + boundary, body_start)
        if nxt < 0:
            return None, 0
        frame = bytes(buf[body_start:nxt]).rstrip(b'\r\n')
        consumed = nxt
    return (frame if frame.startswith(JPEG_START) else None), consumed


class Camera:
    def __init__(self, url, control_url=None, rotate180=False, controls=None, connect_timeout=3.0, read_timeout=5.0):
        self.url = url
        self.control_url = control_url
        self.rotate180 = rotate180
        self.controls = dict(controls or {})  # sensor settings for /control, e.g. {"gainceiling": 4}
        self.timeout = (connect_timeout, read_timeout)

        self.dummy = read_dummy()
        self._cond = threading.Condition()
        self._frame = self.dummy
        self._frame_id = 0
        self._frame_time = None

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._stop.set()
        self._response = None
        self._thread = None

    def is_streaming(self):
        t = self._frame_time
        return t is not None and time.monotonic() - t < 2

    def get_frame(self):
        return self._frame

    def wait_frame(self, last_id, timeout):
        """The next frame after `last_id`, or the current one after `timeout` seconds."""
        with self._cond:
            self._cond.wait_for(lambda: self._frame_id != last_id, timeout)
            return self._frame, self._frame_id

    def _publish(self, frame, streaming=True):
        with self._cond:
            self._frame = frame
            self._frame_id += 1
            self._frame_time = time.monotonic() if streaming else None
            self._cond.notify_all()

    def connect(self):
        with self._lock:
            if self.is_streaming():
                logger.info('not connecting, already streaming')
                return
            self._disconnect_locked()
            logger.info('connecting to stream %s', self.url)
            try:
                response = requests.get(self.url, stream=True, timeout=self.timeout)
            except requests.RequestException as e:
                logger.warning('connecting failed: %s', e)
                raise ConnectionError(f'camera {self.url}: {e}') from e
            content_type = response.headers.get('content-type', '')
            if response.status_code != 200 or 'boundary=' not in content_type:
                response.close()
                m = f'camera {self.url}: HTTP {response.status_code}, content-type {content_type!r}'
                logger.warning(m)
                raise ConnectionError(m)
            boundary = content_type.split('boundary=', 1)[1].split(';')[0].strip().strip('"').encode()
            if boundary.startswith(b'--'):
                boundary = boundary[2:]
            stop = threading.Event()
            self._response, self._stop = response, stop
            self._thread = threading.Thread(target=self._recv_loop, args=(response, boundary, stop),
                                            name='camera-recv', daemon=True)
            self._thread.start()
        self._apply_controls()

    def board_status(self):
        """Reset reason, uptime, Wi-Fi signal and TX power of the camera board (its /status on port 80)."""
        if not self.control_url:
            raise ConnectionError('no control port configured')
        url = self.control_url.rsplit('/', 1)[0] + '/status'
        try:
            r = requests.get(url, timeout=2)
            r.raise_for_status()
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            raise ConnectionError(f'camera board {url}: {e}') from e
        return {k: data.get(k) for k in ('reset_reason', 'uptime_s', 'rssi', 'tx_power_dbm')}

    def _apply_controls(self):
        """Rotation by 180° (vertical + horizontal flip) and the configured sensor settings, sent to the
        camera on each connect (it forgets them when it restarts)."""
        settings = {'vflip': 1, 'hmirror': 1} if self.rotate180 else {}
        settings.update(self.controls)
        if not self.control_url:
            return
        for var, val in settings.items():
            try:
                r = requests.get(self.control_url, params={'var': var, 'val': val}, timeout=2)
                if r.status_code != 200:
                    logger.warning('setting %s failed: HTTP %s', var, r.status_code)
            except requests.RequestException as e:
                logger.warning('setting %s failed: %s', var, e)

    def disconnect(self):
        with self._lock:
            self._disconnect_locked()

    def _disconnect_locked(self):
        self._stop.set()
        if self._response is not None:
            self._response.close()  # unblocks the reading thread
        if self._thread is not None:
            self._thread.join(timeout=2)
            if self._thread.is_alive():
                logger.warning('camera thread did not stop')
            logger.info('disconnected')
        self._response = None
        self._thread = None
        self._publish(self.dummy, streaming=False)

    def _recv_loop(self, response, boundary, stop):
        buf = bytearray()
        try:
            for chunk in response.iter_content(4096):
                if stop.is_set():
                    break
                buf += chunk
                while True:
                    frame, consumed = parse_part(buf, boundary)
                    if not consumed:
                        break
                    del buf[:consumed]
                    if frame is not None:
                        self._publish(frame)
                if len(buf) > MAX_BUFFER:
                    logger.warning('no frame in %d bytes, resynchronising', len(buf))
                    buf.clear()
            else:
                if not stop.is_set():
                    logger.warning('camera closed the stream')
        except Exception as e:
            if not stop.is_set():
                logger.warning('camera stream failed: %s', e)
        finally:
            ended_by_itself = not stop.is_set()
            stop.set()
            response.close()
            if ended_by_itself and self._stop is stop:
                self._publish(self.dummy, streaming=False)
