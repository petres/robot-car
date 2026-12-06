#!/usr/bin/env python3
"""Depth server for the explorer: a photo in, a metric depth map out (Depth Anything V2, indoor, on the GPU).

Runs in base.gx10 (pixi project /workspace/peterre/robot-depth with pytorch-gpu, transformers, pillow):
    pixi run python depth_server.py [--port 8790] [--model small|base|large]
The laptop reaches it through an ssh tunnel (ssh -N -L 8790:127.0.0.1:8790 base.gx10).

POST /depth?size=small (body: JPEG) -> float16 .npy, depth in m along the optical axis, half the photo's size;
header X-Seconds: inference time.  GET / -> "ok <model>".
"""
import argparse
import io
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from urllib.parse import parse_qs, urlparse

import numpy as np
import torch
from PIL import Image
from transformers import AutoImageProcessor, AutoModelForDepthEstimation

NAMES = {s: f'depth-anything/Depth-Anything-V2-Metric-Indoor-{s.title()}-hf' for s in ('small', 'base', 'large')}
models = {}
lock = Lock()


def model(size):
    if size not in models:
        proc = AutoImageProcessor.from_pretrained(NAMES[size])
        net = AutoModelForDepthEstimation.from_pretrained(NAMES[size], torch_dtype=torch.float16).to('cuda').eval()
        models[size] = (proc, net)
    return models[size]


def depth(jpeg, size):
    im = Image.open(io.BytesIO(jpeg)).convert('RGB')
    with lock:
        proc, net = model(size)
        t = time.time()
        inputs = {k: v.to('cuda', torch.float16) for k, v in proc(images=im, return_tensors='pt').items()}
        with torch.no_grad():
            pred = net(**inputs).predicted_depth  # (1, h, w)
        out = torch.nn.functional.interpolate(pred[:, None].float(), size=(im.height // 2, im.width // 2),
                                              mode='bilinear', align_corners=False)[0, 0]
        d = out.cpu().numpy().astype(np.float16)
        torch.cuda.synchronize()
        return d, time.time() - t


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(f'ok {sorted(models)}'.encode())

    def do_POST(self):
        url = urlparse(self.path)
        size = parse_qs(url.query).get('size', [DEFAULT])[0]
        if url.path != '/depth' or size not in NAMES:
            self.send_response(404)
            self.end_headers()
            return
        body = self.rfile.read(int(self.headers['Content-Length']))
        d, secs = depth(body, size)
        buf = io.BytesIO()
        np.save(buf, d)
        self.send_response(200)
        self.send_header('Content-Type', 'application/octet-stream')
        self.send_header('X-Seconds', f'{secs:.3f}')
        self.end_headers()
        self.wfile.write(buf.getvalue())


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--port', type=int, default=8790)
    p.add_argument('--model', default='small', choices=sorted(NAMES))
    a = p.parse_args()
    DEFAULT = a.model
    model(a.model)
    print(f'depth server on 127.0.0.1:{a.port}, model {NAMES[a.model]}', flush=True)
    ThreadingHTTPServer(('127.0.0.1', a.port), Handler).serve_forever()
