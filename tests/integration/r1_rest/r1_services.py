"""R1 REST walkthrough processes: `python -m r1_services KIND --port N`.

Real services from the current checkout:
  auth        services.auth.http.auth_server (dev Auth v1 /me and /access-checks)
  students    services.students.http.students_server on the run's PostgreSQL
Attendance runs separately through PR #147's own CLI (`python -m services.attendance --factory`).

LOCAL ADAPTERS (not CIRRUS services, never deployable):
  keystone     answers Keystone v3 POST/DELETE /identity/v3/auth/tokens for one synthetic
               teacher password; issues the run's pre-generated token. No Keystone exists here.
  gateway      one same-origin HTTP front: the REST UI build plus /api/v1/<service> and
               /identity/v3 reverse proxies, as an ingress would provide.
"""
import argparse
import hmac
import http.client
import json
import mimetypes
import os
from pathlib import Path
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from r1_identity import RunValidator, run_config


def serve_auth(port, config):
    from services.auth.http import auth_server, single_module
    return auth_server(('127.0.0.1', port), RunValidator(config),
                       single_module(config['project_id'], config['module_id']))


def serve_students(port, config):
    from services.students.http import students_server
    from services.students.store import postgres_connector
    return students_server(('127.0.0.1', port), postgres_connector(config['dsn']), RunValidator(config),
                           project_id=config['project_id'])


class _Quiet(BaseHTTPRequestHandler):
    def log_message(self, _format, *_args):
        return

    def reply(self, status, payload=None, headers=()):
        body = b'' if payload is None else json.dumps(payload, separators=(',', ':')).encode()
        self.send_response(status)
        if payload is not None:
            self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


def serve_keystone(port, config):
    """STAND-IN for Keystone v3 password authentication of the one synthetic teacher."""
    teacher = config['keystone']

    class Handler(_Quiet):
        def do_POST(self):
            if self.path != '/identity/v3/auth/tokens':
                return self.reply(404, {'error': {'code': 404}})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                auth = json.loads(self.rfile.read(min(length, 16384)))['auth']
                user = auth['identity']['password']['user']
                ok = (auth['identity']['methods'] == ['password']
                      and user['name'] == teacher['username']
                      and user['domain'] == {'name': 'Default'}
                      and auth['scope'] == {'project': {'id': config['project_id']}}
                      and hmac.compare_digest(user['password'].encode(), teacher['password'].encode()))
            except (ValueError, KeyError, TypeError):
                return self.reply(400, {'error': {'code': 400}})
            if not ok:
                return self.reply(401, {'error': {'code': 401}})
            claims = {'token': {'methods': ['password'], 'user': {'id': 'synthetic-teacher'},
                               'project': {'id': config['project_id']}, 'roles': [{'name': 'teacher'}]}}
            self.reply(201, claims, [('X-Subject-Token', config['tokens']['teacher'])])

        def do_DELETE(self):
            # A real Keystone revokes the token; this stand-in cannot reach the other processes.
            self.reply(204 if self.path == '/identity/v3/auth/tokens' else 404)

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def serve_gateway(port, config, *, attendance_only=False):
    """Same-origin front for the REST UI build: static files plus reverse proxies."""
    root = Path(config['ui_dist']).resolve()
    upstreams = {f'/api/v1/{name}/': urlsplit(origin) for name, origin in config['origins'].items()}
    upstreams['/identity/v3/'] = urlsplit(config['keystone']['origin'])
    passed = ('Authorization', 'Content-Type', 'Content-Length', 'X-Correlation-ID', 'Idempotency-Key',
              'X-Auth-Token', 'X-Subject-Token')

    class Handler(_Quiet):
        def proxy(self):
            if attendance_only and (self.command != 'GET' or not self.path.startswith('/api/v1/attendance/')):
                return self.reply(404)
            target = next((u for prefix, u in upstreams.items() if self.path.startswith(prefix)), None)
            if target is None:
                return self.static() if self.command == 'GET' else self.reply(404, {'code': 'not_found'})
            length = int(self.headers.get('Content-Length') or 0)
            body = self.rfile.read(length) if length else None
            connection = http.client.HTTPConnection(target.hostname, target.port, timeout=30)
            try:
                connection.request(self.command, self.path, body=body, headers={
                    name: self.headers[name] for name in passed if self.headers.get(name) is not None})
                response = connection.getresponse()
                data = response.read()
            except OSError:
                return self.reply(502, {'code': 'dependency_unavailable'})
            finally:
                connection.close()
            self.send_response(response.status)
            for name, value in response.getheaders():
                if name.lower() not in ('connection', 'transfer-encoding', 'content-length', 'server', 'date'):
                    self.send_header(name, value)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def static(self):
            path = urlsplit(self.path).path
            candidate = (root / path.lstrip('/')).resolve()
            if path == '/' or not candidate.is_file() or root not in candidate.parents:
                candidate = root / 'index.html'
            data = candidate.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', mimetypes.guess_type(candidate.name)[0] or 'application/octet-stream')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Security-Policy', "default-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PUT = do_DELETE = proxy

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def attendance_tls(port, config):
    server = serve_gateway(port, config, attendance_only=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    folder = Path(config['tls_server'])
    context.load_cert_chain(folder / 'server.crt', folder / 'server.key')
    server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


SERVERS = {'auth': serve_auth, 'students': serve_students, 'keystone': serve_keystone,
           'attendance-tls': attendance_tls, 'gateway': serve_gateway}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('kind', choices=sorted(SERVERS))
    parser.add_argument('--port', type=int, required=True)
    args = parser.parse_args()
    if (os.environ.get('CIRRUS_ENV'), os.environ.get('CIRRUS_DATA_MODE')) != ('development', 'synthetic'):
        parser.error('Set CIRRUS_ENV=development and CIRRUS_DATA_MODE=synthetic')
    with SERVERS[args.kind](args.port, run_config()) as server:
        try:
            server.serve_forever(poll_interval=0.25)
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
