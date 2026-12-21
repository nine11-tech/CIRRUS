"""R1 REST walkthrough processes: `python -m r1_services KIND --port N`.

Real services (code from the checked-out tree, normally PR #147):
  auth        services.auth.http.auth_server (dev Auth v1 /me and /access-checks)
  students    services.students.http.students_server on the run's PostgreSQL
Attendance runs separately through PR #147's own CLI (`python -m services.attendance --factory`).

LOCAL STAND-INS (not CIRRUS services, never deployable):
  keystone     answers Keystone v3 POST/DELETE /identity/v3/auth/tokens for one synthetic
               teacher password; issues the run's pre-generated token. No Keystone exists here.
  recognition  serves Recognition v1 GET /jobs, /jobs/{id}, /results/{id} from the contract's
               own example detections, bound to photos Attendance reports as stored. No
               Recognition HTTP API exists on dev or in #147, and the worker's models are absent.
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
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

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
                password = auth['identity']['password']['user']
                ok = (auth['identity']['methods'] == ['password']
                      and password['name'] == teacher['username']
                      and password['domain'] == {'name': 'Default'}
                      and auth['scope'] == {'project': {'id': config['project_id']}}
                      and hmac.compare_digest(password['password'].encode(), teacher['password'].encode()))
            except (ValueError, KeyError, TypeError):
                return self.reply(400, {'error': {'code': 400}})
            if not ok:
                return self.reply(401, {'error': {'code': 401}})
            token = {'token': {'methods': ['password'], 'user': {'id': 'synthetic-teacher'},
                               'project': {'id': config['project_id']}, 'roles': [{'name': 'teacher'}]}}
            self.reply(201, token, [('X-Subject-Token', config['tokens']['teacher'])])

        def do_DELETE(self):
            # A real Keystone revokes the token; this stand-in cannot reach the other processes.
            self.reply(204 if self.path == '/identity/v3/auth/tokens' else 404)

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def serve_recognition(port, config):
    """STAND-IN Recognition v1 read API built from the contract's documented examples."""
    from scripts.checks import contracts
    from services.auth.http import verified_identity
    from services.auth.policy import Scope, allows, authenticate

    spec = contracts.http_spec('recognition')
    example = spec['paths']['/results/{result_id}']['get']['responses']['200']['content']['application/json']
    # The contract's documented completed result (four detections over the synthetic roster).
    detections = next(e['value']['detections'] for e in example['examples'].values()
                      if e['value']['outcome'] == 'completed')
    validator = RunValidator(config)
    service_token = config['tokens']['recognition-service']
    attendance = urlsplit(config['origins']['attendance'])
    jobs, lock = {}, threading.Lock()

    def attendance_get(path, correlation):
        connection = http.client.HTTPConnection(attendance.hostname, attendance.port, timeout=5)
        try:
            connection.request('GET', attendance.path + path, headers={
                'Authorization': f'Bearer {service_token}', 'X-Correlation-ID': correlation})
            response = connection.getresponse()
            return response.status, json.loads(response.read() or b'null')
        finally:
            connection.close()

    def job_view(job):
        elapsed = time.monotonic() - job['created']
        status = 'queued' if elapsed < 0.5 else 'running' if elapsed < 1.5 else 'completed'
        return {key: job[key] for key in ('job_id', 'session_id', 'photo_id', 'snapshot_id', 'roster_version',
                                          'correlation_id')} | {
            'status': status, 'result_id': job['result_id'] if status == 'completed' else None}

    def result_view(job):
        return {'result_id': job['result_id'], 'job_id': job['job_id'], 'session_id': job['session_id'],
                'snapshot_id': job['snapshot_id'], 'roster_version': job['roster_version'],
                'outcome': 'completed', 'detections': detections, 'photo_id': job['photo_id'],
                'correlation_id': job['correlation_id']}

    def schema(path, status=200):
        content = spec['paths'][path]['get']['responses'][str(status)]
        return contracts.response_definition(spec, content)['content']['application/json']['schema']

    class Handler(_Quiet):
        def do_GET(self):
            correlation = self.headers.get('X-Correlation-ID', '')
            if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', correlation):
                correlation = uuid4().hex
                return self.reply(400, {'code': 'validation_error', 'correlation_id': correlation},
                                  [('X-Correlation-ID', correlation)])
            headers = [('X-Correlation-ID', correlation)]
            try:
                identity = authenticate(self.headers.get_all('Authorization', ()), validator)
                if identity is None:
                    return self.reply(401, {'code': 'unauthenticated', 'correlation_id': correlation}, headers)
                identity = verified_identity(identity)
                url = urlsplit(self.path)
                prefix = '/api/v1/recognition'
                if url.path == f'{prefix}/jobs':
                    query = parse_qs(url.query, strict_parsing=True)
                    if sorted(query) != ['photo_id', 'session_id'] or any(len(v) != 1 for v in query.values()):
                        raise ValueError
                    session_id, photo_id = query['session_id'][0], query['photo_id'][0]
                    status, photos = attendance_get(f'/sessions/{session_id}/photos', correlation)
                    if status != 200:
                        return self.reply(404, {'code': 'not_found', 'correlation_id': correlation}, headers)
                    _, session = attendance_get(f'/sessions/{session_id}', correlation)
                    stored = next((p for p in photos['items'] if p['photo_id'] == photo_id), None)
                    operation, path, found = 'discoverPhotoRecognitionJob', '/jobs', None
                    if stored:
                        with lock:
                            found = next((j for j in jobs.values() if j['photo_id'] == photo_id), None)
                            if found is None:
                                found = {'job_id': uuid4().hex, 'result_id': uuid4().hex,
                                         'module_id': session['module_id'], 'created': time.monotonic(),
                                         **{k: stored[k] for k in ('session_id', 'photo_id', 'snapshot_id',
                                                                   'roster_version', 'correlation_id')}}
                                jobs[found['job_id']] = found
                    module = session['module_id']
                    payload = {'items': [job_view(found)] if found else []}
                else:
                    match = re.fullmatch(rf'{prefix}/(jobs|results)/([A-Za-z0-9][A-Za-z0-9_-]{{0,63}})', url.path)
                    if not match:
                        return self.reply(404, {'code': 'not_found', 'correlation_id': correlation}, headers)
                    kind, key = match.groups()
                    with lock:
                        job = jobs.get(key) if kind == 'jobs' else next(
                            (j for j in jobs.values() if j['result_id'] == key), None)
                    if job is None or (kind == 'results' and job_view(job)['status'] != 'completed'):
                        return self.reply(404, {'code': 'not_found', 'correlation_id': correlation}, headers)
                    module = job['module_id']
                    operation = 'getRecognitionJob' if kind == 'jobs' else 'getRecognitionResult'
                    path = '/jobs/{job_id}' if kind == 'jobs' else '/results/{result_id}'
                    payload = job_view(job) if kind == 'jobs' else result_view(job)
                rule = spec['paths'][path]['get']['x-authorization']
                if not allows(identity, rule, Scope(config['project_id'], module)):
                    return self.reply(403, {'code': 'forbidden', 'correlation_id': correlation}, headers)
                contracts.validator(schema(path)).validate(payload)
                self.reply(200, payload, headers)
            except ValueError:
                self.reply(400, {'code': 'validation_error', 'correlation_id': correlation}, headers)
            except Exception:
                self.reply(503, {'code': 'dependency_unavailable', 'correlation_id': correlation}, headers)

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def serve_gateway(port, config):
    """Same-origin front for the REST UI build: static files plus reverse proxies."""
    root = Path(config['ui_dist']).resolve()
    upstreams = {f'/api/v1/{name}/': urlsplit(origin) for name, origin in config['origins'].items()}
    upstreams['/identity/v3/'] = urlsplit(config['keystone']['origin'])
    passed = ('Authorization', 'Content-Type', 'Content-Length', 'X-Correlation-ID', 'Idempotency-Key',
              'X-Auth-Token', 'X-Subject-Token')

    class Handler(_Quiet):
        def proxy(self):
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


SERVERS = {'auth': serve_auth, 'students': serve_students, 'keystone': serve_keystone,
           'recognition': serve_recognition, 'gateway': serve_gateway}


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
