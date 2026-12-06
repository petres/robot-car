#!/usr/bin/env python3
"""2D floor map from exploration runs (tools/explore2.py logs): every saved step photo goes through the depth model
again (tools/freespace.py, depth server reachable at $DEPTH_URL) and its floor and obstacle pixels are entered at
the step's dead-reckoning pose into one grid.

usage: tools/build_map.py out.png run_dir [run_dir ...]   (runs must share one pose frame: no server restart or
       /pose reset between them, car not carried around)
white: floor seen, black: obstacle 2-12 cm high, grey: not seen; blue: the path, numbers every 5 steps.
"""
import json
import math
import os
import sys

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import freespace  # noqa: E402

CELL = 4        # cm per cell
RANGE = 100     # cm: farther pixels are left out (depth and pose get vague)
CAR = {'camera_fov_deg': 93, 'camera_horizon': 0.435, 'camera_height_cm': 9.5, 'camera_yaw_deg': -10}


def column_scan(d, cam, res):
    """Per photo column, from the bottom up: floor pixels until the first obstacle (2 pixels in a row 2-12 cm high).
    Returns forward/side (cm, car frame) of those floor pixels and of each column's first obstacle pixel; what lies
    behind an obstacle is not used (the depth model smears edges backwards)."""
    k = cam.w / d.shape[1]
    ys = (np.arange(d.shape[0]) + 0.5) * k
    xs = (np.arange(d.shape[1]) + 0.5) * k
    z = d * res['scale'] * 100
    x = (xs[None, :] - cam.w / 2) * z / cam.f
    ang = np.arctan2(x, z) + cam.yaw
    r = np.hypot(x, z)
    fwd, side, hgt = r * np.cos(ang), r * np.sin(ang), res['height']
    top = int(np.searchsorted(ys, cam.yh + 2))
    floor_pts, obst_pts = [], []
    for j in range(d.shape[1]):
        run = 0
        for i in range(d.shape[0] - 1, top - 1, -1):
            if r[i, j] > RANGE:
                break
            hh = hgt[i, j]
            if freespace.FLOOR_CM < hh < freespace.TOP_CM:
                run += 1
                if run == 2:
                    obst_pts.append((fwd[i, j], side[i, j]))
                    break
            else:
                run = 0
                if abs(hh) < freespace.FLOOR_CM or hh < 0:  # below the floor = reflection on the glossy floor
                    floor_pts.append((fwd[i, j], side[i, j]))
    return np.array(floor_pts).reshape(-1, 2), np.array(obst_pts).reshape(-1, 2)


def main():
    out, runs = sys.argv[1], sys.argv[2:]
    cam = freespace.Camera.of(CAR)
    steps = []
    for run in runs:
        for line in open(f'{run}/log.jsonl'):
            r = json.loads(line)
            p = r.get('pose') or {}
            if p.get('x_cm') is not None and p.get('heading') is not None and os.path.exists(f"{run}/{r['n']}.jpg"):
                steps.append((run, r['n'], p['x_cm'], p['y_cm'], p['heading']))
    pts_free, pts_obst, path = [], [], []
    for run, n, px, py, h in steps:
        d = freespace.depth_map(open(f'{run}/{n}.jpg', 'rb').read())
        res = freespace.analyse(d, cam)
        path.append((px, py))
        t = math.radians(h)

        def world(p):
            return np.c_[px + p[:, 0] * math.sin(t) + p[:, 1] * math.cos(t),
                         py + p[:, 0] * math.cos(t) - p[:, 1] * math.sin(t)]
        fl, ob = column_scan(d, cam, res)
        pts_free.append(world(fl))
        pts_obst.append(world(ob))
        print(f'{run} {n}: scale {res["scale"]:.2f}', flush=True)
    allp = np.vstack(pts_free + pts_obst + [np.array(path, float)])
    x0, y0 = allp.min(0) - 20
    x1, y1 = allp.max(0) + 20
    W, H = int((x1 - x0) / CELL) + 1, int((y1 - y0) / CELL) + 1

    def cells(p):
        i = ((y1 - p[:, 1]) / CELL).astype(int)
        j = ((p[:, 0] - x0) / CELL).astype(int)
        return np.unique(i * W + j)

    def grid(pts):
        """In how many photos each cell was seen (each photo counts once per cell)."""
        g = np.zeros(H * W)
        for p in pts:
            if len(p):
                g[cells(p)] += 1
        return g.reshape(H, W)

    driven = []
    for (ax, ay), (bx, by) in zip(path, path[1:]):
        k = max(1, int(math.hypot(bx - ax, by - ay) / 2))
        driven += [(ax + (bx - ax) * u / k, ay + (by - ay) * u / k) for u in range(k + 1)]
    free, obst = grid(pts_free), grid(pts_obst)
    track = grid([np.array(driven, float)]) > 0
    free[track] += 3
    img = np.full((H, W, 3), 170, np.uint8)
    img[free >= 1] = 255
    img[(obst >= 1) & (obst >= 0.5 * free)] = 0
    S = 4  # px per cell
    im = Image.fromarray(img).resize((W * S, H * S), Image.Resampling.NEAREST)
    dr = ImageDraw.Draw(im)

    def px(x, y):
        return (x - x0) / CELL * S, (y1 - y) / CELL * S
    for g in range(int(x0 // 100 + 1) * 100, int(x1), 100):
        dr.line([px(g, y0), px(g, y1)], fill=(210, 210, 255))
    for g in range(int(y0 // 100 + 1) * 100, int(y1), 100):
        dr.line([px(x0, g), px(x1, g)], fill=(210, 210, 255))
    dr.line([px(*p) for p in path], fill=(40, 90, 230), width=3)
    for i, p in enumerate(path):
        if i % 5 == 0:
            cx, cy = px(*p)
            dr.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=(230, 60, 60))
            dr.text((cx + 6, cy - 6), str(i), fill=(200, 0, 0))
    dr.text((6, 6), f'{len(steps)} photos; grid lines every 1 m; white floor, black obstacles, grey unseen; '
            'blue: path (dead reckoning)', fill='black')
    im.save(out)
    print(out, f'{W * CELL} x {H * CELL} cm')


if __name__ == '__main__':
    main()
