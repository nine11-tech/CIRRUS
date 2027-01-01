"""Protected read-only Recognition V1 endpoints; IDs select, never authorize."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from scripts.checks import contracts
from services.auth.http import RequestError, valid_id, verified_identity
from services.auth.keystone import log_identity_failure
from services.auth.policy import Scope, allows, authenticate

LOGGER = logging.getLogger(__name__)
SPEC = contracts.http_spec('recognition')
SCHEMAS = {path: spec['get']['responses']['200']['content']['application/json']['schema']
           for path, spec in SPEC['paths'].items()}
CODES = {400: 'validation_error', 401: 'unauthenticated', 403: 'forbidden',
         404: 'not_found', 409: 'conflict', 503: 'dependency_unavailable'}


class APIError(Exception):
    def __init__(self, status):
        self.status = status


def validate_document(kind, document):
    if not contracts.validator(SCHEMAS[kind]).is_valid(document):
        raise APIError(503)
    if kind == '/results/{result_id}':
        ids = [d['detection_id'] for d in document['detections']]
        if len(set(ids)) != len(ids):
            raise APIError(503)
    return document


def recognition_server(address, *, token_validator, repository, bindings, project_id):
    if not valid_id(project_id):
        raise ValueError('Recognition project ID required')

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, *_args):
            pass

        def respond(self, status, document, correlation):
            raw = json.dumps(document, separators=(',', ':')).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Correlation-ID', correlation)
            if status == 401:
                self.send_header('WWW-Authenticate', 'Bearer')
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            values = self.headers.get_all('X-Correlation-ID', [])
            correlation = values[0] if len(values) == 1 and valid_id(values[0]) else uuid4().hex
            try:
                if self.path == '/healthz':
                    repository.healthy()
                    self.respond(200, {'status': 'ok'}, correlation)
                    return
                if len(values) != 1 or not valid_id(values[0]) or len(self.path) > 2048:
                    raise APIError(400)
                identity = authenticate(self.headers.get_all('Authorization', []), token_validator)
                if identity is None:
                    raise APIError(401)
                identity = verified_identity(identity)
                parsed = urlsplit(self.path)
                prefix = '/api/v1/recognition'
                path = parsed.path.removeprefix(prefix)
                if not parsed.path.startswith(prefix + '/') or parsed.fragment:
                    raise APIError(404)
                try:
                    query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True, max_num_fields=4)
                except ValueError:
                    raise APIError(400) from None
                if path == '/jobs':
                    if set(query) != {'session_id', 'photo_id'} or any(
                            len(v) != 1 or not valid_id(v[0]) for v in query.values()):
                        raise APIError(400)
                    session, photo = query['session_id'][0], query['photo_id'][0]
                    kind = '/jobs'
                    document = None
                elif path.startswith('/jobs/') or path.startswith('/results/'):
                    kind = '/jobs/{job_id}' if path.startswith('/jobs/') else '/results/{result_id}'
                    key = path.split('/')[-1]
                    if query or not valid_id(key) or len(path.split('/')) != 3:
                        raise APIError(400)
                    document = repository.get(kind, key)
                    if document is None:
                        raise APIError(404)
                    session, photo = document['session_id'], document['photo_id']
                else:
                    raise APIError(404)
                binding = bindings.resolve(session, photo, correlation)
                scope = Scope(project_id, binding['module_id'])
                if not allows(identity, SPEC['paths'][kind]['get']['x-authorization'], scope):
                    raise APIError(403)
                # Same owner rule as Attendance (#198): a teacher reads only their own session.
                # Services (Attendance reconciliation) keep module-level reads. No owner: refuse.
                if 'teacher' in identity.roles and (
                        not binding.get('owner_id') or identity.subject_id != binding['owner_id']):
                    raise APIError(403)
                if document is None:
                    job = repository.discover(session, photo)
                    document = {'items': [] if job is None else [job]}
                    candidates = document['items']
                else:
                    candidates = [document]
                for item in candidates:
                    if any(item[field] != binding[field] for field in
                           ('session_id', 'photo_id', 'snapshot_id', 'roster_version', 'correlation_id')):
                        raise APIError(409)
                validate_document(kind, document)
                self.respond(200, document, correlation)
            except (APIError, RequestError) as error:
                self.respond(error.status, {'code': CODES.get(error.status, 'dependency_unavailable'),
                                           'correlation_id': correlation}, correlation)
            except Exception as error:
                # Never log credentials, exception messages, identity proposals or dependencies.
                log_identity_failure(LOGGER, error)
                self.respond(503, {'code': 'dependency_unavailable', 'correlation_id': correlation}, correlation)

    return ThreadingHTTPServer(address, Handler)
