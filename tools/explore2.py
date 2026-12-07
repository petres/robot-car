#!/usr/bin/env python3
"""Explore the flat with depth measurement: the depth model (tools/depth_server.py, via tools/freespace.py) says
how far the floor is free in each direction, the vision model (vLLM) only chooses where to go.

Loop: plain photo -> depth -> free cm per direction -> the photo with degree scale and free distances drawn in, and
the same as text, to the model -> {turn_deg, cm} -> turn; after more than a few degrees a new photo and depth
measurement straight ahead -> drive min(cm, free - KEEP_CM). Log and photos in <out>/ like tools/explore.py.

On a car with the ultrasonic distance sensor (range_cm in /status): the drive is also capped by the sensor's
reading straight ahead (it covers the floor right in front, which a high camera does not see), and every
--sweep steps the car turns once around in 30° steps reading the sensor (a coarse lidar for the floor plan,
tools/build_map.py). The car's geometry is saved as <out>/car.json for build_map.

usage: LLM_KEY=... tools/explore2.py [--car rc2] [--steps 40] [--out .build/explore/<time>] [--visited logs]
  needs the depth server reachable at $DEPTH_URL (default http://127.0.0.1:8790, ssh tunnel to base.gx10)
"""
import argparse
import base64
import json
import math
import os
import re
import sys
import time
import urllib.request
from io import BytesIO

from PIL import Image, ImageDraw, ImageStat

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from explore import PORTS, Car, shot_of, visited_by_direction  # noqa: E402
import freespace  # noqa: E402

SPEED = 110
MAX_CM = 100
KEEP_CM = 10        # stop this far before the first obstacle in the corridor (measured from the camera)
MARGIN_CM = 4       # corridor = car width + this on each side
REMEASURE_DEG = 8   # after a turn larger than this, measure again before driving
MIN_BATTERY_V = 7.0
DARK = 28
RANGE_KEEP_CM = 18  # stop this far before what the distance sensor sees ahead (the UNO stops at its range_stop_cm)
SWEEP_DEG = 30

PROMPT = """You steer a small robot car (24 cm long, 16 cm wide) exploring a flat; the goal is to see as much of it as
possible: prefer open floor leading to places not seen yet (doors, corridors, other rooms) and avoid going back to
where you were.

A depth camera measures how far the car can drive in each direction before something is in its way (its width
included). These numbers are reliable: use them instead of guessing distances from the photo. They are written into
the photo at the bottom (green: open, yellow: some room, red: blocked) and listed in the text. Directions outside the
photo are not measured: you may still turn there (by up to 180°); the car measures again after turning and never
drives into something it measured.

The yellow scale along the top gives the angle from the car's heading (positive = right); turn by that angle to face
a thing. Dark areas (deep under furniture) are dead ends: avoid them.

Answer with JSON only:
{"see": "<short: what is where, with angles>", "turn_deg": <-180..180>, "cm": <0..100, how far to drive after turning>,
 "why": "<short>"}"""


def column_at(deg, cam):
    return cam.w / 2 + cam.f * math.tan(math.radians(deg) - cam.yaw)


def annotate(jpeg, cam, free):
    im = Image.open(BytesIO(jpeg)).convert('RGB')
    d = ImageDraw.Draw(im)
    lo = math.degrees(cam.yaw - cam.half_fov)
    hi = math.degrees(cam.yaw + cam.half_fov)
    for deg in range(int(lo // 10 + 1) * 10, int(hi) + 1, 10):
        x = column_at(deg, cam)
        d.line([(x, 0), (x, 12)], fill=(255, 220, 0), width=2)
        d.text((x - 10, 14), f'{deg:+d}°' if deg else '0°', fill=(255, 220, 0))
    for deg, cm in free.items():
        x = column_at(deg, cam)
        colour = (0, 220, 0) if cm >= 80 else (255, 200, 0) if cm >= 35 else (255, 40, 40)
        d.line([(x, cam.h - 18), (x, cam.h - 18 - max(2, min(cm, 200) / 200 * 40))], fill=colour, width=4)
        d.text((x - 9, cam.h - 14), str(cm), fill=colour)
    buf = BytesIO()
    im.save(buf, 'JPEG', quality=85)
    return buf.getvalue()


def ask(llm, model, key, jpeg, text):
    body = {'model': model, 'max_tokens': 300, 'temperature': 0.3, 'chat_template_kwargs': {'enable_thinking': False},
            'messages': [{'role': 'system', 'content': PROMPT},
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


def remembered_bins(pose, memory, near_cm=25):
    """{direction relative to the current heading (15° steps): smallest free cm} measured from about here."""
    x, y, h = pose.get('x_cm'), pose.get('y_cm'), pose.get('heading')
    bins = {}
    if x is None or h is None:
        return bins
    for mx, my, mh, free in memory:
        if math.hypot(mx - x, my - y) > near_cm:
            continue
        for deg, cm in free.items():
            rel = round(((mh + deg - h + 180) % 360 - 180) / 15) * 15
            bins[rel] = min(cm, bins.get(rel, cm))
    return bins


def remembered(pose, memory, near_cm=25):
    """Free distances measured earlier from about here, as text for the model."""
    bins = remembered_bins(pose, memory, near_cm)
    if not bins:
        return ''
    return ('Measured earlier from about here (all directions around the car, degrees from the current heading: cm): '
            + ', '.join(f'{k:+d}°: {bins[k]}' for k in sorted(bins)) + '. Directions not listed are unknown.\n')


def better_turn(turn, bins, blocked_cm=25, open_cm=40):
    """If turn faces a direction measured blocked from here: the nearest measured open direction, else the nearest
    direction not measured yet (None: keep the turn)."""
    near = [cm for rel, cm in bins.items() if abs((rel - turn + 180) % 360 - 180) <= 10]
    if not near or min(near) >= blocked_cm:
        return None

    def gap(rel):
        return abs((rel - turn + 180) % 360 - 180)
    good = [rel for rel, cm in bins.items() if cm >= open_cm]
    if good:
        return min(good, key=gap)
    unknown = [rel for rel in range(-180, 180, 30) if all(abs((rel - b + 180) % 360 - 180) > 20 for b in bins)]
    return min(unknown, key=gap) if unknown else None


def sensor(car, n=3):
    """Median of n distance readings straight ahead (cm, 0: nothing within ~4 m); None without a sensor."""
    got = []
    for _ in range(n):
        r = car.get('range')
        if r.get('valid') and r.get('range_cm') is not None:
            got.append(r['range_cm'])
    if not got:
        return None
    return sorted(got)[len(got) // 2]


def sweep(car):
    """Turn once around in SWEEP_DEG steps, reading the distance sensor: [[heading, cm], ...]."""
    out = []
    for _ in range(360 // SWEEP_DEG):
        cm = sensor(car)
        h = car.get('status').get('heading_deg')
        if cm is not None and h is not None:
            out.append([h, cm])
        car.get(f'turn?dir=right&deg={SWEEP_DEG}&speed=200')
    return out


def measure(jpeg, cam, half):
    res = freespace.analyse(freespace.depth_map(jpeg), cam)
    return res, freespace.free_by_direction(res, cam, half)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--car', default='rc2', choices=sorted(PORTS))
    p.add_argument('--api')
    p.add_argument('--steps', type=int, default=40)
    p.add_argument('--llm', default='https://p8000.dgx.abteil.org/v1')
    p.add_argument('--model', default='gx10')
    p.add_argument('--out', default=time.strftime('.build/explore/%Y-%m-%d-%H%M%S'))
    p.add_argument('--visited', help='log.jsonl files of earlier runs (comma-separated)')
    p.add_argument('--sweep', type=int, default=4, help='distance sensor sweep every n steps (0: never)')
    a = p.parse_args()
    key = os.environ.get('LLM_KEY') or sys.exit('set LLM_KEY')
    os.makedirs(a.out, exist_ok=True)
    car = Car(a.car, a.api)
    g = car.get('car')
    json.dump(g, open(f'{a.out}/car.json', 'w'))
    has_sensor = (car.get('status').get('range_cm') or -1) >= 0
    cam = freespace.Camera.of(g)
    half = float(g.get('width_cm', 16)) / 2 + MARGIN_CM
    visited, history, memory = [], [], []  # memory: (x, y, heading, {deg: free cm}) of each measurement
    for log in (a.visited or '').split(','):
        for line in open(log) if log else ():
            q = json.loads(line).get('pose') or {}
            if q.get('x_cm') is not None:
                visited.append((q['x_cm'], q['y_cm']))
    shot = None  # a plain photo from here, facing this way
    for n in range(a.steps):
        st = car.get('status')
        if not st.get('is_connected') or not st.get('is_alive'):
            print(f'{n}: reconnecting', flush=True)
            car.connect()
            time.sleep(4)
            st = car.get('status')
            if not st.get('is_connected'):
                print('car not connected: stop', flush=True)
                break
            shot = None
        v = st.get('battery_v')
        if v and v < MIN_BATTERY_V:
            print(f'battery {v} V: stop', flush=True)
            break
        t0 = time.time()
        if shot is None:
            shot = car.get('photo', raw=True)
        open(f'{a.out}/{n}.jpg', 'wb').write(shot)
        try:
            brightness = ImageStat.Stat(Image.open(BytesIO(shot)).convert('L')).mean[0]
        except OSError:
            shot = None
            continue
        if brightness < DARK:
            away = 'left' if n % 2 else 'right'
            car.get(f'move?dir=backward&cm=20&speed={SPEED}')
            car.get(f'turn?dir={away}&deg=120&speed=200')
            history.append(f'{n}: the photo was almost black: backed off 20 cm and turned 120° {away}')
            print(f'{n}: dark ({brightness:.0f}): back 20, turn 120 {away}', flush=True)
            shot = None
            continue
        sweeps = []
        if has_sensor and a.sweep and n % a.sweep == 0:
            sweeps = sweep(car)  # ends facing the same way (12 x 30°), give or take a few degrees
            shot = car.get('photo', raw=True)
        res, free = measure(shot, cam, half)
        t1 = time.time()
        pa = car.get('pose')
        pose = dict(pa.get('pose') or {}, heading=pa.get('heading_deg'))
        ranges = list(sweeps)
        ahead = sensor(car) if has_sensor else None
        if ahead is not None and pose.get('heading') is not None:
            ranges.append([pose['heading'], ahead])
        if pose.get('x_cm') is not None:
            visited.append((pose['x_cm'], pose['y_cm']))
        if pose.get('x_cm') is not None and pose.get('heading') is not None:
            memory.append((pose['x_cm'], pose['y_cm'], pose['heading'], free))
        marked = annotate(shot, cam, free)
        open(f'{a.out}/{n}.free.jpg', 'wb').write(marked)
        text = ('Measured free floor by direction (degrees from the heading: cm; 200 = at least 2 m): '
                + ', '.join(f'{k:+d}°: {c}' for k, c in free.items()) + '.\n'
                + (f'Distance sensor straight ahead (0°, narrow cone): {ahead} cm.\n' if ahead else
                   'Distance sensor straight ahead: nothing within 4 m.\n' if ahead == 0 else '')
                + remembered(pose, memory[:-1]) + visited_by_direction(pose, visited)
                + 'Last steps:\n' + ('\n'.join(history[-8:]) or '(first step)') + '\n\nWhere next?')
        try:
            plan = ask(a.llm, a.model, key, marked, text)
        except Exception as e:  # noqa: BLE001
            print(f'{n}: model failed: {e}', flush=True)
            history.append(f'{n}: (no answer)')
            continue
        t2 = time.time()
        turn = plan['turn_deg']
        override = better_turn(turn, remembered_bins(pose, memory))
        if override is not None and override != turn:
            plan['model_turn_deg'] = turn
            turn = plan['turn_deg'] = max(-180, min(180, override))
            plan['cm'] = max(plan['cm'], 40)
        free_way = None
        if abs(turn) <= REMEASURE_DEG:
            f = freespace.free_along(res, cam, turn, half)
            free_way = f[0] if f else None
        turned = None
        here = shot  # the photo for the next step if the car does not drive
        if abs(turn) >= 3:
            r = car.get(f"turn?dir={'right' if turn > 0 else 'left'}&deg={abs(turn)}&speed=200&photo=1")
            turned = r.get('turned')
            if abs(turn) > REMEASURE_DEG:
                shot2 = shot_of(car, r) or car.get('photo', raw=True)
                res2, free2 = measure(shot2, cam, half)
                f = freespace.free_along(res2, cam, 0, half)
                free_way = f[0] if f else None
                open(f'{a.out}/{n}t.jpg', 'wb').write(shot2)
                here = shot2
                rh = r.get('heading_deg')
                if pose.get('x_cm') is not None and rh is not None:
                    memory.append((pose['x_cm'], pose['y_cm'], rh, free2))
            else:
                here = None
        cm = plan['cm']
        way = ahead if abs(turn) < 3 else None
        if has_sensor and abs(turn) >= 3:
            way = sensor(car)
            if way is not None and turned is not None and pose.get('x_cm') is not None:
                rh = car.get('status').get('heading_deg')
                if rh is not None:
                    ranges.append([rh, way])
        if free_way is None:
            cm = min(cm, 20)
            note = 'no measurement that way: 20 cm at most'
        else:
            cm = int(min(cm, free_way - KEEP_CM))
            note = f'measured {free_way:.0f} cm free'
        if way:  # the sensor sees what is right in front (the camera's floor view starts farther out)
            cm = int(min(cm, way - RANGE_KEEP_CM))
            note += f', sensor {way} cm'
        moved = {}
        shot = here
        if cm >= 5:
            shot = None
            moved = car.get(f'move?dir=forward&cm={cm}&speed={SPEED}&photo=1')
            if moved.get('blocked_by') == 'range':
                shot = shot_of(car, moved)  # stopped before it: no need to back off
            elif moved.get('blocked') or moved.get('stuck'):
                car.get(f'move?dir=backward&cm=12&speed={SPEED}')
            else:
                shot = shot_of(car, moved)
        hit = (moved.get('blocked') and moved.get('blocked_by') != 'range') or moved.get('stuck')
        result = ((f"(the model wanted {plan['model_turn_deg']:+d}°, measured blocked from here) " if 'model_turn_deg' in plan else '')
                  + f"turned {turn:+d}°, {note}, drove {moved.get('cm', 0)} of {plan['cm']} cm"
                  + (' -> HIT something, backed off 12 cm' if hit else '')
                  + (' -> the distance sensor stopped it in front of something' if moved.get('blocked_by') == 'range'
                     else ''))
        history.append(f"{n}: saw: {plan.get('see', '')[:140]} -> {result}")
        rec = {'n': n, 't': round(t0, 1), 'pose': pose, 'free': free, 'plan': plan, 'turned': turned,
               'free_way': free_way, 'cm': cm, 'ranges': ranges, 'move': {k: v for k, v in moved.items() if k != 'trace'},
               'scale': round(res['scale'], 3), 'battery_v': v,
               's_depth': round(t1 - t0, 1), 's_model': round(t2 - t1, 1), 's_total': round(time.time() - t0, 1)}
        with open(f'{a.out}/log.jsonl', 'a') as fh:
            fh.write(json.dumps(rec) + '\n')
        print(f"{n}: [{rec['s_depth']}/{rec['s_model']}/{rec['s_total']}s] {result} | {plan.get('why', '')[:80]}",
              flush=True)


if __name__ == '__main__':
    main()
