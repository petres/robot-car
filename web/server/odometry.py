"""How far the car drives (from a few measured moves in the config) and where it is (dead reckoning).

Distance model: the motors start softly, 1 PWM step per 4 ms (the UNO and the server ramp alike), and the
car moves only above a threshold p0; above it the speed grows with the PWM: v = k * (pwm - p0) cm/s.
Stopping is immediate, plus `coast` cm. k, p0 and coast are fitted to the measured moves (config
"distance": {"battery_v": 7.8, "measured": [[speed, ms, cm], ...]}). The battery voltage scales k.
"""
import math

RAMP_S_PER_STEP = 0.004   # soft start: 1 PWM step per 4 ms
DEFAULT_P0 = 40           # with too few measurements to fit it
MAX_P0 = 150
CURVE_FACTOR = 0.75       # curves: one side at full speed, the other at half
POSE_ERROR_SHARE = 0.1    # the position estimate drifts by about this share of the distance driven
POSE_ERROR_UNSURE_CM = 15  # ... plus this much for each move that ended stuck or blocked


def pwm_seconds(speed, ms, p0):
    """Integral of (pwm - p0) over a move of `ms` at `speed` with the soft start, in PWM-seconds."""
    if speed <= p0 or ms <= 0:
        return 0.0
    ramp_ms = speed * RAMP_S_PER_STEP * 1000
    reached = min(speed, ms / (RAMP_S_PER_STEP * 1000))  # PWM when the move ended
    total = 0.0
    if reached > p0:
        total += (reached - p0) ** 2 * RAMP_S_PER_STEP / 2
    if ms > ramp_ms:
        total += (speed - p0) * (ms - ramp_ms) / 1000
    return total


class DistanceModel:
    def __init__(self, measured, battery_v=None):
        points = [(float(s), float(t), float(c)) for s, t, c in measured]
        if not points:
            raise ValueError('distance: no measured moves')
        if any(s <= 0 or t <= 0 or c < 0 for s, t, c in points):
            raise ValueError('distance: measured moves must be [speed > 0, ms > 0, cm >= 0]')
        self.points = points
        self.battery_v = float(battery_v) if battery_v else None
        fit_coast = len(points) >= 4
        fit_p0 = len(points) >= 2
        moving = [s for s, _, c in points if c > 0]
        top = min(MAX_P0, int(min(moving))) if moving else MAX_P0  # p0 lies below every speed that moved the car
        best = None
        for p0 in (range(0, top) if fit_p0 else [min(DEFAULT_P0, top - 1)]):
            g = [pwm_seconds(s, t, p0) for s, t, _ in points]
            d = [c for _, _, c in points]
            k, coast = _line(g, d, fit_coast)
            if k <= 0:
                continue
            sse = sum((k * gi + coast - di) ** 2 for gi, di in zip(g, d))
            if best is None or sse < best[0] - 1e-9:
                best = (sse, p0, k, coast)
        if best is None:
            raise ValueError('distance: the measured moves do not fit (longer moves must go farther)')
        sse, self.p0, self.k, self.coast = best
        self.error_cm = math.sqrt(sse / len(points))

    @classmethod
    def from_config(cls, config):
        """None without a "distance" section; raises ValueError for a broken one."""
        if not config:
            return None
        return cls(config.get('measured', []), config.get('battery_v'))

    def _k(self, battery):
        if not battery or not self.battery_v:
            return self.k
        return self.k * max(0.8, min(1.2, battery / self.battery_v))

    def cm(self, speed, ms, battery=None):
        """Estimated distance of a straight move at `speed` for `ms` (0 if the car would not move)."""
        g = pwm_seconds(speed, ms, self.p0)
        return self._k(battery) * g + self.coast if g > 0 else 0.0

    def ms_for(self, cm, speed, battery=None):
        """Milliseconds at `speed` that drive `cm`; None if that speed does not move the car."""
        if speed <= self.p0:
            return None
        if cm <= self.coast:
            return int(self.p0 * RAMP_S_PER_STEP * 1000) + 1
        low, high = 0.0, 1.0
        while self.cm(speed, high, battery) < cm:
            high *= 2
            if high > 600_000:
                return None
        for _ in range(40):
            mid = (low + high) / 2
            if self.cm(speed, mid, battery) < cm:
                low = mid
            else:
                high = mid
        return int(math.ceil(high))

    def cm_per_s(self, speed, battery=None):
        return max(0.0, self._k(battery) * (speed - self.p0))

    def describe(self):
        return {'k': round(self.k, 4), 'p0': self.p0, 'coast_cm': round(self.coast, 1),
                'fit_error_cm': round(self.error_cm, 1), 'battery_v': self.battery_v, 'measured': len(self.points)}


def _line(x, y, intercept):
    """Least squares y = k x + c (c = 0 unless intercept)."""
    n = len(x)
    if not intercept:
        sxx = sum(v * v for v in x)
        return (sum(a * b for a, b in zip(x, y)) / sxx if sxx else 0.0), 0.0
    mx, my = sum(x) / n, sum(y) / n
    sxx = sum((v - mx) ** 2 for v in x)
    if sxx == 0:
        return 0.0, my
    k = sum((a - mx) * (b - my) for a, b in zip(x, y)) / sxx
    return k, my - k * mx


def mean_heading(a, b):
    """Mean of two headings in degrees (across 359/0)."""
    if a is None:
        return b
    if b is None:
        return a
    x = math.cos(math.radians(a)) + math.cos(math.radians(b))
    y = math.sin(math.radians(a)) + math.sin(math.radians(b))
    return math.degrees(math.atan2(y, x)) % 360


class Pose:
    """Position in cm since the last reset: y along the heading the car had at 0 (where it faced when it was
    switched on), x to the right of it. Dead reckoning: gyro heading + estimated distance."""

    def __init__(self):
        self.reset()

    def reset(self, heading=None):
        """Here is the start; heading: where the car faces now (None: not known yet, taken at the first move)."""
        self.x = self.y = 0.0
        self.error = 0.0
        self.start_heading = heading

    def add(self, cm, heading_start, heading_end, sure=True):
        if self.start_heading is None:
            self.start_heading = heading_start
        heading = mean_heading(heading_start, heading_end)
        if heading is None:
            return
        self.x += cm * math.sin(math.radians(heading))
        self.y += cm * math.cos(math.radians(heading))
        self.error += POSE_ERROR_SHARE * abs(cm) + (0 if sure else POSE_ERROR_UNSURE_CM)

    def to(self, x, y):
        """(distance in cm, heading in degrees 0..359) from here to x, y."""
        dx, dy = x - self.x, y - self.y
        return math.hypot(dx, dy), math.degrees(math.atan2(dx, dy)) % 360

    def as_dict(self):
        return {'x_cm': round(self.x), 'y_cm': round(self.y), 'error_cm': round(self.error),
                'start_heading_deg': None if self.start_heading is None else round(self.start_heading)}
