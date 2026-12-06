"""Distances from motion: two photos before and after driving straight m cm. Everything moves away from the point
straight ahead (focus of expansion, FOE) at x_c, y_h: a point at offset r from it moves to s r, and the thing
there is m / (s - 1) cm away afterwards. Many small patches, each searched along its line from the FOE, give a
distance and a sideways position each; the nearest ones inside the car's track say how far it can drive."""
import math
from io import BytesIO

import numpy as np
from PIL import Image

K = 2  # work at 1/K resolution (speed)
P = 7  # half patch size, in reduced pixels
SCALES = np.exp(np.linspace(np.log(1.0), np.log(3.0), 26))


def _grey(jpeg):
    im = Image.open(BytesIO(jpeg) if isinstance(jpeg, bytes) else jpeg).convert('L')
    return np.asarray(im.resize((im.width // K, im.height // K), Image.Resampling.BOX), float)


def points(before, after, xc, yh):
    """[(x, y, s, corr)] (x, y in full-resolution pixels) for textured patches of `before` found grown by s in
    `after`."""
    A, B = _grey(before), _grey(after)
    h, w = A.shape
    xc, yh = xc / K, yh / K
    out = []
    for y in range(20, int(yh) + 20, 12):
        for x in range(15, w - 15, 15):
            r = math.hypot(x - xc, y - yh)
            if r < 25:
                continue  # too close to the FOE: hardly moves
            pa = A[y - P:y + P, x - P:x + P]
            if pa.shape != (2 * P, 2 * P) or pa.std() < 8:
                continue
            best = (None, -1.0)
            for s in SCALES:
                q = int(round(P * s))
                ex, ey = xc + s * (x - xc), yh + s * (y - yh)
                if ex - q < 0 or ey - q < 0 or ex + q > w or ey + q > h:
                    break
                t = np.asarray(Image.fromarray(pa.astype(np.uint8)).resize((2 * q, 2 * q)), float)
                t = (t - t.mean()) / (t.std() + 1e-6)
                for dy in (-1, 0, 1):
                    for dx in (-2, 0, 2):
                        x0, y0 = int(round(ex - q + dx)), int(round(ey - q + dy))
                        qb = B[y0:y0 + 2 * q, x0:x0 + 2 * q]
                        if qb.shape != t.shape or qb.std() < 5:
                            continue
                        c = float(((qb - qb.mean()) / qb.std() * t).mean())
                        if c > best[1]:
                            best = (float(s), c)
            if best[0] is not None and best[1] > 0.8:
                out.append((x * K, y * K, best[0], best[1]))
    return out


def free_ahead(before, after, moved_cm, xc, yh, focal, half_width_cm, margin_cm=6):
    """What the motion says about the way ahead after the move: {'ahead_cm': nearest thing in the track (or None),
    'points': n, 'in_track': n}. half_width_cm: half the car's width."""
    if moved_cm < 5:
        return None
    res = {'points': 0, 'in_track': 0, 'ahead_cm': None, 'nearest_cm': None}
    near_track = []
    alld = []
    for x, y, s, c in points(before, after, xc, yh):
        if s < 1.01:
            continue  # did not grow: far away
        d = moved_cm / (s - 1)  # after the move
        side = (xc + s * (x - xc) - xc) * d / focal  # sideways position in cm, from the photo after the move
        res['points'] += 1
        alld.append(d)
        if abs(side) <= half_width_cm + margin_cm and y <= yh + 5:  # in the track, above the floor
            near_track.append(d)
    if near_track:
        near_track.sort()
        res['in_track'] = len(near_track)
        res['ahead_cm'] = round(near_track[min(1, len(near_track) - 1)])  # second nearest: one bad match is no wall
    if alld:
        res['nearest_cm'] = round(sorted(alld)[min(1, len(alld) - 1)])
    return res


if __name__ == '__main__':
    import sys
    b, a, m = sys.argv[1], sys.argv[2], float(sys.argv[3])
    xc, yh, f, hw = (float(v) for v in sys.argv[4:8])
    pts = points(open(b, 'rb').read(), open(a, 'rb').read(), xc, yh)
    for x, y, s, c in sorted(pts, key=lambda p: -p[2])[:12]:
        d = m / (s - 1) if s > 1.01 else 999
        print(f'  ({x},{y}) s {s:.2f} corr {c:.2f} -> {d:.0f} cm, side {(s * (x - xc)) * d / f:+.0f} cm')
    print(free_ahead(open(b, 'rb').read(), open(a, 'rb').read(), m, xc, yh, f, hw))
