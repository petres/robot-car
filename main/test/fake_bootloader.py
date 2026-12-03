"""Fake ESP32 flash session + UNO bootloader, for testing main/bin/flash-wifi.sh without a car.

HTTP (/uno-flash, as camera/uno_flash.cpp): POST -> "waiting", "ready" a second later (reset pressed).
TCP: STK500 v1 like Optiboot, 32 KB flash. At the end the flash is written to OUT (raw binary).
usage: fake_bootloader.py HTTP_PORT TCP_PORT INITIAL.hex OUT.bin
"""
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

HTTP_PORT, TCP_PORT, INITIAL, OUT = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4]
flash = bytearray(b'\xff' * 32768)
state = {'name': 'idle'}


def load_hex(path):
    base = 0
    for line in open(path):
        line = line.strip()
        if not line.startswith(':'):
            continue
        b = bytes.fromhex(line[1:])
        n, addr, kind = b[0], (b[1] << 8) | b[2], b[3]
        if kind == 0:
            flash[base + addr:base + addr + n] = b[4:4 + n]
        elif kind == 2:
            base = ((b[4] << 8) | b[5]) << 4


load_hex(INITIAL)


class Http(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def answer(self):
        body = ('{"state":"%s"}\n' % state['name']).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.answer()

    def do_POST(self):
        if not self.headers.get('X-OTA-Token'):
            self.send_response(403)
            self.end_headers()
            return
        state['name'] = 'waiting'
        threading.Timer(1.0, lambda: state.update(name='ready')).start()
        self.answer()


def serve_stk(conn):
    buf = bytearray()

    def get(n):
        while len(buf) < n:
            d = conn.recv(4096)
            if not d:
                raise EOFError
            buf.extend(d)
        out = bytes(buf[:n])
        del buf[:n]
        return out

    def eop():
        if get(1) != b' ':
            raise ValueError('no CRC_EOP')

    address = 0
    while True:
        cmd = get(1)[0]
        if cmd in (0x30, 0x50, 0x52):          # sync, enter progmode, chip erase
            eop(); conn.sendall(b'\x14\x10')
        elif cmd == 0x51:                      # leave progmode: the UNO restarts
            eop(); conn.sendall(b'\x14\x10')
        elif cmd == 0x41:                      # get parameter
            p = get(1)[0]; eop()
            conn.sendall(bytes([0x14, {0x81: 4, 0x82: 4}.get(p, 3), 0x10]))
        elif cmd == 0x42:                      # set device
            get(20); eop(); conn.sendall(b'\x14\x10')
        elif cmd == 0x45:                      # set device ext
            get(5); eop(); conn.sendall(b'\x14\x10')
        elif cmd == 0x75:                      # signature: ATmega328P
            eop(); conn.sendall(b'\x14\x1e\x95\x0f\x10')
        elif cmd == 0x56:                      # universal
            get(4); eop(); conn.sendall(b'\x14\x00\x10')
        elif cmd == 0x55:                      # load address (words)
            lo, hi = get(2); eop()
            address = ((hi << 8) | lo) * 2
            conn.sendall(b'\x14\x10')
        elif cmd == 0x64:                      # program page
            hi, lo, mem = get(3); n = (hi << 8) | lo
            data = get(n); eop()
            if mem == ord('F'):
                flash[address:address + n] = data
            conn.sendall(b'\x14\x10')
        elif cmd == 0x74:                      # read page
            hi, lo, mem = get(3); n = (hi << 8) | lo; eop()
            data = flash[address:address + n] if mem == ord('F') else b'\xff' * n
            conn.sendall(b'\x14' + bytes(data) + b'\x10')
        else:
            raise ValueError('unknown command 0x%02x' % cmd)


def tcp():
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(('127.0.0.1', TCP_PORT))
    s.listen(1)
    conn, _ = s.accept()
    state['name'] = 'flashing'
    try:
        serve_stk(conn)
    except EOFError:
        pass
    conn.close()
    state['name'] = 'done'
    open(OUT, 'wb').write(flash)


threading.Thread(target=tcp, daemon=True).start()
server = HTTPServer(('127.0.0.1', HTTP_PORT), Http)
threading.Thread(target=server.serve_forever, daemon=True).start()
deadline = time.time() + 60
while state['name'] != 'done' and time.time() < deadline:
    time.sleep(0.2)
time.sleep(2)
