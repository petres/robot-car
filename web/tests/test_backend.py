"""End-to-end test of the backend against fakecar.py.

usage (from web/): pixi run test-backend   (needs ports 8899, 18100, 18180, 18181)
"""
import json
import os
import subprocess
import sys
import time

import requests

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
           'servo': True, 'deadman_ms': 1000, 'log_dir': HERE, 'log_level': 'INFO',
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
    check('frames intact (real + tricky sizes, jpeg markers)',
          sizes == {(real, True, True), (5000 + 2 + 4 + 2 + 30 + 2 + 28 + 2, True, True)}, sizes)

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
