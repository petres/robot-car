#!/usr/bin/env python3
"""Draw an exploration run (tools/explore.py log.jsonl): the path by dead reckoning with step numbers, hits marked,
and a short heading arrow per step. usage: tools/explore_map.py <run dir>  -> <run dir>/map.png"""
import json
import math
import sys

from PIL import Image, ImageDraw

run = sys.argv[1]
recs = [json.loads(line) for line in open(f'{run}/log.jsonl')]
pts = []
for r in recs:
    p = r.get('pose') or {}
    if p.get('x_cm') is not None:
        pts.append((p['x_cm'], p['y_cm'], p.get('heading'), r['n'], bool((r.get('move') or {}).get('blocked'))))
last = recs[-1].get('move', {}).get('pose') if recs else None
if last:
    pts.append((last['x_cm'], last['y_cm'], None, 'end', False))
xs, ys = [p[0] for p in pts], [p[1] for p in pts]
pad = 60
x0, x1, y0, y1 = min(xs) - pad, max(xs) + pad, min(ys) - pad, max(ys) + pad
scale = 800 / max(x1 - x0, y1 - y0)
img = Image.new('RGB', (int((x1 - x0) * scale), int((y1 - y0) * scale)), 'white')
d = ImageDraw.Draw(img)


def px(x, y):
    return (x - x0) * scale, (y1 - y) * scale


for g in range(int(x0 // 50) * 50, int(x1) + 1, 50):
    d.line([px(g, y0), px(g, y1)], fill=(190, 190, 190) if g % 100 == 0 else (230, 230, 230))
for g in range(int(y0 // 50) * 50, int(y1) + 1, 50):
    d.line([px(x0, g), px(x1, g)], fill=(190, 190, 190) if g % 100 == 0 else (230, 230, 230))
d.line([px(p[0], p[1]) for p in pts], fill=(80, 120, 220), width=2)
for x, y, h, n, hit in pts:
    cx, cy = px(x, y)
    if h is not None:
        d.line([(cx, cy), (cx + 14 * math.sin(math.radians(h)), cy - 14 * math.cos(math.radians(h)))],
               fill=(0, 150, 0), width=2)
    d.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=(230, 60, 60) if hit else (60, 60, 60))
    d.text((cx + 5, cy + 3), str(n), fill='black')
d.text((6, 6), f'{len(recs)} steps; grid 50 cm; green: heading at the photo; red: step ended with a hit', fill='black')
img.save(f'{run}/map.png')
print(f'{run}/map.png', len(recs), 'steps')
