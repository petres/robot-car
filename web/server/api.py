import io
import json
import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from flask import Flask, Response, jsonify, request, send_file

from camera import Camera
import mcp_server
from robot import Robot
import simple

app = Flask(__name__)

config_path = os.environ.get('ROBOT_CAR_CONFIG', os.path.join(app.instance_path, 'config.json'))
with open(config_path) as f:
    config = json.load(f)

log_path = os.path.join(config.get('log_dir', app.instance_path), 'robot-car.log')


def setup_logging():
    formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
    handlers = [RotatingFileHandler(log_path, maxBytes=1_000_000, backupCount=3), logging.StreamHandler(sys.stderr)]
    for h in handlers:
        h.setFormatter(formatter)
    level = getattr(logging, str(config.get('log_level', 'INFO')).upper(), logging.INFO)
    for name in ('robot', 'camera', 'api'):
        logger = logging.getLogger(name)
        logger.setLevel(level)
        logger.handlers = handlers
        logger.propagate = False


setup_logging()
logger = logging.getLogger('api')

stream_config = config.get('stream', {})
robot = Robot(
    config['host'], config['api']['port'],
    deadman_timeout=config.get('deadman_ms', 1000) / 1000,
    uno=config.get('uno'),
)
camera = Camera(
    f"http://{config['host']}:{stream_config.get('port', 81)}/{stream_config.get('path', 'stream')}",
    control_url=f"http://{config['host']}:{stream_config.get('control_port', 80)}/control",
    rotate180=stream_config.get('rotate180', False),
    controls=stream_config.get('controls'),
)


def ok(**data):
    return jsonify({'valid': True, **data})


def failed(error, status=200, **data):
    return jsonify({'valid': False, 'error': str(error), **data}), status


def body():
    return request.get_json(silent=True) or {}


@app.route("/status")
def get_status():
    return jsonify({
        **robot.status(),
        'is_streaming': camera.is_streaming(),
        'received': list(robot.received)[-20:],
    })


@app.route("/config")
def get_config():
    return jsonify(config)


@app.route("/connect", methods=['POST'])
def connect():
    """Connect the car, then the camera; a missing camera does not keep the car from driving."""
    result = {}
    try:
        robot.connect()
        result['robot'] = {'valid': True}
    except Exception as e:
        result['robot'] = {'valid': False, 'error': str(e)}
    try:
        camera.connect()
        result['camera'] = {'valid': True}
    except Exception as e:
        result['camera'] = {'valid': False, 'error': str(e)}
    try:
        # a board that restarted while driving shows up here as "brownout"
        logger.info('camera board: %s', camera.board_status())
    except ConnectionError as e:
        logger.info('camera board status unavailable: %s', e)
    if not result['robot']['valid']:
        return failed(result['robot']['error'], **result)
    return ok(**result)


@app.route("/disconnect", methods=['POST'])
def disconnect():
    try:
        robot.disconnect()
        camera.disconnect()
        return ok()
    except Exception as e:
        logger.exception('disconnect failed')
        return failed(e)


@app.route("/send", methods=['POST'])
def send():
    data = body()
    try:
        accepted = robot.send(data.get('message'), client=data.get('client'), seq=data.get('seq'))
        return ok(dropped=not accepted)
    except (ConnectionError, ValueError) as e:
        return failed(e)


@app.route("/ping", methods=['POST'])
def ping():
    robot.ping(body().get('client'))
    return ok()


@app.route("/board")
def board():
    try:
        return ok(**camera.board_status())
    except ConnectionError as e:
        return failed(e)


@app.route("/log")
def log():
    return send_file(log_path, mimetype='text/plain')


@app.route('/stream')
def stream():
    def gen():
        frame_id = None
        while True:
            # a new frame as soon as there is one, otherwise the current one again once a
            # second, so the browser keeps a picture and a closed tab is noticed
            frame, frame_id = camera.wait_frame(frame_id, timeout=1.0)
            yield (b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ' + str(len(frame)).encode()
                   + b'\r\n\r\n' + frame + b'\r\n')

    return Response(gen(), mimetype='multipart/x-mixed-replace; boundary=frame',
                    headers={'Cache-Control': 'no-store'})


@app.route('/img')
def img():
    return send_file(io.BytesIO(camera.get_frame()), mimetype='image/jpeg', download_name='img.jpg')


# simple API for scripts and LLM agents (/photo, /move, /turn, /scan, /drive, /stop, ...), documentation at /
simple.register(app, robot, camera, servo=bool(config.get('servo', False)), car=config.get('car'),
                stuck_change=float(config.get('stuck_change', simple.STUCK_CHANGE)), distance=config.get('distance'))
# the same as MCP tools (photos inline) at /mcp
mcp_server.register(app, servo=bool(config.get('servo', False)))
