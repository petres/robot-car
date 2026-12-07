"""End-to-end test of the backend against fakecar.py.

usage (from web/): pixi run test-backend   (needs ports 8899, 18100, 18180, 18181)
"""
import json
import math
import os
import subprocess
import sys
import time

import requests

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'server'))
from odometry import pwm_seconds  # noqa: E402

TESTS = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.dirname(TESTS)
HERE = os.path.join(TESTS, '.work')  # config, logs
os.makedirs(HERE, exist_ok=True)
PY = sys.executable
API = 'http://127.0.0.1:8899'
CAR, CAM, CTRL = 18100, 18181, 18180
failures = []


def check(name, cond, detail=''):
    print(('PASS ' if cond else 'FAIL ') + name + (f'  [{detail}]' if detail else ''), flush=True)
    if not cond:
        failures.append(name)


def write_config(port=CAR):
    cfg = {'host': '127.0.0.1', 'api': {'port': port},
           'stream': {'port': CAM, 'path': 'stream', 'control_port': CTRL, 'rotate180': True,
                      'controls': {'gainceiling': 4}},
           'servo': True, 'deadman_ms': 1000,
           'car': {'length_cm': 24, 'width_cm': 16, 'height_cm': 10, 'camera_height_cm': 2, 'camera_position': 'front centre'}, 'log_dir': HERE, 'log_level': 'INFO',
           'distance': {'battery_v': 7.62, 'measured': [[v, t, round(0.3 * pwm_seconds(v, t, 40), 1)]
                                                        for v in (70, 100, 150) for t in (1000, 2000)]},
           'uno': {'gyro_gain': 5.8, 'gyro_sign': -1, 'straight_kp': 2, 'straight_ki': 1, 'push_deg': 12,
                   'push_ms': 500}}
    with open(os.path.join(HERE, 'config.json'), 'w') as f:
        json.dump(cfg, f)


def start_fake(*extra, log='fake.log'):
    out = open(os.path.join(HERE, log), 'w')
    p = subprocess.Popen([sys.executable, os.path.join(TESTS, 'fakecar.py'), str(CAR), str(CAM), str(CTRL), *extra],
                         stdout=out, stderr=subprocess.STDOUT)
    time.sleep(0.5)
    return p


def fake_log(log='fake.log'):
    with open(os.path.join(HERE, log)) as f:
        return f.read()


def post(path, **data):
    t = time.monotonic()
    r = requests.post(API + path, json=data, timeout=30)
    return r.json(), time.monotonic() - t


def status():
    return requests.get(API + '/status', timeout=5).json()


def move(seq, client='A', d1=1, speed=100, h=None):
    m = {'N': 102, 'D1': d1, 'D2': speed}
    if h:
        m['H'] = h
    return post('/send', message=json.dumps(m), client=client, seq=seq)[0]


for name in ('robot-car.log',):
    if os.path.exists(os.path.join(HERE, name)):
        os.remove(os.path.join(HERE, name))
write_config()
fake = start_fake()
env = dict(os.environ, ROBOT_CAR_CONFIG=os.path.join(HERE, 'config.json'))
server = subprocess.Popen([PY, '-m', 'flask', '--app', 'api', 'run', '-p', '8899'], cwd=os.path.join(WEB, 'server'),
                          env=env, stdout=open(os.path.join(HERE, 'server.out'), 'w'), stderr=subprocess.STDOUT)
for _ in range(50):
    try:
        requests.get(API + '/status', timeout=1)
        break
    except requests.ConnectionError:
        time.sleep(0.2)

sys.path.insert(0, os.path.join(WEB, 'server'))
import robot as robot_module  # noqa: E402


def settings_cmds(log):
    return [json.loads(l.split(' cmd ')[1]) for l in log.split('\n') if ' cmd ' in l and '"H":"cfg' in l]


try:
    # the config's "uno" section -> UNO commands
    c = robot_module.uno_settings({'gyro_rest': 160, 'gyro_gain': 5.8, 'impact_g': 2.5, 'push_deg': 0})
    check('uno settings: commands, N:125 last', c == [('gyro_gain', {'N': 126, 'D1': 580}), ('push', {'N': 128, 'D1': 0, 'D2': 400}),
                                                      ('impact', {'N': 121, 'D1': 25}), ('gyro_rest', {'N': 125, 'D1': 160})], c)
    try:
        robot_module.uno_settings({'gyro_gian': 5.8})
        check('uno settings: a typo is an error', False)
    except ValueError as e:
        check('uno settings: a typo is an error', 'gyro_gian' in str(e), e)
    check('uno settings: led off / status / colour', [robot_module.led_command(v) for v in ('off', 'Status', '#ff8000')]
          == [{'N': 132, 'D1': 0}, {'N': 132, 'D1': 1}, {'N': 132, 'D1': 2, 'D2': 0xFF8000}]
          and robot_module.uno_settings({'led': 'off', 'gyro_rest': 1})[0] == ('led', {'N': 132, 'D1': 0}))
    try:
        robot_module.led_command('pink')
        check('uno settings: led pink is an error', False)
    except ValueError:
        check('uno settings: led pink is an error', True)
    p = robot_module.parse_settings('580,1,0,25,5,10,400,0,160,1,40,2,30')
    check('N:131 answer with the LED mode and brightness parsed', p['led'] == 'colour' and p['led_brightness'] == 30, p)
    check('uno settings: led_brightness', robot_module.uno_settings({'led_brightness': 5})
          == [('led_brightness', {'N': 133, 'D1': 5})])
    check('N:131 answer with the range stop', (robot_module.parse_settings('580,1,0,25,5,10,400,0,160,1,40,2,30,15')
                                               or {}).get('range_stop_cm') == 15)
    check('uno settings: range_stop_cm', robot_module.uno_settings({'range_stop_cm': 12})
          == [('range_stop', {'N': 134, 'D1': 12})])
    p = robot_module.parse_settings('580,1,0,25,5,10,400,0,160,1,40')
    check('N:131 answer parsed', p == {'gyro_gain': 5.8, 'gyro_sign': 1, 'gyro_learning': False, 'straight_kp': 2.5,
                                        'straight_ki': 0.5, 'push_deg': 10, 'push_ms': 400, 'impact_g': 0, 'gyro_rest': 160,
                                        'gyro_range': 1, 'turn_coast_ms': 40} and robot_module.parse_settings('1,2') is None, p)

    # sending before connecting must fail and must not be replayed later
    r = move(1, client='early')
    check('send while disconnected is refused', r['valid'] is False, r.get('error'))

    r, dt = post('/connect')
    check('connect car + camera', r['valid'] and r['robot']['valid'] and r['camera']['valid'], f'{r} {dt:.2f}s')
    time.sleep(2.5)
    s = status()
    check('alive with heartbeats glued to replies', s['is_alive'], s)
    time.sleep(1.5)
    st = requests.get(API + '/status', timeout=5).json()
    check('battery voltage from the heartbeat answer, not listed as received', st.get('battery_v') == 7.62
          and not any(r['message'].startswith('{V_') for r in st['received']), st.get('battery_v'))
    b = requests.get(API + '/board', timeout=5).json()
    check('board status passed through', b.get('valid') and b.get('reset_reason') == 'brownout' and b.get('rssi') == -50, b)
    check('board status logged on connect', 'camera board: ' in open(os.path.join(HERE, 'robot-car.log')).read())
    check('camera rotated via /control', 'var=vflip&val=1' in fake_log() and 'var=hmirror&val=1' in fake_log())
    check('configured camera controls sent', 'var=gainceiling&val=4' in fake_log())
    check('heading in /status, not listed as received', st.get('heading_deg') == 0
          and not any(r['message'].startswith('{Y_') for r in st['received']), st.get('heading_deg'))
    check('no early command replayed', '"D2":100' not in fake_log())
    sent = [{k: v for k, v in x.items() if k != 'H'} for x in settings_cmds(fake_log())]
    check('uno settings sent after connecting, then read back', sent == [
        {'N': 126, 'D1': 580}, {'N': 129, 'D1': -1}, {'N': 130, 'D1': 20, 'D2': 10}, {'N': 128, 'D1': 12, 'D2': 500},
        {'N': 131}], sent)
    us = st.get('uno_settings', {})
    check('uno settings state in /status, not listed as received', us.get('state') == 'ok' and us.get('errors') == []
          and us.get('uno', {}).get('gyro_gain') == 5.8 and us['uno'].get('gyro_sign') == -1
          and not any(r['message'].startswith('{cfg') for r in st['received']), us)
    post('/send', message='{"N":999}', client='T', seq=1)  # the fake UNO restarts
    time.sleep(2)
    st = status()
    check('{ready}: the settings are sent again', len(settings_cmds(fake_log())) == 10 and st['uno_restarts'] == 1
          and st['uno_settings']['state'] == 'ok', st)

    # ordering: seq 3 (stop) arrives before seq 2 (move) -> seq 2 dropped
    move(1, h='m1')
    r3 = move(3, d1=9, speed=0)
    r2 = move(2, d1=2, speed=111)
    time.sleep(0.5)
    check('stale move dropped after newer stop', r2.get('dropped') is True and r3.get('dropped') is False, r2)
    check('stale move never reaches the car', '"D2":111' not in fake_log())
    check('reply to H command received', any(m['message'] == '{m1_ok}' for m in status()['received']))

    # keepalive pings keep a driving car going
    move(4, speed=120)
    for _ in range(12):
        post('/ping', client='A')
        time.sleep(0.25)
    s = status()
    check('pinging client keeps driving', s['moving'] and s['deadman_stops'] == 0, s)

    # another client's pings do not keep client A's car alive
    t0 = time.monotonic()
    while time.monotonic() - t0 < 2:
        post('/ping', client='B')
        time.sleep(0.25)
    s = status()
    log = fake_log()
    check('dead-man stops car when driver goes silent', s['deadman_stops'] == 1 and not s['moving'], s)
    check('car received {"N":100} from dead-man', log.count('cmd {"N":100}') == 1, log.count('cmd {"N":100}'))

    # stream: only new frames, intact although frame bytes contain header end + boundary
    frames, sizes = 0, set()
    real = os.path.getsize(os.path.join(WEB, 'server', 'assets', 'dummy-800x600.jpg'))
    with requests.get(API + '/stream', stream=True, timeout=5) as resp:
        buf, t0 = b'', time.monotonic()
        for chunk in resp.iter_content(8192):
            buf += chunk
            while b'\r\n\r\n' in buf:
                head, rest = buf.split(b'\r\n\r\n', 1)
                n = int(head.split(b'Content-Length: ')[1])
                if len(rest) < n + 2:
                    break
                frame, buf = rest[:n], rest[n + 2:]
                frames += 1
                sizes.add((len(frame), frame[:2] == b'\xff\xd8', frame[-2:] == b'\xff\xd9'))
            if time.monotonic() - t0 > 3:
                break
    check('stream sends new frames only (~5 fps, not 33)', 10 <= frames <= 20, f'{frames} frames in 3 s')
    check('frames intact (tricky frames whole, all with jpeg markers)',
          (5000 + 2 + 4 + 2 + 30 + 2 + 28 + 2, True, True) in sizes and all(a and b for _, a, b in sizes), sizes)

    # disconnect is quick and the car stops
    r, dt = post('/disconnect')
    time.sleep(0.3)
    check('disconnect fast', r['valid'] and dt < 1.5, f'{dt:.2f}s')
    check('car saw the client leave and stopped', 'car-client-closed' in fake_log())
    r = move(10)
    check('send after disconnect refused', r['valid'] is False)

    # reconnect: nothing replayed, fresh sequence numbers accepted
    n_before = fake_log().count('cmd ') - len(settings_cmds(fake_log()))
    post('/connect')
    time.sleep(1.5)
    check('no replay on reconnect (only the settings again)', fake_log().count('cmd ') - len(settings_cmds(fake_log()))
          == n_before and len(settings_cmds(fake_log())) == 15)
    r = move(1, client='A', d1=9, speed=0)
    check('sequence numbers reset on reconnect', r.get('dropped') is False, r)

    # simple API (/photo, /move, /stop) for scripts and LLM agents
    def cmds_since(n):
        lines = [l for l in fake_log().split('\n') if ' cmd ' in l]
        return [(float(l.split()[0]), json.loads(l.split(' cmd ')[1])) for l in lines[n:]]

    r = requests.get(API + '/', timeout=5)
    check('docs at /', r.ok and 'markdown' in r.headers['content-type'] and '/move?dir=' in r.text, r.headers['content-type'])
    check('docs at /: this car\'s geometry appended', '## This car' in r.text and '24 cm long, 16 cm wide' in r.text
          and 'front centre, 2 cm above the floor' in r.text and 'at least 11 cm free below' in r.text and 'F = 554 at 640 px, 693 at 800 px' in r.text,
          r.text[r.text.find('## This car'):])
    r = requests.get(API + '/car', timeout=5).json()
    dist = r.pop('distance', None) or {}
    check('/car: distance model fitted to the measured moves', 37 <= dist.get('p0', 0) <= 43
          and abs(dist.get('k', 0) - 0.3) < 0.03, dist)
    check('/car: config values plus the default field of view', r == {'valid': True, 'length_cm': 24, 'width_cm': 16,
          'height_cm': 10,
          'camera_height_cm': 2, 'camera_position': 'front centre', 'camera_fov_deg': 60}, r)
    r = requests.get(API + '/photo', timeout=10)
    check('/photo: a JPEG', r.ok and r.headers['content-type'] == 'image/jpeg' and r.content[:2] == b'\xff\xd8', r.status_code)
    import camera as camera_module
    n_ctrl = fake_log().count('var=framesize')
    t = time.monotonic()
    r = requests.get(API + '/photo', params={'res': 'high'}, timeout=15)
    dt = time.monotonic() - t
    ctrl = [l.split('var=framesize&val=')[1] for l in fake_log().split('\n') if 'var=framesize' in l][n_ctrl:]
    check('/photo?res=high: 1600x1200, camera switched there and back', r.ok
          and camera_module.jpeg_size(r.content) == (1600, 1200) and ctrl == ['15', '11'] and dt < 3,
          f'{dt:.2f}s {camera_module.jpeg_size(r.content)} {ctrl}')
    r = requests.get(API + '/photo', params={'res': 'low'}, timeout=15)
    check('/photo?res=low: 640x480', r.ok and camera_module.jpeg_size(r.content) == (640, 480), camera_module.jpeg_size(r.content))
    r = requests.get(API + '/photo', timeout=15)
    check('/photo after that: back at the stream size', r.ok and camera_module.jpeg_size(r.content) in ((800, 600), None))
    r = requests.get(API + '/photo', params={'res': 'huge'}, timeout=5)
    check('/photo?res=huge refused', r.status_code == 400 and 'low, medium, high' in r.json()['error'], r.text)
    n = fake_log().count(' cmd ')
    t = time.monotonic()
    r = requests.get(API + '/move', params={'dir': 'forward', 'ms': 600, 'speed': 60}, timeout=10).json()
    dt = time.monotonic() - t
    c = cmds_since(n)
    check('/move: soft start, holds, then stops', r['valid'] and [x['D2'] for _, x in c] == [20, 40, 60, 0]
          and c[-1][1]['D1'] == 9 and 0.55 < dt < 1.0 and 0.5 < c[-1][0] - c[0][0] < 0.75, f'{dt:.2f}s {r} {c}')
    n = fake_log().count(' cmd ')
    r = requests.get(API + '/move', params={'dir': 'left', 'ms': 400, 'speed': 100}, timeout=10).json()
    check('/move: turns on the spot at 60 %', r['speed'] == 60 and cmds_since(n)[-2][1] == {'N': 102, 'D1': 3, 'D2': 60}, r)
    r = requests.get(API + '/move', params={'dir': 'up'}, timeout=5)
    check('/move: bad direction refused', r.status_code == 400 and 'forward' in r.json()['error'], r.text)
    # a long move, ended by /stop from another request; meanwhile a second move is refused
    import threading
    res = {}
    th = threading.Thread(target=lambda: res.update(r=requests.get(API + '/move', params={'dir': 'backward', 'ms': 3000},
                                                                     timeout=10).json()))
    t = time.monotonic()
    n_stop = fake_log().count(' cmd ')
    th.start()
    time.sleep(0.5)
    busy = requests.get(API + '/move', params={'dir': 'forward'}, timeout=5).status_code
    time.sleep(1.5)  # longer than the dead-man timeout: the move keeps it fed
    moving = status()['moving']
    requests.get(API + '/stop', timeout=5)
    th.join()
    dt = time.monotonic() - t
    check('/move: second move refused while one runs', busy == 409, busy)
    check('/move: long move not cut by the dead-man switch', moving and status()['deadman_stops'] == 1, status())
    check('/stop ends a running move', res['r']['interrupted'] and dt < 2.6
          and {'N': 100} in [x for _, x in cmds_since(n_stop)], f'{dt:.2f}s {res}')
    n = fake_log().count(' cmd ')
    r = requests.get(API + '/look', params={'angle': 200}, timeout=5).json()
    check('/look (config servo): servo command, angle clamped', r['angle'] == 180
          and cmds_since(n)[0][1] == {'N': 5, 'D1': 1, 'D2': 180}, r)
    # /turn: the car turns by the gyro and reports the angle
    n = fake_log().count(' cmd ')
    t = time.monotonic()
    r = requests.get(API + '/turn', params={'dir': 'right', 'deg': 90}, timeout=10).json()
    dt = time.monotonic() - t
    c = cmds_since(n)
    check('/turn: N:120 sent, waits for the car, reports the measured angle', r.get('turned') == 89
          and c[0][1]['N'] == 120 and {k: c[0][1][k] for k in ('D1', 'D2', 'D3')} == {'D1': 4, 'D2': 90, 'D3': 90}
          and c[-1][1] == {'N': 102, 'D1': 9, 'D2': 0} and 0.7 < dt < 2, f'{dt:.2f}s {r} {c}')
    check('/turn: fresh heading in the answer', r.get('heading_deg') == 89 and r.get('blocked') is False, r)
    r = requests.get(API + '/turn', params={'dir': 'forward'}, timeout=5)
    check('/turn: only left or right', r.status_code == 400, r.text)
    stops = status()['deadman_stops']
    res = {}
    th = threading.Thread(target=lambda: res.update(r=requests.get(API + '/turn', params={'dir': 'left', 'deg': 360},
                                                                     timeout=10).json()))
    t = time.monotonic()
    th.start()
    time.sleep(1.5)  # longer than the dead-man timeout
    busy = requests.get(API + '/move', params={'dir': 'forward'}, timeout=5).status_code
    requests.get(API + '/stop', timeout=5)
    th.join()
    dt = time.monotonic() - t
    check('/turn: not cut by the dead-man switch, blocks other moves, /stop ends it with the angle so far', status()['deadman_stops'] == stops
          and busy == 409 and res['r']['interrupted'] and 100 < (res['r']['turned'] or 0) < 359 and dt < 2.5,
          f'{dt:.2f}s {res}')
    # bumping into something: the car stops by itself and says {blocked}
    t = time.monotonic()
    r = requests.get(API + '/move', params={'dir': 'forward', 'ms': 2000, 'speed': 77}, timeout=10).json()
    dt = time.monotonic() - t
    check('/move: blocked by a bump, ends early', r.get('blocked') is True and not r['interrupted'] and dt < 1.5,
          f'{dt:.2f}s {r}')
    check('/move: the gyro twist tells the side that hit', r.get('hit') == {'side': 'right', 'twist_deg': 15}
          and r.get('blocked_by') == 'push', r)
    check('/move: distance ahead in the answer', r.get('range_cm') == 87, r)
    r = requests.get(API + '/move', params={'dir': 'forward', 'ms': 2000, 'speed': 76}, timeout=10).json()
    check('/move: stopped by the distance sensor: blocked_by range, no hit side', r.get('blocked') is True
          and r.get('blocked_by') == 'range' and 'hit' not in r, r)
    r = requests.get(API + '/camera', params={'quality': 8, 'ae_level': 5}, timeout=5).json()
    check('/camera: changes sent to the board (out of range: clamped) and kept for the next connect',
          r.get('valid') and r.get('changed') == {'quality': 8, 'ae_level': 2} and 'var=quality&val=8' in fake_log()
          and 'quality' in r, r)
    r = requests.get(API + '/range', timeout=5).json()
    check('/range: distance ahead', r.get('valid') and r.get('range_cm') == 87, r)
    check('/status: range_cm', status().get('range_cm') == 87, status())
    # sharp photos: taken once the car has rested for 0.7 s
    requests.get(API + '/move', params={'dir': 'forward', 'ms': 100}, timeout=10)
    t = time.monotonic()
    r = requests.get(API + '/photo', timeout=10)
    settled = time.monotonic() - t
    t = time.monotonic()
    requests.get(API + '/photo', timeout=10)
    plain = time.monotonic() - t
    check('/photo right after a move waits until the car rests', r.ok and settled > 0.6 and plain < 0.6,
          f'{settled:.2f}s then {plain:.2f}s')
    r = requests.get(API + '/move', params={'dir': 'forward', 'ms': 100, 'photo': 1}, timeout=10).json()
    p = requests.get(API + r.get('photo', '/missing'), timeout=5)
    check('/move?photo=1: link to a photo taken after the move', p.ok and p.content[:2] == b'\xff\xd8'
          and r['ms'] < 300, r)
    check('/shots: unknown photo is a 404', requests.get(API + '/shots/99999.jpg', timeout=5).status_code == 404)
    # look around
    n_ctrl = fake_log().count('var=framesize')
    r = requests.get(API + '/scan', params={'n': 2, 'res': 'high'}, timeout=30).json()
    sizes = [camera_module.jpeg_size(requests.get(API + x['url'], timeout=5).content) for x in r.get('photos', [])]
    check('/scan?res=high: all photos 1600x1200, one switch for the whole scan', sizes == [(1600, 1200)] * 2
          and fake_log().count('var=framesize') - n_ctrl == 2, sizes)
    t = time.monotonic()
    r = requests.get(API + '/scan', params={'n': 4}, timeout=30).json()
    dt = time.monotonic() - t
    ok_photos = all(requests.get(API + x['url'], timeout=5).content[:2] == b'\xff\xd8' for x in r.get('photos', []))
    check('/scan?n=4: 4 photos, 3 turns aimed at 90/180/270 degrees', [x['turned_deg'] for x in r.get('photos', [])]
          == [0, 89, 179, 269] and [(x['heading_deg'] - r['photos'][0]['heading_deg']) % 360 for x in r['photos']]
          == [0, 89, 179, 269] and ok_photos,
          f'{dt:.1f}s {r}')
    check('/scan: ends facing the way it started', min((r.get('heading_deg', 99) - r['photos'][0]['heading_deg']) % 360,
                                                       (r['photos'][0]['heading_deg'] - r.get('heading_deg', 99)) % 360) <= 3, r)
    # the UNO's LED
    n = fake_log().count(' cmd ')
    r = requests.get(API + '/led', params={'color': '#00ff00'}, timeout=5).json()
    check('/led?color=: N:132 colour, answered ok', r.get('valid') and cmds_since(n)[0][1]['D2'] == 0x00FF00, r)
    r = requests.get(API + '/led', params={'mode': 'status'}, timeout=5).json()
    check('/led?mode=status', r.get('valid') and r['led'] == 'status', r)
    n = fake_log().count(' cmd ')
    r = requests.get(API + '/led', params={'mode': 'off', 'brightness': 4}, timeout=5).json()
    check('/led?mode=off&brightness=4: both sent', r.get('valid') and r['brightness'] == 4
          and [x['N'] for _, x in cmds_since(n)] == [132, 133], r)
    r = requests.get(API + '/led', params={'brightness': 300}, timeout=5)
    check('/led?brightness=300 refused', r.status_code == 400, r.text)
    r = requests.get(API + '/led', params={'mode': 'disco'}, timeout=5)
    check('/led?mode=disco refused', r.status_code == 400 and '#ff8000' in r.json()['error'], r.text)
    # drive slowly with a photo every second on the way
    n = fake_log().count(' cmd ')
    t = time.monotonic()
    r = requests.get(API + '/drive', params={'s': 2.3, 'speed': 60}, timeout=20).json()
    dt = time.monotonic() - t
    c = cmds_since(n)
    photos = r.get('photos', [])
    ok_photos = all(requests.get(API + x['url'], timeout=5).content[:2] == b'\xff\xd8' for x in photos)
    check('/drive: soft start, holds, stops; photos at the start, every second while driving, after the stop',
          r['valid'] and [x['D2'] for _, x in c if x['N'] == 102] == [20, 40, 60, 0]
          and [x['moving'] for x in photos] == [False, True, True, False]
          and [round(x['t']) for x in photos[1:3]] == [1, 2] and photos[-1]['t'] >= 2.3
          and all(x['heading_deg'] is not None for x in photos) and ok_photos and 2.9 < dt < 5
          and r['stuck'] is False and photos[2]['change'] > 5, f'{dt:.2f}s {r} {c}')
    r = requests.get(API + '/drive', params={'s': 3, 'speed': 77}, timeout=20).json()
    check('/drive: blocked by a bump, ends early with a photo after the stop', r.get('blocked') is True
          and r['ms'] < 1000 and r['photos'][-1]['moving'] is False, r)
    check('/drive: hit side in hits', [h.get('side') for h in r.get('hits', [])] == ['right'], r)
    turns_before = fake_log().count('"N":120')
    r = requests.get(API + '/drive', params={'s': 4, 'speed': 77, 'on_hit': 'deflect'}, timeout=40).json()
    check('/drive?on_hit=deflect: dodges each hit (back, turn left away, sidestep, turn back), at most 3 times',
          [h['side'] for h in r.get('hits', [])] == ['right'] * 4 and r['blocked'] is True
          and fake_log().count('"N":120') - turns_before == 6, r)
    r = requests.get(API + '/drive', params={'s': 3, 'speed': 76, 'on_hit': 'deflect'}, timeout=20).json()
    check('/drive?on_hit=deflect: a distance sensor stop is not dodged (no side)', r.get('blocked') is True
          and r.get('blocked_by') == 'range' and not r.get('hits') and r.get('range_cm') == 87, r)
    r = requests.get(API + '/drive', params={'dir': 'forward-left', 'on_hit': 'deflect'}, timeout=5)
    check('/drive?on_hit=deflect on a curve: refused', r.status_code == 400, r.text)
    r = requests.get(API + '/drive', params={'s': 6, 'speed': 78}, timeout=20).json()
    check('/drive: stuck (driving, picture unchanged) stops it', r.get('stuck') is True and not r['blocked']
          and 2000 < r['ms'] < 3500, r)
    r = requests.get(API + '/move', params={'dir': 'forward', 'ms': 3000, 'speed': 78}, timeout=20).json()
    check('/move: stuck too', r.get('stuck') is True, r)
    r = requests.get(API + '/drive', params={'dir': 'left'}, timeout=5)
    check('/drive: no turning on the spot', r.status_code == 400 and '/turn' in r.json()['error'], r.text)
    r = requests.get(API + '/drive', params={'s': 'nan'}, timeout=5)
    check('/drive: s must be a number', r.status_code == 400, r.text)
    res = {}
    th = threading.Thread(target=lambda: res.update(r=requests.get(API + '/drive', params={'s': 10, 'every': 0.5},
                                                                     timeout=20).json()))
    t = time.monotonic()
    th.start()
    time.sleep(2.4)  # the first photo waits until the car has rested after the last move
    requests.get(API + '/stop', timeout=5)
    th.join()
    dt = time.monotonic() - t
    check('/drive: /stop ends it, photos every 0.5 s until then', res['r']['interrupted'] and dt < 4.5
          and sum(x['moving'] for x in res['r']['photos']) >= 2, f'{dt:.2f}s {res}')
    # photos with scales, distances, position, driving to a target and back (the fake car's little room)
    from PIL import Image
    import io as io_module
    import math

    def world():
        lines = [l for l in fake_log().split('\n') if ' world ' in l]
        x, y, h = lines[-1].split(' world ')[1].split()
        return float(x), float(y), int(h)

    post('/send', message='{"N":998}', client='W', seq=1)  # the car back at the start, heading 0
    time.sleep(1.5)
    requests.get(API + '/pose', params={'reset': 1}, timeout=5)
    for _ in range(5):  # the fake camera sends a broken frame now and then (parser test): take a readable one
        r = requests.get(API + '/photo', params={'grid': 1}, timeout=10)
        try:
            img = Image.open(io_module.BytesIO(r.content))
            img.load()
            break
        except Exception:
            img = None
    check('/photo?grid=1: a readable photo, kept as a shot (X-Shot header)', img is not None and img.size == (800, 600)
          and r.headers.get('X-Shot', '').startswith('/shots/'), r.headers)
    raw = requests.get(API + '/photo', timeout=10).content
    check('/photo?grid=1: scales drawn on it', img is not None and r.content != raw)
    # the floor in perspective (drawn() falls back to the plain photo on errors, so check the overlay directly)
    import overlay
    horizon, lines, marks, _ = overlay.floor_view(640, 480, 60, {'left': -8, 'right': 8, 'camera_height': 2,
                                                               'horizon': 0.625})
    f = overlay.focal(640, 60)
    rows = {d: y for d, y, _, _ in marks}
    check('floor view: horizon, track lines entering through the side edges, 50 cm row = horizon + F*2/50',
          horizon == 300 and lines[0][0] == 0 and lines[1][0] == 640 and abs(rows[50] - (300 + f * 2 / 50)) < 0.01
          and all(xl < 320 < xr for _, _, xl, xr in marks), (horizon, lines, marks))
    plain = io_module.BytesIO()
    Image.new('RGB', (640, 480), (90, 90, 90)).save(plain, 'JPEG')
    drawn = overlay.annotate(plain.getvalue(), 60, grid=True, floor={'left': -8, 'right': 8, 'camera_height': 2})
    check('floor view drawn on a photo', drawn != overlay.annotate(plain.getvalue(), 60, grid=True))
    # a camera turned 3° right of the heading: straight ahead (and the track's middle) left of the photo's middle
    ahead = overlay.column_at(0, 640, 60, 3)
    _, _, yawed, _ = overlay.floor_view(640, 480, 60, {'left': -8, 'right': 8, 'camera_height': 2,
                                                       'horizon': 0.625, 'yaw': 3})
    check('camera yaw: 0° left of the middle, degrees_at inverts column_at, track centred on straight ahead',
          abs(ahead - (320 - f * math.tan(math.radians(3)))) < 0.01
          and abs(overlay.degrees_at(ahead, 640, 60, 3)) < 1e-9
          and all(abs((xl + xr) / 2 - ahead) < 1 for d, _, xl, xr in yawed if d >= 50), (ahead, yawed))
    # /measure: a point of a photo from the camera geometry (test car: 16 cm wide, 10 high, camera 2 cm, fov 60)
    shot = requests.get(API + '/photo', timeout=10).headers.get('X-Shot')
    f800 = overlay.focal(800, 60)
    m = requests.get(API + '/measure', params={'shot': shot, 'x': 400 + f800 * 20 / 50, 'y': 300 + f800 * 2 / 50},
                     timeout=5).json()
    check('/measure: turn_deg from the turning axis (camera 12 cm ahead of it: half the length): atan(20 / 62)',
          m.get('turn_deg') == round(math.degrees(math.atan2(20, 62)), 1), m)
    check('/measure: a floor point 50 cm ahead, 20 cm right: distance, side, outside the track, not in the way',
          m.get('distance_cm') == 50 and m.get('side_cm') == 20 and m.get('outside_track_cm') == 12
          and m.get('in_the_way') is False and m.get('distance_from') == 'floor', m)
    m = requests.get(API + '/measure', params={'shot': shot, 'x': 400, 'y': 300 - f800 * 4 / 50,
                                               'foot_y': 300 + f800 * 2 / 50}, timeout=5).json()
    check('/measure: a rail 6 cm above the floor straight ahead is in the way', m.get('height_cm') == 6
          and m.get('in_the_way') is True, m)
    m = requests.get(API + '/measure', params={'shot': shot, 'x': 300, 'x2': 300 + f800 * 30 / 120, 'y': 250,
                                               'width_cm': 30}, timeout=5).json()
    check('/measure: distance from a known width', m.get('distance_cm') == 120 and m.get('distance_from') == 'width', m)
    m = requests.get(API + '/measure', params={'shot': shot, 'x': 400, 'y': 200}, timeout=5).json()
    check('/measure: above the horizon without foot_y: no distance, a note', 'distance_cm' not in m and m.get('note'), m)
    r = requests.get(API + '/measure', params={'shot': '/shots/99999.jpg', 'x': 1, 'y': 1}, timeout=5)
    check('/measure: unknown photo 404', r.status_code == 404, r.text)
    r = requests.get(API + '/', timeout=5)
    check('docs at /: distance calibration listed', 'Distance: calibrated from 6 measured moves' in r.text,
          r.text[r.text.find('- Distance'):][:200])
    r = requests.get(API + '/move', params={'dir': 'forward', 'cm': 30}, timeout=10).json()
    x, y, h = world()
    check('/move?cm=30: drives about 30 cm (fake world), answer and position say so', abs(y - 30) < 5 and abs(x) < 1
          and abs(r.get('cm', 0) - 30) < 3 and abs(r['pose']['y_cm'] - 30) < 3 and r['speed'] == 100,
          f'world {x:.1f} {y:.1f} {r}')
    r = requests.get(API + '/move', params={'dir': 'forward', 'cm': 500}, timeout=10)
    check('/move?cm=500: too far for one move', r.status_code == 400 and '/goto' in r.json()['error'], r.text)
    r = requests.get(API + '/move', params={'dir': 'left', 'cm': 5}, timeout=10)
    check('/move?cm= with a turn on the spot refused', r.status_code == 400, r.text)
    x0, y0, _ = world()
    r = requests.get(API + '/drive', params={'cm': 40, 'speed': 100, 'every': 1}, timeout=30).json()
    x1, y1, _ = world()
    check('/drive?cm=40: drives about 40 cm, with photos', abs(math.hypot(x1 - x0, y1 - y0) - 40) < 8
          and abs(r.get('cm', 0) - 40) < 8 and len(r.get('photos', [])) >= 2, r)
    r = requests.get(API + '/drive', params={'cm': 900, 'speed': 60}, timeout=10)
    check('/drive?cm=900: too far for one drive', r.status_code == 400, r.text)
    # mark the target in a photo, then /approach it
    shot, img = None, None
    for _ in range(5):
        r = requests.get(API + '/move', params={'dir': 'forward', 'ms': 50, 'speed': 1, 'photo': 1}, timeout=10).json()
        try:
            data = requests.get(API + r['photo'], timeout=5).content
            Image.open(io_module.BytesIO(data)).load()
            shot = r['photo']
            break
        except Exception:
            pass

    def target_box():
        x, y, h = world()
        tx, ty = 60 - x, 200 - y
        d = math.hypot(tx, ty)
        cx = 400 + 400 / math.tan(math.radians(30)) * math.tan(math.atan2(tx, ty) - math.radians(h))
        w = 20 * 400 / math.tan(math.radians(30)) / d
        return f'{cx - w / 2:.0f},{300 - 693 * 28 / d:.0f},{cx + w / 2:.0f},{300 + 693 * 2 / d:.0f}'
    box = target_box()
    t = time.monotonic()
    r = requests.get(API + '/approach', params={'shot': shot, 'box': box, 'size_cm': 20, 'cm': 60, 'grid': 1},
                     timeout=120).json()
    dt = time.monotonic() - t
    x, y, h = world()
    away = math.hypot(60 - x, 200 - y)
    b = r.get('box', [0, 0, 0, 0])
    check('/approach: turned towards the target and stopped about 60 cm before it', r.get('reached') is True
          and abs(away - 60) < 12 and abs((b[0] + b[2]) / 2 - 400) < 60 and any('turned' in s for s in r['steps'])
          and abs(r.get('distance_cm', 0) - 60) < 10, f'{dt:.1f}s world {x:.0f} {y:.0f} {h} away {away:.0f} {r}')
    p = requests.get(API + r.get('photo', '/missing'), timeout=5)
    check('/approach: final photo with the box', p.ok and p.content[:2] == b'\xff\xd8')
    r = requests.get(API + '/approach', params={'shot': shot, 'box': box}, timeout=10)
    check('/approach with a photo from before the car moved: refused', r.status_code == 409, r.text)
    r = requests.get(API + '/approach', params={'shot': shot, 'box': '1,2,3'}, timeout=10)
    check('/approach with a bad box: refused', r.status_code == 400, r.text)
    for _ in range(4):  # the fake stream sends a garbage frame every 4th (stream parser test): photo again
        r = requests.get(API + '/move', params={'dir': 'forward', 'ms': 50, 'speed': 1, 'photo': 1}, timeout=10).json()
        r = requests.get(API + '/approach', params={'shot': r['photo'], 'box': target_box(), 'size_cm': 20, 'cm': 25,
                                                    'speed': 78}, timeout=60).json()
        if 'cannot be read' not in r.get('error', ''):
            break
    check('/approach against a wall (picture does not change): stops stuck after one step',
          r.get('reason') == 'stuck' and len([s for s in r.get('steps', []) if 'cm' in s]) == 1, r)
    # back to the start
    r = requests.get(API + '/home', params={'face': 1}, timeout=60).json()
    x, y, h = world()
    hd = requests.get(API + '/pose', timeout=5).json()
    check('/home?face=1: back at the start (within 10 cm), facing the way it started', r.get('reached') is True
          and math.hypot(x, y) < 10 and min(h, 360 - h) <= 3 and abs(hd['pose']['x_cm']) < 3 and abs(hd['pose']['y_cm']) < 3,
          f'world {x:.1f} {y:.1f} {h} {r} {hd}')
    r = requests.get(API + '/goto', params={'x_cm': -40, 'y_cm': 40, 'heading_deg': 90}, timeout=60).json()
    x, y, h = world()
    check('/goto x -40 y 40, then facing 90', r.get('reached') is True and math.hypot(x + 40, y - 40) < 8
          and abs(h - 90) <= 3, f'world {x:.1f} {y:.1f} {h} {r}')
    r = requests.get(API + '/pose', params={'reset': 1}, timeout=5).json()
    check('/pose?reset=1: here is the start, facing 90', abs(r['pose']['start_heading_deg'] - 90) <= 2
          and r['pose']['x_cm'] == 0, r)
    requests.get(API + '/move', params={'dir': 'forward', 'cm': 20}, timeout=10)
    requests.get(API + '/turn', params={'dir': 'left', 'deg': 46}, timeout=10)
    r = requests.get(API + '/home', timeout=60).json()
    x, y, h = world()
    check('/home: back at the new start, no turn at the end', r.get('reached') is True
          and math.hypot(x + 40, y - 40) < 6 and 'turned' not in r['legs'][-1] and abs(h - 270) <= 5,
          f'world {x:.1f} {y:.1f} {h} {r}')
    r = requests.get(API + '/home', params={'face': 1}, timeout=60).json()
    x, y, h = world()
    check('/home?face=1 at the start: only turns to the start direction (90)', abs(h - 90) <= 3
          and len(r['legs']) == 1, f'world {x:.1f} {y:.1f} {h} {r}')
    r = requests.get(API + '/goto', params={'x_cm': 5}, timeout=10)
    check('/goto without y_cm refused', r.status_code == 400, r.text)
    # MCP: the same calls as tools
    def rpc(method, params=None, mid=1):
        r = requests.post(API + '/mcp', json={'jsonrpc': '2.0', 'id': mid, 'method': method, 'params': params or {}},
                          timeout=60)
        return r.json()

    r = rpc('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 't'}})
    res = r.get('result', {})
    check('mcp initialize: tools, instructions with the steering tips and this car', res.get('protocolVersion')
          == '2025-06-18' and 'tools' in res.get('capabilities', {}) and '## Steering tips' in res.get('instructions', '')
          and '24 cm long' in res['instructions'], r)
    n = requests.post(API + '/mcp', json={'jsonrpc': '2.0', 'method': 'notifications/initialized'}, timeout=5)
    check('mcp notification: 202, no body', n.status_code == 202 and not n.content, n.status_code)
    names = [t['name'] for t in rpc('tools/list').get('result', {}).get('tools', [])]
    check('mcp tools/list', {'look', 'drive', 'move', 'turn', 'scan', 'approach', 'goto', 'home', 'measure', 'pose', 'range', 'status', 'stop',
                             'led', 'pan_camera', 'camera'} == set(names), names)
    r = rpc('tools/call', {'name': 'look', 'arguments': {}})
    c = r.get('result', {}).get('content', [])
    check('mcp look: the shot name and the photo inline', len(c) == 2 and c[1]['type'] == 'image'
          and json.loads(c[0]['text'])['shot'].startswith('/shots/') and not r['result']['isError'], str(r)[:300])
    r = rpc('tools/call', {'name': 'move', 'arguments': {'dir': 'forward', 'cm': 10}})
    c = r.get('result', {}).get('content', [])
    data = json.loads(c[0]['text']) if c else {}
    check('mcp move cm=10: answer with the distance, photo inline', abs(data.get('cm', 0) - 10) < 2
          and [x['type'] for x in c] == ['text', 'text', 'image'], str(r)[:300])
    r = rpc('tools/call', {'name': 'drive', 'arguments': {'s': 1.2}})
    c = r.get('result', {}).get('content', [])
    check('mcp drive: all photos inline', sum(x['type'] == 'image' for x in c) == 3, [x['type'] for x in c])
    r = rpc('tools/call', {'name': 'turn', 'arguments': {'dir': 'up', 'deg': 5}})
    check('mcp turn with a bad direction: isError with the message', r.get('result', {}).get('isError') is True
          and 'left or right' in r['result']['content'][0]['text'], r)
    r = rpc('tools/call', {'name': 'status', 'arguments': {}})
    data = json.loads(r['result']['content'][0]['text'])
    check('mcp status: battery, heading, position', data.get('battery_v') == 7.62 and 'pose' in data, data)
    check('mcp unknown method / tool', rpc('resources/list').get('error', {}).get('code') == -32601
          and rpc('tools/call', {'name': 'fly'}).get('error', {}).get('code') == -32602)
    check('mcp GET: 405', requests.get(API + '/mcp', timeout=5).status_code == 405)
    # a brownout: the camera board restarts, car link and camera come back after a few seconds
    fake.kill()
    fake.wait()
    time.sleep(1.5)
    threading.Timer(3, lambda: globals().update(fake=start_fake(log='fake-restarted.log'))).start()
    t = time.monotonic()
    r = requests.get(API + '/photo', timeout=20)
    dt = time.monotonic() - t
    check('/photo after a brownout: retries until the camera is back', r.ok and 2.5 < dt < 10, f'{dt:.1f}s {r.status_code}')
    r = requests.get(API + '/move', params={'dir': 'forward', 'ms': 100}, timeout=20).json()
    check('/move after a brownout: reconnects the car', r['valid'], r)
    post('/disconnect')
    r = requests.get(API + '/photo', timeout=15)
    check('/photo connects by itself', r.ok and r.content[:2] == b'\xff\xd8', r.status_code)
    r = requests.get(API + '/move', params={'dir': 'forward', 'ms': 100}, timeout=15).json()
    check('/move connects by itself', r['valid'], r)

    # car disappears (closes connection): no busy loop, no hang
    fake.kill()
    fake.wait()
    time.sleep(3)
    lines_before = open(os.path.join(HERE, 'robot-car.log')).read().count('\n')
    time.sleep(1)
    lines_after = open(os.path.join(HERE, 'robot-car.log')).read().count('\n')
    s = status()
    check('car gone: not alive, log not spinning', not s['is_alive'] and lines_after - lines_before < 3,
          f'{s} log +{lines_after - lines_before}')
    r, dt = post('/connect')
    check('connect with car + camera offline fails fast with both errors',
          r['valid'] is False and r['camera']['valid'] is False and dt < 8, f'{dt:.2f}s {r}')

    # car accepts but never answers (powered off mid-air / blackhole): connect again must not hang
    fake = start_fake('--blackhole', log='fake-bh.log')
    r, dt = post('/connect')
    check('blackhole car: first connect returns', dt < 5, f'{dt:.2f}s robot={r.get("robot")}')
    time.sleep(3)
    check('blackhole car: never alive', not status()['is_alive'])
    r, dt = post('/connect')
    check('blackhole car: reconnect does not hang', dt < 5, f'{dt:.2f}s')
    r, dt = post('/disconnect')
    check('blackhole car: disconnect does not hang', dt < 3, f'{dt:.2f}s')
finally:
    server.terminate()
    fake.kill()
    server.wait()

print('\nFAILED: ' + ', '.join(failures) if failures else '\nALL PASSED')
sys.exit(1 if failures else 0)
