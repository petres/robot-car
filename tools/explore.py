#!/usr/bin/env python3
"""Explore the flat with a robot car, steered by a local vision model (OpenAI-compatible API, e.g. vLLM on gx10).

Loop: photo with scales -> the model answers with JSON {see, turn_deg, cm, why} -> turn, drive cm (a hit backs off
by itself) -> next photo. Each step goes to <out>/log.jsonl with the photo saved as <out>/<n>.jpg, so a map of what
was seen where can be built from it afterwards.

usage: LLM_KEY=... tools/explore.py [--car rc2] [--steps 40] [--out .build/explore/<time>]
  car API: through `ssh apps.pepi` to the car's server on pepi (rc1 :8781, rc2 :8782), or --api URL
  LLM: --llm https://p8000.dgx.abteil.org/v1 --model gx10 (key from $LLM_KEY; on the laptop:
       LLM_KEY=$(secret-tool lookup service vllm-gx10 user api))
"""
import argparse
import base64
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.request
from io import BytesIO

from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageStat

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from expansion import free_ahead  # noqa: E402

PORTS = {'rc1': 8781, 'rc2': 8782}
SPEED = 110
MAX_CM = 120
MIN_BATTERY_V = 7.0
DARK = 28  # mean brightness of a photo (0..255, scales included) below which the car backs off by itself
KEEP_CLEAR_CM = 15  # never drive closer than this to what the motion measured straight ahead
SAME_WAY_DEG = 15  # a turn up to this keeps the measurement valid
PROBE_CM = 20  # after a bigger turn (nothing measured that way yet): drive this far first, measure, then the rest
FLAT = 16  # contrast (std) above the horizon below which the photo shows only a blurred surface right in front

PROMPT = """You steer a small robot car (24 cm long, 16 cm wide, 10 cm high) exploring a flat. Its camera is
{camera_cm} cm above the floor. The photo has scales: yellow degrees along the top (angle from the car's heading; turn by
that angle to face a thing), a dashed yellow line = straight ahead, the cyan horizon line, two cyan lines on the
floor = the car's track (anything standing between them is in the way), cyan floor distances in cm on the right
(reliable up to about {reliable_cm} cm; farther away judge distance by size: a door is 80 cm wide, a chair seat 40 cm).
On the glossy floor things are mirrored: their foot is where thing and reflection meet.

Goal: see as much of the flat as possible. Prefer open floor leading to places not seen yet (doors, corridors,
other rooms), avoid driving back to where you were. Pass furniture legs with at least 10 cm to spare. It can drive
under things only with more than 11 cm free below. Do not drive into dark areas (under sofas, beds, cupboards,
deep under tables): the camera sees nothing there. If a thing stands right in front (closer than 25 cm), turn
away from it by at least 60° before driving.

First decide the direction, then look along the car's track in that direction (after the turn the track is
centred on that angle): what is the FIRST thing standing on the floor there (chair or table leg, wall, box, cable,
shoe) and how far is it? Chair legs are thin and easy to miss: look for them. Drive at most that distance minus 15 cm.

Answer with JSON only:
{"see": "<short: what is where, with angles>", "turn_deg": <-180..180, positive = right>,
 "first_in_way": "<the first thing in the track in that direction, and its estimated distance in cm, or 'nothing within 120 cm'>",
 "cm": <0..120, how far to drive straight after turning>,
 "why": "<short>"}
If the way ahead is unclear after turning, give a small cm (20-40): you get a new photo after every move.
After a HIT or STUCK in the last step: choose a direction at least 60° different from the one that failed.
A wall that fills most of the picture and looks blurred is very close (under 20 cm), not far away."""


class Car:
    def __init__(self, car, api=None):
        self.api = api
        self.port = PORTS[car]

    def connect(self):
        if self.api:
            urllib.request.urlopen(urllib.request.Request(self.api.rstrip('/') + '/connect', b'', method='POST'),
                                   timeout=30).read()
        else:
            subprocess.run(['ssh', 'apps.pepi', f"curl -s -m 20 -X POST 127.0.0.1:{self.port}/api/connect"],
                           capture_output=True, timeout=60)

    def get(self, path, raw=False, timeout=60):
        if self.api:
            data = urllib.request.urlopen(self.api.rstrip('/') + '/' + path, timeout=timeout).read()
        else:
            data = subprocess.run(['ssh', 'apps.pepi', f"curl -s -m {timeout} '127.0.0.1:{self.port}/api/{path}'"],
                                  capture_output=True, timeout=timeout + 30).stdout
        if raw:
            return data
        try:
            return json.loads(data)
        except ValueError:
            return {'valid': False, 'error': data[:200].decode(errors='replace')}


def visited_by_direction(pose, visited):
    """For directions relative to the heading: how far away the nearest place the car has already been lies."""
    x, y, h = pose.get('x_cm'), pose.get('y_cm'), pose.get('heading')
    if x is None or h is None:
        return ''
    parts = []
    for rel in (-135, -90, -45, -20, 0, 20, 45, 90, 135, 180):
        near = None
        for vx, vy in visited[:-1]:
            dx, dy = vx - x, vy - y
            dist = math.hypot(dx, dy)
            if dist < 30 or dist > 250:
                continue
            bearing = (math.degrees(math.atan2(dx, dy)) - h + 180) % 360 - 180
            if abs((bearing - rel + 180) % 360 - 180) <= 20:
                near = dist if near is None else min(near, dist)
        parts.append(f'{rel:+d}°: ' + (f'been there {near:.0f} cm away' if near else 'new'))
    return 'Places already visited, by direction from the heading (within 2.5 m): ' + '; '.join(parts) + '.\n'


def obstacle_at(x, y, heading, dist_cm, kind):
    """The floor point dist_cm straight ahead of (x, y) facing heading: where something was measured or hit."""
    h = math.radians(heading)
    return (x + dist_cm * math.sin(h), y + dist_cm * math.cos(h), kind)


def obstacles_by_direction(pose, obstacles):
    """For directions relative to the heading: the nearest obstacle found earlier in this run (within 1.5 m)."""
    x, y, h = pose.get('x_cm'), pose.get('y_cm'), pose.get('heading')
    if x is None or h is None or not obstacles:
        return ''
    parts = []
    for rel in (-135, -90, -45, -20, 0, 20, 45, 90, 135, 180):
        near = None
        for ox, oy, kind in obstacles:
            dx, dy = ox - x, oy - y
            dist = math.hypot(dx, dy)
            if dist > 150:
                continue
            bearing = (math.degrees(math.atan2(dx, dy)) - h + 180) % 360 - 180
            if abs((bearing - rel + 180) % 360 - 180) <= 20 and (near is None or dist < near[0]):
                near = (dist, kind)
        if near:
            parts.append(f'{rel:+d}°: {near[1]} {near[0]:.0f} cm away')
    if not parts:
        return ''
    return ('Obstacles found earlier from nearby (measured by motion, hits, dark spots), by direction from the '
            'heading; directions not listed are unknown: ' + '; '.join(parts) + '.\n')


def known_limit(pose, heading, obstacles, half_width, margin=6):
    """How far the car can drive facing heading before a remembered obstacle in its track (None: none known)."""
    x, y = pose.get('x_cm'), pose.get('y_cm')
    if x is None or heading is None:
        return None
    h = math.radians(heading)
    best = None
    for ox, oy, _ in obstacles:
        dx, dy = ox - x, oy - y
        if math.hypot(dx, dy) > 150:
            continue
        along = dx * math.sin(h) + dy * math.cos(h)
        side = dx * math.cos(h) - dy * math.sin(h)
        if along > 0 and abs(side) < half_width + margin and (best is None or along < best):
            best = along
    return best


def shot_of(car, answer):
    """The plain photo a move or turn answer points to (None without one)."""
    url = answer.get('photo')
    return car.get(url.split('/api/', 1)[-1].lstrip('/'), raw=True) if url else None


def ask(llm, model, key, jpeg, history, pose, visited, prompt=PROMPT, obstacles=()):
    notes = '\n'.join(history[-8:]) or '(first step)'
    text = (f'Position (dead reckoning, cm): x {pose.get("x_cm")}, y {pose.get("y_cm")}, heading {pose.get("heading")}°.\n'
            + visited_by_direction(pose, visited) + obstacles_by_direction(pose, obstacles) +
            f'Last steps:\n{notes}\n\nWhere next? Prefer directions marked new.')
    body = {'model': model, 'max_tokens': 400, 'temperature': 0.3,
            'chat_template_kwargs': {'enable_thinking': False},
            'messages': [{'role': 'system', 'content': prompt},
                         {'role': 'user', 'content': [
                             {'type': 'image_url',
                              'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(jpeg).decode()}},
                             {'type': 'text', 'text': text}]}]}
    req = urllib.request.Request(llm.rstrip('/') + '/chat/completions', json.dumps(body).encode(),
                                 {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key})
    answer = json.load(urllib.request.urlopen(req, timeout=120))['choices'][0]['message']['content']
    found = re.search(r'\{.*\}', answer, re.S)
    if not found:
        raise ValueError(f'no JSON in the answer: {answer[:200]}')
    plan = json.loads(found.group(0))
    plan['turn_deg'] = max(-180, min(180, int(round(float(plan.get('turn_deg', 0))))))
    plan['cm'] = max(0, min(MAX_CM, int(round(float(plan.get('cm', 0))))))
    return plan


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--car', default='rc2', choices=sorted(PORTS))
    p.add_argument('--api')
    p.add_argument('--steps', type=int, default=40)
    p.add_argument('--llm', default='https://p8000.dgx.abteil.org/v1')
    p.add_argument('--model', default='gx10')
    p.add_argument('--out', default=time.strftime('.build/explore/%Y-%m-%d-%H%M%S'))
    p.add_argument('--visited', help='log.jsonl files of earlier runs (comma-separated): their places count as visited')
    a = p.parse_args()
    key = os.environ.get('LLM_KEY')
    if not key:
        sys.exit('set LLM_KEY')
    os.makedirs(a.out, exist_ok=True)
    car = Car(a.car, a.api)
    history = []
    visited = []
    obstacles = []  # (x, y, kind): floor points where something stood, this run only (dead reckoning drifts)
    for log in (a.visited or '').split(','):
        if log:
            for line in open(log):
                q = json.loads(line).get('pose') or {}
                if q.get('x_cm') is not None:
                    visited.append((q['x_cm'], q['y_cm']))
    g = car.get('car')
    width_px, height_px = 800, 600  # medium photos
    focal = width_px / 2 / math.tan(math.radians(float(g.get('camera_fov_deg', 60)) / 2))
    xc = width_px / 2 - focal * math.tan(math.radians(float(g.get('camera_yaw_deg', 0) or 0)))
    yh = float(g.get('camera_horizon', 0.5)) * height_px
    half_width = float(g.get('width_cm', 16)) / 2
    camera_cm = float(g.get('camera_height_cm', 2.5))
    reliable = int(round(camera_cm * focal / 6 / 10) * 10)  # where 1 cm of distance is still ~a pixel row: rows 6 px apart per 10 %
    prompt = PROMPT.replace('{camera_cm}', f'{camera_cm:g}').replace('{reliable_cm}', str(max(50, min(150, reliable))))
    pool = ThreadPoolExecutor(2)
    last_raw = None  # a plain photo taken here, facing this way (before the next turn)
    measuring = None  # future: free_ahead from the last move
    for n in range(a.steps):
        st = car.get('status')
        if not st.get('is_connected') or not st.get('is_alive'):
            print(f'{n}: car not connected: reconnecting', flush=True)
            time.sleep(3)
            car.connect()
            time.sleep(4)
            st = car.get('status')
            if not st.get('is_connected'):
                print('car still not connected: stop', flush=True)
                break
            last_raw, measuring = None, None
        v = st.get('battery_v')
        if v and v < MIN_BATTERY_V:
            print(f'battery {v} V: stop', flush=True)
            break
        t0 = time.time()
        shot = car.get('photo?grid=1', raw=True)
        open(f'{a.out}/{n}.jpg', 'wb').write(shot)
        try:
            grey = Image.open(BytesIO(shot)).convert('L')
            brightness = ImageStat.Stat(grey).mean[0]
            contrast = ImageStat.Stat(grey.crop((120, 40, 780, 280))).stddev[0]  # above the horizon
        except OSError:
            brightness = contrast = None
        if brightness is not None and (brightness < DARK or contrast < FLAT):
            here = car.get('pose')
            q = here.get('pose') or {}
            if q.get('x_cm') is not None and here.get('heading_deg') is not None:
                obstacles.append(obstacle_at(q['x_cm'], q['y_cm'], here['heading_deg'], 10,
                                             'dark area' if brightness < DARK else 'wall/object'))
            away = 'left' if n % 2 else 'right'
            car.get(f'move?dir=backward&cm=25&speed={SPEED}')
            car.get(f'turn?dir={away}&deg=120&speed=200')
            what = 'almost black' if brightness < DARK else 'one blurred surface (something right in front)'
            history.append(f'{n}: the photo was {what}: backed off 25 cm and turned 120° {away}')
            last_raw, measuring = None, None
            print(f'{n}: {what} (brightness {brightness:.0f}, contrast {contrast:.0f}): back 25, turn 120 {away}', flush=True)
            continue
        pose_answer = car.get('pose')
        pose = dict(pose_answer.get('pose') or {}, heading=pose_answer.get('heading_deg'))
        if pose.get('x_cm') is not None:
            visited.append((pose['x_cm'], pose['y_cm']))
        t1 = time.time()
        ahead = None
        if measuring is not None:
            try:
                ahead = measuring.result()
            except Exception as e:  # noqa: BLE001
                print(f'{n}: measuring failed: {e}', flush=True)
        if ahead and ahead.get('ahead_cm') is not None and pose.get('x_cm') is not None and pose.get('heading') is not None:
            obstacles.append(obstacle_at(pose['x_cm'], pose['y_cm'], pose['heading'], ahead['ahead_cm'], 'obstacle'))
        asking = pool.submit(ask, a.llm, a.model, key, shot, history, pose, visited, prompt, obstacles)
        try:
            plan = asking.result()
        except Exception as e:  # noqa: BLE001 - one bad answer: try the next photo
            print(f'{n}: model failed: {e}', flush=True)
            history.append(f'{n}: (no answer)')
            continue
        t2 = time.time()
        capped = ''
        if ahead and ahead.get('ahead_cm') is not None and abs(plan['turn_deg']) <= SAME_WAY_DEG:
            limit = max(0, ahead['ahead_cm'] - KEEP_CLEAR_CM)
            if plan['cm'] > limit:
                capped = f" (capped from {plan['cm']}: measured {ahead['ahead_cm']} cm free ahead)"
                plan['cm'] = limit
        turned = None
        before_raw = last_raw
        facing = pose.get('heading')
        if abs(plan['turn_deg']) >= 3:
            r = car.get(f"turn?dir={'right' if plan['turn_deg'] > 0 else 'left'}&deg={abs(plan['turn_deg'])}"
                        '&speed=200&photo=1')
            turned = r.get('turned')
            before_raw = shot_of(car, r)
            facing = r.get('heading_deg', None if facing is None else facing + plan['turn_deg'])
        known = known_limit(pose, facing, obstacles, half_width)
        if known is not None and plan['cm'] > known - KEEP_CLEAR_CM:
            capped += f" (capped from {plan['cm']}: remembered obstacle {known:.0f} cm ahead)"
            plan['cm'] = max(0, int(known - KEEP_CLEAR_CM))
        moved = {}
        measuring, last_raw = None, before_raw
        leg_cm, after_photo = 0.0, None  # the last straight leg: from before_raw to after_photo
        measured_way = (ahead and ahead.get('ahead_cm') is not None and abs(plan['turn_deg']) <= SAME_WAY_DEG) \
            or known is not None
        if plan['cm'] > PROBE_CM + 5 and not measured_way:
            # nothing measured this way yet: probe first, then drive the rest only as far as the probe says is free
            first = car.get(f"move?dir=forward&cm={PROBE_CM}&speed={SPEED}&photo=1")
            moved = dict(first)
            if not (first.get('blocked') or first.get('stuck')):
                probe_raw = shot_of(car, first)
                probe = None
                if before_raw and probe_raw and (first.get('cm') or 0) >= 5:
                    probe = free_ahead(before_raw, probe_raw, first['cm'], xc, yh, focal, half_width)
                fp = first.get('pose') or {}
                if probe and probe.get('ahead_cm') is not None and fp.get('x_cm') is not None \
                        and first.get('heading_deg') is not None:
                    obstacles.append(obstacle_at(fp['x_cm'], fp['y_cm'], first['heading_deg'], probe['ahead_cm'],
                                                 'obstacle'))
                rest = plan['cm'] - (first.get('cm') or 0)
                if probe and probe.get('ahead_cm') is not None:
                    rest = min(rest, probe['ahead_cm'] - KEEP_CLEAR_CM)
                    capped += f" (probe after {first.get('cm')} cm: {probe['ahead_cm']} cm free)"
                if rest >= 5:
                    second = car.get(f"move?dir=forward&cm={rest:.0f}&speed={SPEED}&photo=1")
                    moved = dict(second, cm=round((second.get('cm') or 0) + (first.get('cm') or 0), 1))
                    before_raw, leg_cm, after_photo = probe_raw, second.get('cm') or 0, second
                else:
                    leg_cm, after_photo = first.get('cm') or 0, first
        elif plan['cm'] >= 3:
            moved = car.get(f"move?dir=forward&cm={plan['cm']}&speed={SPEED}&photo=1")
            leg_cm, after_photo = moved.get('cm') or 0, moved
        if moved.get('blocked') or moved.get('stuck'):
            mp = moved.get('pose') or {}
            if mp.get('x_cm') is not None and moved.get('heading_deg') is not None:
                obstacles.append(obstacle_at(mp['x_cm'], mp['y_cm'], moved['heading_deg'], 3, 'hit'))
            car.get(f'move?dir=backward&cm=12&speed={SPEED}')
            last_raw = None
        elif after_photo is not None:
            after_raw = shot_of(car, after_photo)
            last_raw = after_raw
            if before_raw and after_raw and leg_cm >= 5:
                measuring = pool.submit(free_ahead, before_raw, after_raw, leg_cm, xc, yh, focal, half_width)
        hit = (moved.get('hit') or {}).get('side') if moved.get('blocked') else None
        seen_ahead = f", measured free ahead before: {ahead.get('ahead_cm')} cm" if ahead else ''
        result = (f"turned {plan['turn_deg']:+d}°, drove {moved.get('cm', 0)} of {plan['cm']} cm{capped}{seen_ahead}"
                  + (f', HIT on the {hit or "front"} (backed off 12 cm)' if moved.get('blocked') else '')
                  + (', STUCK (backed off)' if moved.get('stuck') else ''))
        history.append(f"{n}: saw: {plan.get('see', '')[:160]}; first in the way: {plan.get('first_in_way', '?')} -> {result}")
        rec = {'obstacles': len(obstacles), 'n': n, 't': round(t0, 1), 'pose': pose, 'plan': plan, 'turned': turned, 'move': moved, 'ahead': ahead,
               'battery_v': v, 's_photo': round(t1 - t0, 1), 's_model': round(t2 - t1, 1),
               's_total': round(time.time() - t0, 1)}
        with open(f'{a.out}/log.jsonl', 'a') as f:
            f.write(json.dumps(rec) + '\n')
        print(f"{n}: [{rec['s_model']}s/{rec['s_total']}s] in the way: {plan.get('first_in_way', '?')[:70]} | {result} | {plan.get('why', '')[:70]}",
              flush=True)


if __name__ == '__main__':
    main()
