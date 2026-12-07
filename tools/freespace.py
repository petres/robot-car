#!/usr/bin/env python3
"""Free floor per direction from one photo, with a monocular depth model (tools/depth_server.py on gx10).

The depth model gets shapes right (thin chair legs included) but its scale is off for a camera 9.5 cm above the
floor (about 3x too far). The floor fixes that: a floor point at row y is F*H/(y - horizon) away, so the depth map
is scaled until the floor near the car fits. Then every pixel gets a height above the floor; pixels 2-12 cm high
are obstacles (the car is 10 cm high; lower bumps it drives over, higher things it passes under, reflections in the
glossy floor come out below the floor). Their positions in the car's frame give, for each direction, how far the
car can drive with its width plus a margin.

usage: tools/freespace.py photo.jpg [...]   -> prints free cm per direction, writes photo.free.png (top view)
"""
import io
import math
import os
import sys
import urllib.request

import numpy as np

DEPTH_URL = os.environ.get('DEPTH_URL', 'http://127.0.0.1:8790')
FLOOR_CM = 2.0      # pixels within this height of the floor are floor
TOP_CM = 12.0       # higher than this: the car passes under (it is 10 cm high)
RANGE_CM = 200.0    # beyond this nothing counts (depth and dead reckoning get vague)
MIN_PIXELS = 6      # an obstacle needs this many pixels (half resolution) in the corridor
EDGE_DEG = 12       # directions closer than this to the edge of the picture are not judged
DIRS = list(range(-60, 61, 5))


def depth_map(jpeg, size='large'):
    req = urllib.request.Request(f'{DEPTH_URL}/depth?size={size}', jpeg, {'Content-Type': 'image/jpeg'})
    return np.load(io.BytesIO(urllib.request.urlopen(req, timeout=30).read())).astype(np.float32)


class Camera:
    def __init__(self, width=800, height=600, fov_deg=93, horizon=0.435, height_cm=9.5, yaw_deg=-10, ahead_cm=12,
                 front_cm=12):
        self.w, self.h = width, height
        self.f = width / 2 / math.tan(math.radians(fov_deg / 2))
        self.yh = horizon * height
        self.cam = height_cm / 100
        self.yaw = math.radians(yaw_deg)
        self.half_fov = math.radians(fov_deg / 2)
        self.ahead = ahead_cm  # camera ahead of the axis the car turns about (its middle)
        self.front = front_cm  # the car's front ahead of that axis

    @classmethod
    def of(cls, car):
        """From the server's GET /car."""
        front = float(car.get('length_cm', 24)) / 2
        ahead = car.get('camera_ahead_cm')
        return cls(fov_deg=float(car.get('camera_fov_deg', 60)), horizon=float(car.get('camera_horizon', 0.5)),
                   height_cm=float(car.get('camera_height_cm', 5)), yaw_deg=float(car.get('camera_yaw_deg') or 0),
                   ahead_cm=float(ahead) if ahead is not None else front, front_cm=front)


def analyse(d, cam):
    """d: depth map (m, any resolution with the photo's aspect). Returns dict with scale, obstacle points
    (forward, side in cm, car frame: forward along the heading, side positive right) and a height map (cm)."""
    k = cam.w / d.shape[1]
    ys = (np.arange(d.shape[0]) + 0.5) * k
    xs = (np.arange(d.shape[1]) + 0.5) * k
    below = ys - cam.yh
    geo = np.where(below > 1, cam.f * cam.cam / np.maximum(below, 1), np.inf)[:, None]  # floor depth per row (m)
    # scale: the floor fills most of the lower part of the picture; start there, then refine with floor pixels
    low = (below > 0.35 * (cam.h - cam.yh))[:, None] & np.ones_like(d, bool)
    s = float(np.median((geo / d)[low]))
    for _ in range(2):
        height = (cam.cam - below[:, None] * d * s / cam.f) * 100
        floor = (np.abs(height) < FLOOR_CM) & (below[:, None] > 15)
        if floor.sum() > 200:
            s = float(np.median((geo / d)[floor]))
    z = d * s * 100  # cm along the optical axis
    height = cam.cam * 100 - below[:, None] * z / cam.f
    x = (xs[None, :] - cam.w / 2) * z / cam.f
    ang = np.arctan2(x, z) + cam.yaw
    r = np.hypot(x, z)
    obst = (height > FLOOR_CM) & (height < TOP_CM) & (r < RANGE_CM) & (below[:, None] > 0)
    return {'scale': s, 'forward': (r * np.cos(ang))[obst], 'side': (r * np.sin(ang))[obst], 'height': height,
            'obstacle': obst, 'floor_share': float(((np.abs(height) < FLOOR_CM) & (below[:, None] > 0)).mean())}


def free_along(res, cam, deg, half_width_cm):
    """How far the car can drive in direction deg (relative to the heading) before an obstacle enters its
    corridor (half_width_cm each side); None if that direction is too close to the picture's edge. deg is a turn
    of the car, about its middle: the camera sits cam.ahead cm in front of that, so the points are moved there first,
    and the distance is counted from the car's front after the turn."""
    lo, hi = cam.yaw - cam.half_fov, cam.yaw + cam.half_fov
    t = math.radians(deg)
    if not (lo + math.radians(EDGE_DEG) <= t <= hi - math.radians(EDGE_DEG)):
        return None
    ahead = res['forward'] + cam.ahead  # from the turning axis
    fwd = ahead * math.cos(t) + res['side'] * math.sin(t)
    side = -ahead * math.sin(t) + res['side'] * math.cos(t)
    hit = np.sort(fwd[(np.abs(side) < half_width_cm) & (fwd > 0)] - cam.front)
    # the corridor is only seen from where both its edges are inside the picture
    seen_from = max(half_width_cm / max(math.tan(hi - t), 1e-3), half_width_cm / max(math.tan(t - lo), 1e-3))
    if len(hit) >= MIN_PIXELS:
        return max(0.0, float(hit[MIN_PIXELS - 1])), seen_from
    return RANGE_CM, seen_from


def free_by_direction(res, cam, half_width_cm):
    out = {}
    for deg in DIRS:
        f = free_along(res, cam, deg, half_width_cm)
        if f is not None:
            out[deg] = round(f[0])
    return out


def top_view(res, cam, free, path, half_width_cm):
    from PIL import Image, ImageDraw
    S = 2  # px per cm
    im = Image.new('RGB', (2 * int(RANGE_CM) * S, int(RANGE_CM) * S + 40), 'white')
    dr = ImageDraw.Draw(im)
    ox, oy = RANGE_CM * S, RANGE_CM * S
    for f, sd in zip(res['forward'], res['side']):
        dr.point((ox + sd * S, oy - f * S), fill=(200, 0, 0))
    for deg, cm in free.items():
        t = math.radians(deg)
        dr.line([(ox, oy), (ox + cm * S * math.sin(t), oy - cm * S * math.cos(t))], fill=(0, 160, 0))
    for edge in (cam.yaw - cam.half_fov, cam.yaw + cam.half_fov):
        dr.line([(ox, oy), (ox + 300 * math.sin(edge), oy - 300 * math.cos(edge))], fill=(150, 150, 150))
    dr.rectangle([ox - 8 * S, oy, ox + 8 * S, oy + 24 * S], outline='black')
    dr.text((4, 4), f'scale {res["scale"]:.2f}, red: obstacles 2-12 cm high, green: free per direction', fill='black')
    im.save(path)


if __name__ == '__main__':
    cam = Camera()
    for p in sys.argv[1:]:
        jpeg = open(p, 'rb').read()
        res = analyse(depth_map(jpeg), cam)
        free = free_by_direction(res, cam, 8 + 4)
        print(p, f'scale {res["scale"]:.2f} floor {res["floor_share"]:.2f}',
              ' '.join(f'{k:+d}:{v}' for k, v in free.items()))
        top_view(res, cam, free, os.path.splitext(p)[0] + '.free.png', 12)
