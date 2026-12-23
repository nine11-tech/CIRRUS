"""S03-18 sample backend: a tiny HTTP server that says which instance answered.

    CIRRUS_INSTANCE=a python3 sample_backend.py --port 8080

GET /healthz answers {"status": "ok"}; it is the health check the gateway polls, standing in
for a Kubernetes readiness probe. Every other path answers 200 with the instance, the method,
the path as received, the route header the gateway set and the number of body bytes read, so
the probe can see where a request went and what arrived. It also echoes the Keystone headers
X-Auth-Token and X-Subject-Token it received, and a POST to the Keystone token path answers
with an X-Subject-Token header, as Keystone does, so the probe can see that the gateway passes
them both ways. `?sleep=S` (at most 15 s) delays the answer, to test the gateway's response
timeout. Standard library only.
"""
import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import signal
import sys
import time
from urllib.parse import parse_qs, urlsplit

MAX_SLEEP = 15.0
CHUNK = 64 * 1024
KEYSTONE_HEADERS = ('X-Auth-Token', 'X-Subject-Token')
IDENTITY_PATH = '/identity/v3/auth/tokens'


class Handler(BaseHTTPRequestHandler):
    instance = 'unset'
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):  # Quiet: the probe reports, the backend only answers.
        pass

    def reply(self, status, body, extra=()):
        data = json.dumps(body, sort_keys=True).encode()
        self.send_response(status)
        for name, value in extra:
            self.send_header(name, value)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def read_body(self):
        left, total = int(self.headers.get('Content-Length') or 0), 0
        while left > 0:
            chunk = self.rfile.read(min(CHUNK, left))
            if not chunk:
                break
            left, total = left - len(chunk), total + len(chunk)
        return total

    def handle_any(self):
        url = urlsplit(self.path)
        received = self.read_body()
        if url.path == '/healthz':
            return self.reply(200, {'status': 'ok', 'instance': self.instance})
        sleep = parse_qs(url.query).get('sleep', ['0'])[0]
        try:
            time.sleep(min(max(float(sleep), 0.0), MAX_SLEEP))
        except ValueError:
            return self.reply(400, {'error': 'sleep must be a number', 'instance': self.instance})
        issued = [(KEYSTONE_HEADERS[1], f'issued-by-{self.instance}')] \
            if self.command == 'POST' and url.path == IDENTITY_PATH else []
        self.reply(200, {'instance': self.instance, 'method': self.command, 'path': url.path,
                         'route': self.headers.get('X-Cirrus-Route'), 'body_bytes': received,
                         'keystone_headers': {name: self.headers.get(name) for name in KEYSTONE_HEADERS}},
                   issued)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any


def make_server(instance, host='0.0.0.0', port=8080):
    handler = type('InstanceHandler', (Handler,), {'instance': instance})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--port', type=int, default=8080)
    args = parser.parse_args(argv)
    instance = os.environ.get('CIRRUS_INSTANCE', '').strip()
    if not instance:
        sys.exit('CIRRUS_INSTANCE is required')
    server = make_server(instance, port=args.port)
    # PID 1 in a container ignores SIGTERM unless it handles it; `docker stop` must stop us.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    print(f'sample backend {instance} on :{args.port}', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
