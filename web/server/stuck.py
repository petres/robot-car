"""Telling from the camera whether the car moves: a car that drives while its picture stays the same is stuck
(a head-on hit on a wall: the gyro sees no twist, so the UNO's push stop does not notice it)."""
import io
from collections import deque

from PIL import Image, ImageChops, ImageStat

THUMB = (40, 30)  # compared at this size: sensor noise averages out, any real movement still shows
GRACE_S = 1.2     # not before the car has driven this long (soft start: it creeps at first)
WINDOW_S = 1.0    # compare the picture with the one from this long ago
EVERY_S = 0.25    # look at most this often
LOW_IN_A_ROW = 2  # stuck after this many looks in a row below the threshold


def thumb(jpeg, box=None):
    """Small grey version of a JPEG (or of the part in box, x1, y1, x2, y2 in its pixels) for comparing, or
    None if it does not decode."""
    try:
        img = Image.open(io.BytesIO(jpeg))
        if box is not None:
            return img.convert('L').crop(tuple(round(v) for v in box)).resize(THUMB, Image.Resampling.BOX)
        img.draft('L', (THUMB[0] * 2, THUMB[1] * 2))  # decodes at 1/2..1/8 size: fast
        return img.convert('L').resize(THUMB, Image.Resampling.BOX)
    except Exception:
        return None


def change(a, b):
    """How different two thumbs are: mean absolute difference of the grey levels, 0..255."""
    return ImageStat.Stat(ImageChops.difference(a, b)).mean[0]


class StuckWatch:
    """Fed the newest camera frame while the car drives; feed() says True once the picture has hardly
    changed (less than `threshold`) over WINDOW_S, LOW_IN_A_ROW times in a row. threshold 0: off."""

    def __init__(self, threshold, start):
        self.threshold = threshold
        self.start = start
        self.history = deque()  # (time, thumb)
        self.last_look = 0.0
        self.low = 0
        self.last_change = None  # change over the last WINDOW_S, for the answers and the log

    def feed(self, now, jpeg):
        if self.threshold <= 0 or now - self.last_look < EVERY_S:
            return False
        self.last_look = now
        small = thumb(jpeg)
        if small is None:
            return False
        while self.history and self.history[0][0] < now - WINDOW_S - 1:
            self.history.popleft()
        old = None
        for t, picture in self.history:
            if t <= now - WINDOW_S:
                old = picture
        self.history.append((now, small))
        if old is None or now - self.start < GRACE_S:
            return False
        self.last_change = change(old, small)
        self.low = self.low + 1 if self.last_change < self.threshold else 0
        return self.low >= LOW_IN_A_ROW
