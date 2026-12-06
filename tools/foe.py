#!/usr/bin/env python3
"""Camera calibration from one straight drive: where is "straight ahead" in the picture?

Take a photo, drive straight forward 30-50 cm (the gyro keeps the heading), take another. Everything moves away
from one point, the focus of expansion (FOE): its column is straight ahead (-> camera_yaw_deg), its row is the
horizon (-> camera_horizon). Patches of the first photo are found in the second (several sizes, normalised
cross-correlation via FFT, numpy only), and the FOE is the point closest to all their motion lines.

usage: tools/foe.py before.jpg after.jpg [fov_deg] [turn_deg]   -> FOE, yaw and horizon for the config
  turn_deg: how far the car turned right during the drive (gyro heading after - before); it is taken out of the
  motion, since even 2 degrees shift the whole picture by ~13 px and pull the FOE far off (needs fov_deg)
"""
import math
import sys

import numpy as np
from PIL import Image

K = 2           # work at 1/K resolution
P = 10          # half patch size (reduced pixels)
R = 45          # search radius around the patch (reduced pixels)
SCALES = (1.0, 1.1, 1.2, 1.35, 1.5, 1.7)


def grey(path):
    im = Image.open(path).convert('L')
    return np.asarray(im.resize((im.width // K, im.height // K), Image.Resampling.BOX), float), im.width


def ncc_map(window, t):
    """Normalised cross-correlation of template t (zero mean, unit std) at every position of window."""
    th, tw = t.shape
    wh, ww = window.shape
    shape = (wh + th, ww + tw)
    f = np.fft.rfft2(window, shape)
    g = np.fft.rfft2(t[::-1, ::-1], shape)
    corr = np.fft.irfft2(f * g, shape)[th - 1:wh, tw - 1:ww]
    # local sums for the mean and std of each window position (integral images)
    c1 = np.pad(window, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    c2 = np.pad(window ** 2, ((1, 0), (1, 0))).cumsum(0).cumsum(1)

    def box(c):
        return c[th:, tw:] - c[:-th, tw:] - c[th:, :-tw] + c[:-th, :-tw]
    n = th * tw
    s1, s2 = box(c1), box(c2)
    var = np.maximum(s2 / n - (s1 / n) ** 2, 1e-6)
    return corr / n / np.sqrt(var)


def matches(a, b):
    h, w = a.shape
    out = []
    for y in range(P + 5, h - P - 5, 10):
        for x in range(P + 5, w - P - 5, 12):
            pa = a[y - P:y + P, x - P:x + P]
            if pa.std() < 8:
                continue
            best = None
            for s in SCALES:
                q = int(round(P * s))
                t = np.asarray(Image.fromarray(pa.astype(np.uint8)).resize((2 * q, 2 * q)), float)
                t = (t - t.mean()) / (t.std() + 1e-6)
                x0, y0 = max(0, x - q - R), max(0, y - q - R)
                x1, y1 = min(w, x + q + R), min(h, y + q + R)
                win = b[y0:y1, x0:x1]
                if win.shape[0] <= 2 * q or win.shape[1] <= 2 * q:
                    continue
                m = ncc_map(win, t)
                iy, ix = np.unravel_index(np.argmax(m), m.shape)
                c = m[iy, ix]
                if best is None or c > best[0]:
                    best = (c, x0 + ix + q, y0 + iy + q)
            if best and best[0] > 0.85 and (best[1] - x) ** 2 + (best[2] - y) ** 2 > 2:
                out.append((x, y, best[1], best[2]))
    return out


def foe(pairs):
    m, v = np.zeros((2, 2)), np.zeros(2)
    for x, y, xb, yb in pairs:
        d = np.array([xb - x, yb - y], float)
        d /= np.linalg.norm(d)
        n = np.outer([-d[1], d[0]], [-d[1], d[0]])
        m += n
        v += n @ np.array([x, y], float)
    return np.linalg.solve(m, v)


def main():
    a, width = grey(sys.argv[1])
    b, _ = grey(sys.argv[2])
    fov = float(sys.argv[3]) if len(sys.argv) > 3 else None
    pairs = matches(a, b)
    turn = float(sys.argv[4]) if len(sys.argv) > 4 else 0.0
    if turn and fov:
        # express the second photo's points in the first photo's orientation: a bearing seen after turning right by
        # turn is turn larger before it
        f_red = width / K / 2 / math.tan(math.radians(fov / 2))
        cx = width / K / 2
        pairs = [(x, y, cx + f_red * math.tan(math.atan((xb - cx) / f_red) + math.radians(turn)), yb)
                 for x, y, xb, yb in pairs]
    if len(pairs) < 8:
        sys.exit(f'only {len(pairs)} matches: drive farther or face a more textured scene')
    fx, fy = foe(pairs) * K
    # robustness: drop the 20 % of pairs whose motion line passes farthest from the FOE, fit again
    def miss(p):
        x, y, xb, yb = (v * K for v in p)
        d = np.array([xb - x, yb - y], float)
        d /= np.linalg.norm(d)
        return abs((fx - x) * -d[1] + (fy - y) * d[0])
    pairs = sorted(pairs, key=miss)[:max(8, int(len(pairs) * 0.8))]
    fx, fy = foe(pairs) * K
    height = a.shape[0] * K
    print(f'{len(pairs)} matches: FOE column {fx:.0f} of {width}, row {fy:.0f} of {height}')
    print(f'camera_horizon {fy / height:.3f}')
    if fov:
        focal = width / 2 / math.tan(math.radians(fov / 2))
        print(f'camera_yaw_deg {math.degrees(math.atan((width / 2 - fx) / focal)):+.1f} '
              '(positive: the camera points right of the heading)')


if __name__ == '__main__':
    main()
