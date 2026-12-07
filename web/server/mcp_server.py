"""MCP (Model Context Protocol) endpoint for agents: the simple API's calls as tools, photos inline.

Streamable HTTP transport in its plain JSON form: each POST to /mcp carries one JSON-RPC message and gets
its answer as JSON (no server-sent events, no sessions). Add it to Claude Code with e.g.
    claude mcp add --transport http rc1 https://rc1.dach.abteil.org/api/mcp
The tools call the simple API's routes in-process (documented in ../API.md); photos referenced in an
answer come along as images, drawn with scales (grid) unless grid is false.
"""
import base64
import json
import logging
import re

from flask import Response, jsonify, request

logger = logging.getLogger('api')

PROTOCOL_VERSIONS = ('2025-06-18', '2025-03-26', '2024-11-05')
SERVER_INFO = {'name': 'robot-car', 'version': '1.0'}

RES = {'type': 'string', 'enum': ['low', 'medium', 'high'],
       'description': 'photo resolution: medium 800x600 (default, the brightest), low 640x480 (much darker in dim light), '
                      'high 1600x1200 (slower, darker in dim light)'}
GRID = {'type': 'boolean', 'default': True,
        'description': 'draw scales on the photos: degrees from straight ahead along the top, pixels along the edges'}
PHOTO = {'type': 'boolean', 'default': True, 'description': 'take a sharp photo when the car has stopped'}
DRIVE_DIRS = ['forward', 'backward', 'forward-left', 'forward-right', 'backward-left', 'backward-right']


def _tool(name, description, properties, path, required=(), defaults=None):
    return {'name': name, 'description': description, 'path': path, 'defaults': defaults or {},
            'inputSchema': {'type': 'object', 'properties': properties, 'required': list(required)}}


def tools(servo):
    found = [
        _tool('look', 'Take a photo with the car\'s camera (at the front, looking straight ahead). The answer names '
              'the photo (shots URL) for approach.', {'res': RES, 'grid': GRID}, '/photo'),
        _tool('drive', 'Drive slowly for some seconds, holding the heading, with a photo every `every` seconds on the '
              'way and a sharp one after stopping. The way to explore. Stops early when blocked or stuck.',
              {'dir': {'type': 'string', 'enum': DRIVE_DIRS, 'default': 'forward'},
               's': {'type': 'number', 'minimum': 0.5, 'maximum': 10, 'default': 4, 'description': 'seconds'},
               'cm': {'type': 'number', 'minimum': 1, 'description': 'distance instead of seconds: at most as far as '
                      'the floor is free in the track (cm scale on the right edge of the photo)'},
               'every': {'type': 'number', 'minimum': 0.5, 'maximum': 5, 'default': 1},
               'speed': {'type': 'integer', 'minimum': 0, 'maximum': 250, 'default': 80},
               'on_hit': {'type': 'string', 'enum': ['stop', 'deflect'], 'default': 'stop',
                          'description': 'deflect: after a hit back off, sidestep away from it and drive on'},
               'res': RES, 'grid': GRID},
              '/drive'),
        _tool('move', 'Drive one move: a distance in cm (needs the distance calibration) or a time in ms, at most 3 s. '
              'left/right turn on the spot by time; for angles use turn.',
              {'dir': {'type': 'string', 'enum': DRIVE_DIRS + ['left', 'right']},
               'cm': {'type': 'number', 'minimum': 0.5, 'description': 'distance (instead of ms)'},
               'ms': {'type': 'integer', 'minimum': 50, 'maximum': 3000},
               'speed': {'type': 'integer', 'minimum': 0, 'maximum': 250},
               'photo': PHOTO, 'res': RES, 'grid': GRID}, '/move', required=['dir']),
        _tool('turn', 'Turn on the spot by an angle measured by the gyro. To face something in a photo with the '
              'scale, turn by the degrees read off the top edge (+: right, -: left).',
              {'dir': {'type': 'string', 'enum': ['left', 'right']},
               'deg': {'type': 'integer', 'minimum': 1, 'maximum': 360},
               'photo': PHOTO, 'res': RES, 'grid': GRID}, '/turn', required=['dir', 'deg']),
        _tool('scan', 'Look around: n photos, turning right by 360/n degrees between them and back to the start '
              'direction at the end (slow: ~20 s for 8). For when you are lost.', {'n': {'type': 'integer', 'minimum': 2, 'maximum': 12, 'default': 8},
                                     'res': RES, 'grid': GRID}, '/scan'),
        _tool('approach', 'Drive up to a thing you marked in a photo taken at rest (look, or a move/turn photo, the '
              'last photo of drive), following it from photo to photo: turns towards it and steps closer until it '
              'fills `width` of the picture, or until it is `cm` away (with its real width `size_cm`).',
              {'shot': {'type': 'string', 'description': 'the photo the box is in, e.g. /shots/12.jpg'},
               'box': {'type': 'string', 'description': 'x1,y1,x2,y2 in pixels of that photo (pixel scales on its '
                                                        'edges)'},
               'width': {'type': 'number', 'minimum': 0.05, 'maximum': 0.95, 'default': 0.35},
               'size_cm': {'type': 'number', 'description': 'how wide the thing really is (for cm)'},
               'cm': {'type': 'number', 'description': 'stop this far before it (needs size_cm)'},
               'speed': {'type': 'integer', 'minimum': 0, 'maximum': 250, 'default': 80}, 'grid': GRID},
              '/approach', required=['shot', 'box']),
        _tool('goto', 'Drive to a position in cm from the start (y along heading 0, x to its right), by dead '
              'reckoning: needs the distance calibration; the error grows with the distance driven (pose.error_cm).',
              {'x_cm': {'type': 'number'}, 'y_cm': {'type': 'number'},
               'heading_deg': {'type': 'number', 'description': 'face this heading at the end'},
               'speed': {'type': 'integer', 'minimum': 0, 'maximum': 250, 'default': 100},
               'photo': PHOTO, 'grid': GRID}, '/goto', required=['x_cm', 'y_cm']),
        _tool('home', 'Drive back to the start (dead reckoning, like goto); face: then also turn the way it faced '
              'there.', {'face': {'type': 'boolean', 'default': False}, 'photo': PHOTO, 'grid': GRID}, '/home'),
        _tool('measure', 'Where a point of a photo is, worked out from the camera geometry: direction, distance, '
              'sideways from the car\'s middle, height above the floor, and whether it is in the car\'s way. '
              'Mark where a thing stands on the floor (foot_y), or its width (x..x2) with its real width_cm.',
              {'shot': {'type': 'string', 'description': 'the photo, e.g. /shots/12.jpg'},
               'x': {'type': 'number', 'description': 'pixel column of the point'},
               'y': {'type': 'number', 'description': 'pixel row of the point (e.g. the underside of a rail)'},
               'foot_y': {'type': 'number', 'description': 'row where the thing touches the floor (default y)'},
               'x2': {'type': 'number', 'description': 'other edge of the thing (for its width)'},
               'width_cm': {'type': 'number', 'description': 'real width between x and x2: distance from size'}},
              '/measure', required=['shot', 'x', 'y']),
        _tool('pose', 'Estimated position (x_cm, y_cm, error_cm) and heading; reset makes here the new start.',
              {'reset': {'type': 'boolean', 'default': False}}, '/pose'),
        _tool('camera', 'The camera\'s picture settings; give values to change them (until the server restarts). '
              'quality: JPEG quality 4..63, lower = better and bigger (10 by default); brightness, contrast, '
              'saturation, sharpness, ae_level (exposure) -2..2; gainceiling 0..6 and aec2 0/1 for dark rooms.',
              {k: {'type': 'integer'} for k in ('quality', 'brightness', 'contrast', 'saturation', 'sharpness',
                                                 'ae_level', 'gainceiling', 'aec2')}, '/camera'),
        _tool('range', 'Distance straight ahead from the ultrasonic sensor at the front (cm; 0: nothing within '
              'about 4 m). It sees in a narrow cone from its own height: thin legs and low things may not show.',
              {}, '/range'),
        _tool('status', 'Battery voltage, gyro heading, distance ahead (range_cm), connection.', {}, '/status'),
        _tool('stop', 'Stop at once (ends a running move).', {}, '/stop'),
        _tool('led', 'The RGB LED on top of the car (off by default; it points up, no light for the camera).',
              {'mode': {'type': 'string', 'enum': ['off', 'status']},
               'color': {'type': 'string', 'description': 'rrggbb'},
               'brightness': {'type': 'integer', 'minimum': 1, 'maximum': 255}}, '/led'),
    ]
    if servo:
        found.append(_tool('pan_camera', 'Turn the camera servo: 90 straight ahead, 0 and 180 the two sides.',
                           {'angle': {'type': 'integer', 'minimum': 0, 'maximum': 180}}, '/look',
                           required=['angle']))
    return found


def _section(markdown, heading):
    match = re.search(r'^## ' + re.escape(heading) + r'\n(.*?)(?=^## |\Z)', markdown, re.S | re.M)
    return match.group(1).strip() if match else ''


def register(app, servo=False):
    available = {t['name']: t for t in tools(servo)}

    def instructions(client):
        docs = client.get('/').get_data(as_text=True)
        parts = ['A small robot car with a camera at the front, driven by these tools. Photos come with scales: '
                 'the angle from straight ahead along the top edge (turn by it to face a thing), pixel positions '
                 'along the bottom and left edges (for approach boxes).']
        for heading in ('Steering tips', 'This car', 'How far does it go?'):
            text = _section(docs, heading)
            if text:
                parts.append(f'## {heading}\n{text}')
        return '\n\n'.join(parts)

    def image(client, url, label):
        r = client.get(url)
        if r.status_code != 200 or not r.mimetype.startswith('image/'):
            return [{'type': 'text', 'text': f'{label}: not available ({r.status_code})'}]
        return [{'type': 'text', 'text': label},
                {'type': 'image', 'data': base64.b64encode(r.data).decode(), 'mimeType': r.mimetype}]

    def call(name, arguments):
        tool = available[name]
        params = {**tool['defaults']}
        for key, value in (arguments or {}).items():
            if key not in tool['inputSchema']['properties']:
                continue
            if isinstance(value, bool):
                value = int(value)
            elif isinstance(value, (list, tuple)):
                value = ','.join(str(v) for v in value)
            params[key] = value
        for key, prop in tool['inputSchema']['properties'].items():  # photos with scales unless asked otherwise
            if key in ('grid', 'photo') and key not in params and prop.get('default') is True:
                params[key] = 1
        client = app.test_client()
        r = client.get(tool['path'], query_string=params)
        if r.mimetype.startswith('image/'):  # look
            shot = r.headers.get('X-Shot', '')
            return {'content': [{'type': 'text', 'text': json.dumps({'shot': shot})},
                                {'type': 'image', 'data': base64.b64encode(r.data).decode(),
                                 'mimeType': r.mimetype}], 'isError': r.status_code >= 400}
        try:
            data = r.get_json()
        except Exception:
            data = None
        if data is None:
            return {'content': [{'type': 'text', 'text': r.get_data(as_text=True)[:2000]}], 'isError': True}
        if name == 'status':
            data = {k: data.get(k) for k in ('is_alive', 'battery_v', 'heading_deg', 'moving', 'uno_restarts')}
            data['pose'] = client.get('/pose').get_json().get('pose')
        content = [{'type': 'text', 'text': json.dumps(data)}]
        if isinstance(data.get('photo'), str):
            content += image(client, data['photo'], f'photo {data["photo"]}')
        for p in data.get('photos') or []:
            when = f't {p["t"]} s' if 't' in p else f'turned {p.get("turned_deg")}°'
            content += image(client, p['url'], f'photo {p["url"]} ({when}, heading {p.get("heading_deg")})')
        return {'content': content, 'isError': r.status_code >= 400 or data.get('valid') is False}

    def handle(message):
        """The answer to one JSON-RPC message, or None for a notification."""
        if not isinstance(message, dict) or message.get('jsonrpc') != '2.0' or 'method' not in message:
            return {'jsonrpc': '2.0', 'id': message.get('id') if isinstance(message, dict) else None,
                    'error': {'code': -32600, 'message': 'invalid request'}}
        method, params, mid = message['method'], message.get('params') or {}, message.get('id')
        if mid is None:
            return None  # notifications (initialized, cancelled): nothing to answer
        try:
            if method == 'initialize':
                asked = params.get('protocolVersion')
                result = {'protocolVersion': asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                          'capabilities': {'tools': {'listChanged': False}}, 'serverInfo': SERVER_INFO,
                          'instructions': instructions(app.test_client())}
            elif method == 'ping':
                result = {}
            elif method == 'tools/list':
                result = {'tools': [{k: t[k] for k in ('name', 'description', 'inputSchema')}
                                    for t in available.values()]}
            elif method == 'tools/call':
                name = params.get('name')
                if name not in available:
                    return {'jsonrpc': '2.0', 'id': mid, 'error': {'code': -32602, 'message': f'unknown tool {name!r}'}}
                logger.info('mcp: %s %s', name, params.get('arguments'))
                result = call(name, params.get('arguments'))
            else:
                return {'jsonrpc': '2.0', 'id': mid, 'error': {'code': -32601, 'message': f'unknown method {method}'}}
        except Exception as e:
            logger.exception('mcp: %s failed', method)
            return {'jsonrpc': '2.0', 'id': mid, 'error': {'code': -32603, 'message': str(e)}}
        return {'jsonrpc': '2.0', 'id': mid, 'result': result}

    @app.route('/mcp', methods=['GET', 'POST', 'DELETE'])
    def mcp():
        if request.method != 'POST':
            return Response('only POST (no event stream, no sessions)', status=405, headers={'Allow': 'POST'})
        try:
            message = json.loads(request.get_data(as_text=True))
        except ValueError:
            return jsonify({'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'parse error'}}), 400
        if isinstance(message, list):  # a batch (older protocol versions)
            answers = [a for a in (handle(m) for m in message) if a is not None]
            return (jsonify(answers), 200) if answers else ('', 202)
        answer = handle(message)
        return (jsonify(answer), 200) if answer is not None else ('', 202)
