"""Production entry point: the built page (client/dist) at /, the backend under /api.

Same layout as the dev setup, where webpack serves the page and proxies /api to the backend,
so one process serves everything and a reverse proxy only needs to forward.
Run with one worker: `gunicorn --workers 1 --threads 16 wsgi:app` (the car connection and the
dead-man state live in that process).
"""
import os

from werkzeug.middleware.dispatcher import DispatcherMiddleware
from werkzeug.middleware.shared_data import SharedDataMiddleware

import api

DIST = os.environ.get('ROBOT_CAR_DIST', os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                                    'client', 'dist'))


def index(environ, start_response):
    """Any path that is not a file gets the page itself (client-side routes like /detail)."""
    with open(os.path.join(DIST, 'index.html'), 'rb') as f:
        body = f.read()
    start_response('200 OK', [('Content-Type', 'text/html; charset=utf-8'), ('Content-Length', str(len(body))),
                              ('Cache-Control', 'no-cache')])
    return [body]


app = DispatcherMiddleware(SharedDataMiddleware(index, {'/': DIST}), {'/api': api.app})
