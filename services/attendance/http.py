"""Bounded HTTP adapter using canonical contracts and shared Auth validation."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
from uuid import uuid4

from scripts.checks import contracts
from services.auth.http import RequestError, verified_identity, unique_object, reject_constant
from services.auth.policy import authenticate
from .domain import ServiceError, validate
from . import store

SPEC = contracts.http_spec('attendance')
ID = contracts.validator({'$ref': 'https://cirrus.invalid/contracts/common/v1.json#/$defs/Id'})
ERRORS = {400: 'validation_error', 401: 'unauthenticated', 403: 'forbidden', 404: 'not_found',
          409: 'conflict', 412: 'precondition_failed', 422: 'validation_error', 503: 'dependency_unavailable'}
ROUTES = tuple((method.upper(), re.compile('/'.join(
    f'(?P<{part[1:-1]}>[^/]+)' if part.startswith('{') else re.escape(part)
    for part in (SPEC['servers'][0]['url'] + path).split('/'))), operation)
    for path, methods in SPEC['paths'].items() for method, operation in methods.items())
MAX_BODY = 2 * 1024 * 1024


def attendance_server(address, connect, validator, dependencies, *, project_id):
    if not ID.is_valid(project_id):
        raise ValueError('A configured Keystone project is required')

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(10)
            super().setup()

        def log_message(self, _format, *_args):
            return  # Raw paths, credentials and request bodies never enter logs.

        def send_error(self, code, message=None, explain=None):
            self.trace = uuid4().hex
            self.respond(400, {'code': 'validation_error', 'correlation_id': self.trace})

        def respond(self, status, payload):
            self.close_connection = True
            csv = isinstance(payload, str)
            data = payload.encode('utf-8') if csv else json.dumps(payload, separators=(',', ':')).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'text/csv; charset=utf-8' if csv else 'application/json')
            if csv:
                self.send_header('Content-Disposition', 'attachment; filename="attendance.csv"')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Correlation-ID', self.trace)
            if status == 401:
                self.send_header('WWW-Authenticate', 'Bearer')
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)

        def read_body(self, operation):
            lengths, types = self.headers.get_all('Content-Length', ()), self.headers.get_all('Content-Type', ())
            if (self.headers.get_all('Transfer-Encoding') or len(lengths) != 1
                    or not re.fullmatch(r'[0-9]{1,7}', lengths[0]) or len(types) != 1
                    or types[0].split(';', 1)[0].strip().lower() != 'application/json'):
                raise ServiceError(400)
            size = int(lengths[0])
            if not 0 < size <= MAX_BODY:
                raise ServiceError(400)
            try:
                data = self.rfile.read(size)
                if len(data) != size:
                    raise ValueError('Truncated body')
                body = json.loads(data.decode('utf-8'), object_pairs_hook=unique_object, parse_constant=reject_constant)
            except (ValueError, RecursionError, TimeoutError):
                raise ServiceError(400) from None
            validate(operation['requestBody']['content']['application/json']['schema'], body, 400)
            if body.pop('correlation_id', self.trace) != self.trace:
                raise ServiceError(400)
            for name in ('expected_revision', 'roster_version'):
                if name in body and type(body[name]) is not int:
                    raise ServiceError(400)
            return body

        def execute(self):
            for method, pattern, operation in ROUTES:
                match = pattern.fullmatch(self.path)
                if self.command == method and match:
                    break
            else:
                raise ServiceError(404)
            identity = authenticate(self.headers.get_all('Authorization', ()), validator)
            if identity is None:
                raise ServiceError(401)
            identity = verified_identity(identity)
            if identity.project_id != project_id:
                raise ServiceError(403)
            params, key = match.groupdict(), None
            for parameter in operation['parameters']:
                name = parameter['name']
                values = self.headers.get_all(name, ()) if parameter['in'] == 'header' else [params[name]]
                if len(values) != 1 or not contracts.validator(parameter['schema']).is_valid(values[0]):
                    raise ServiceError(400)
                if name == 'Idempotency-Key':
                    key = values[0]
            body = self.read_body(operation) if 'application/json' in operation.get('requestBody', {}).get('content', {}) else None
            with connect() as db:
                status, payload = store.execute(db, operation, params, body, identity, project_id, key, self.trace, dependencies)
                response = operation['responses'][str(status)]['content']
                media = 'text/csv' if isinstance(payload, str) else 'application/json'
                validate(response[media]['schema'], payload)
            # No bytes sent until commit and deferred constraints have succeeded.
            return status, payload

        def dispatch(self):
            self.trace = uuid4().hex
            try:
                values = self.headers.get_all('X-Correlation-ID', ())
                if len(values) != 1 or not ID.is_valid(values[0]):
                    raise ServiceError(400)
                self.trace = values[0]
                status, payload = self.execute()
            except (ServiceError, RequestError) as exc:
                status, payload = exc.status, {'code': ERRORS[exc.status], 'correlation_id': self.trace}
            except Exception:
                status, payload = 503, {'code': ERRORS[503], 'correlation_id': self.trace}
            self.respond(status, payload)

        do_GET = dispatch
        do_POST = dispatch
        do_PUT = dispatch

    return ThreadingHTTPServer(address, Handler)
