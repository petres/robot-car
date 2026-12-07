"""Reads the ESP32's MJPEG stream (port 81) in a thread and keeps the latest frame.

Photos at another resolution switch the camera's frame size for a moment (`with camera.framesize(15)`)
and take the next frames of that size from the same stream.
"""
import logging
import os
import struct
import threading
import time
from contextlib import contextmanager

import requests

logger = logging.getLogger('camera')

DUMMY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'dummy-800x600.jpg')
JPEG_START = b'\xff\xd8'
MAX_BUFFER = 2_000_000  # resynchronise if no frame boundary shows up in this many bytes

# camera frame sizes (esp32-camera framesize_t as numbered in ESP32 Arduino core 3.x) -> JPEG width, height
FRAMESIZES = {6: (320, 240), 8: (400, 296), 10: (640, 480), 11: (800, 600), 12: (1024, 768), 13: (1280, 720),
              14: (1280, 1024), 15: (1600, 1200)}
STREAM_FRAMESIZE = 11  # 800x600, unless the config's stream.controls sets "framesize"
SETTLE_FRAMES = 2      # after a switch to another sensor mode (e.g. 1600x1200) the exposure settles over ~2 frames


def jpeg_size(jpeg):
    """(width, height) from a JPEG's start-of-frame segment, or None."""
    i = 2
    while i + 9 <= len(jpeg):
        if jpeg[i] != 0xFF:
            return None
        marker = jpeg[i + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            height, width = struct.unpack('>HH', jpeg[i + 5:i + 9])
            return width, height
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:  # segments without a length
            i += 2
            continue
        i += 2 + struct.unpack('>H', jpeg[i + 2:i + 4])[0]
    return None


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
        self.stream_framesize = int(self.controls.get('framesize', STREAM_FRAMESIZE))
        self._framesize = self.stream_framesize
        self._switched = False  # the frame size differs from the one before the last switch: let the exposure settle
        self._size_lock = threading.RLock()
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

    @contextmanager
    def framesize(self, framesize):
        """Inside: the camera sends frames of this size (FRAMESIZES); afterwards it is switched back.
        Viewers of the stream see the other size meanwhile. Raises ConnectionError if the camera refuses."""
        with self._size_lock:
            previous = self._framesize
            if framesize != previous:
                self._set_framesize(framesize)
            try:
                yield
            finally:
                if framesize != previous:
                    try:
                        self._set_framesize(previous)
                    except ConnectionError as e:
                        logger.warning('switching the frame size back failed: %s', e)

    def _set_framesize(self, framesize):
        if not self.control_url:
            raise ConnectionError('no control port configured')
        try:
            r = requests.get(self.control_url, params={'var': 'framesize', 'val': framesize}, timeout=3)
        except requests.RequestException as e:
            raise ConnectionError(f'camera frame size {framesize}: {e}') from e
        if r.status_code != 200:
            raise ConnectionError(f'camera frame size {framesize}: HTTP {r.status_code}')
        logger.info('frame size %s %s', framesize, FRAMESIZES.get(framesize))
        self._switched = FRAMESIZES.get(framesize, (0, 0))[0] > 800 or FRAMESIZES.get(self._framesize, (0, 0))[0] > 800
        self._framesize = framesize

    def set_control(self, var, val):
        """Change a sensor setting on the board now (/control) and keep it: it is sent again after each connect,
        as the board forgets it when it restarts. Raises ConnectionError."""
        if not self.control_url:
            raise ConnectionError('no control port configured')
        try:
            r = requests.get(self.control_url, params={'var': var, 'val': val}, timeout=3)
        except requests.RequestException as e:
            raise ConnectionError(f'camera {var}={val}: {e}') from e
        if r.status_code != 200:
            raise ConnectionError(f'camera {var}={val}: HTTP {r.status_code}')
        self.controls[var] = val
        logger.info('camera %s = %s', var, val)

    def settings(self):
        """The board's sensor settings (its /status). Raises ConnectionError."""
        if not self.control_url:
            raise ConnectionError('no control port configured')
        url = self.control_url.rsplit('/', 1)[0] + '/status'
        try:
            return requests.get(url, timeout=3).json()
        except (requests.RequestException, ValueError) as e:
            raise ConnectionError(f'camera board {url}: {e}') from e

    def next_frame(self, timeout=6):
        """A frame begun after this call, at the current frame size (after a switch to or from a big
        size also past the frames whose exposure still settles). None if none came within timeout."""
        with self._size_lock:
            framesize, settle = self._framesize, self._switched
            self._switched = False
        want = FRAMESIZES.get(framesize)
        skip = 1 + (SETTLE_FRAMES if settle else 0)  # 1: the frame in transfer now began before this call
        deadline = time.monotonic() + timeout
        _, frame_id = self.wait_frame(None, 0)
        good = 0
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            frame, new_id = self.wait_frame(frame_id, left)
            if new_id == frame_id:
                continue
            frame_id = new_id
            size = jpeg_size(frame)
            if size == want or (size is None and framesize == self.stream_framesize):
                good += 1
                if good > skip:
                    return frame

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
        flip = 1 if self.rotate180 else 0  # always sent: the board keeps an old flip until it restarts
        settings = {'vflip': flip, 'hmirror': flip}
        settings.update(self.controls)
        if self._framesize != self.stream_framesize:  # reconnected during a photo: the board restarted
            settings['framesize'] = self._framesize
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
