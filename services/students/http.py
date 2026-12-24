"""S01-08 Students HTTP adapter with an injected, trusted token validator."""
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import re
from typing import Protocol
from uuid import uuid4

from scripts.checks import contracts
from services.auth.http import RequestError, verified_identity
from services.auth.keystone import log_identity_failure
from services.auth.policy import Identity
from services.observability.context import bind
from services.observability.telemetry import begin_http, observe_http

from . import store
from .store import ServiceError

LOGGER = logging.getLogger(__name__)
SPEC = contracts.http_spec('students')
ID = contracts.validator({'$ref': 'https://cirrus.invalid/contracts/common/v1.json#/$defs/Id'})
BEARER = re.compile(r'Bearer +([A-Za-z0-9._~+/\-]+=*)', re.ASCII | re.IGNORECASE)
MAX_BODY = 3 * 1024 * 1024
ROLES = frozenset({'admin', 'teacher', 'worker', 'student'})
ERROR_CODES = {
    400: 'validation_error', 401: 'unauthenticated', 403: 'forbidden', 404: 'not_found',
    409: 'conflict', 412: 'precondition_failed', 422: 'validation_error', 503: 'dependency_unavailable',
}


@dataclass(frozen=True)
class Principal:
    subject_id: str
    project_id: str
    human: bool
    roles: frozenset[str]
    project_permissions: frozenset[str] = frozenset()
    module_grants: frozenset[tuple[str, str]] = frozenset()


class TokenValidator(Protocol):
    def validate(self, credential: str) -> Identity | Principal | None:
        """Return current verified project grants. Return None for an invalid credential."""


def valid_id(value):
    return type(value) is str and ID.is_valid(value)


def valid_permissions(values, choices):
    return (type(values) is frozenset and all(type(value) is str for value in values)
            and values <= choices)


def authenticate(headers, validator):
    values = headers.get_all('Authorization', ())
    match = BEARER.fullmatch(values[0]) if len(values) == 1 and len(values[0]) <= 8192 else None
    if match is None:
        raise ServiceError(401)
    principal = validator.validate(match[1])
    if principal is None:
        raise ServiceError(401)
    if type(principal) is Identity:
        principal = principal_from_identity(principal)
    if (type(principal) is not Principal or not valid_id(principal.subject_id)
            or not valid_id(principal.project_id) or type(principal.human) is not bool
            or not valid_permissions(principal.roles, ROLES)
            or not valid_permissions(principal.project_permissions, PROJECT_ACTIONS)
            or type(principal.module_grants) is not frozenset
            or not all(type(grant) is tuple and len(grant) == 2 and valid_id(grant[0])
                       and type(grant[1]) is str and grant[1] in MODULE_ACTIONS
                       for grant in principal.module_grants)):
        raise ServiceError(503)
    return principal


def path_pattern(path):
    parts = [re.escape(part) if not part.startswith('{') else f'(?P<{part[1:-1]}>[^/]+)'
             for part in (SPEC['servers'][0]['url'] + path).split('/')]
    return re.compile('/'.join(parts))


ROUTES = tuple(
    (method.upper(), path_pattern(path), operation)
    for path, methods in SPEC['paths'].items() for method, operation in methods.items()
)
PROJECT_ACTIONS = frozenset(op['x-authorization']['required_permission'] for _, _, op in ROUTES
                            if op['x-authorization'].get('project_scope_required'))
MODULE_ACTIONS = frozenset(op['x-authorization']['required_permission'] for _, _, op in ROUTES
                           if op['x-authorization'].get('module_scope_required'))



def principal_from_identity(identity: Identity) -> Principal:
    """Adapt only a fully validated, request-local shared Auth identity.

    Cross-service grants are valid Auth data, but never imply Students grants.
    Self, project and module permissions retain their distinct scopes.
    """
    try:
        verified = verified_identity(identity)
    except RequestError:
        raise ServiceError(503) from None
    return Principal(
        subject_id=verified.subject_id,
        project_id=verified.project_id,
        human=verified.human,
        roles=verified.roles,
        project_permissions=verified.project_permissions & PROJECT_ACTIONS,
        module_grants=frozenset(
            (module_id, action)
            for module_id, actions in verified.module_permissions.items()
            for action in actions & MODULE_ACTIONS
        ),
    )


def authorize(principal, operation, project_id, module_id):
    rule = operation['x-authorization']
    roles = principal.roles - {'worker'} if principal.human else principal.roles
    if (principal.project_id != project_id or not roles.intersection(rule['allowed_roles'])
            or (rule.get('human_only') and not principal.human)):
        raise ServiceError(403)
    action = rule['required_permission']
    if rule.get('project_scope_required'):
        if action not in principal.project_permissions:
            raise ServiceError(403)
        return []
    modules = sorted(module for module, grant in principal.module_grants if grant == action)
    if (module_id is not None and module_id not in modules) or (
        not modules and operation['operationId'] != 'listModules'
    ):
        raise ServiceError(403)
    return modules


def unique_object(pairs):
    obj = dict(pairs)
    if len(pairs) != len(obj):
        raise ValueError('Duplicate JSON field')
    return obj


def invalid_constant(_value):
    raise ValueError('Invalid JSON number')


def read_resource(db, operation_id, params, modules):
    if operation_id == 'listModules':
        return {'items': store.list_modules(db, modules)}
    if operation_id == 'getStudent':
        return store.visible_student(db, params['student_id'], modules)
    if operation_id == 'getModule':
        return store.module(db, params['module_id'])
    if operation_id == 'getCurrentOfficialRoster':
        selected = store.required(store.current_snapshot_id(db, params['module_id']))
        return dict(store.snapshot(db, selected['snapshot_id']), official=True, current=True)
    if operation_id == 'getRosterSnapshot':
        if store.snapshot_module(db, params['snapshot_id']) not in modules:
            # A guessed opaque snapshot ID must not disclose another module's data existence.
            raise ServiceError(404)
        return store.snapshot(db, params['snapshot_id'])
    raise RuntimeError('Unknown Students read operation')


def write_resource(db, operation_id, params, body, principal, correlation):
    if operation_id == 'createStudent':
        return store.create_student(db, body)
    if operation_id == 'createModule':
        return store.create_module(db, body)
    if operation_id == 'setEnrollment':
        return store.set_enrollment(db, params['module_id'], params['student_id'], body['state'])
    if operation_id == 'createRosterSnapshot':
        return store.import_snapshot(db, params['module_id'], body, principal.subject_id, correlation)
    raise RuntimeError('Unknown Students write operation')


def written_resource(db, operation_id, result):
    if operation_id == 'createStudent':
        return 201, store.student(db, result)
    if operation_id == 'createModule':
        return 201, store.module(db, result)
    if operation_id == 'createRosterSnapshot':
        return 201, store.snapshot(db, result)
    if operation_id == 'setEnrollment':
        return 200, {'state': result}
    raise RuntimeError('Unknown Students write response')


def students_server(address, connect, token_validator: TokenValidator, *, project_id, telemetry=None):
    """Host the Students API for one configured Keystone project and Students database."""
    if not valid_id(project_id):
        raise ValueError('Students requires a valid configured project ID')

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(10)
            super().setup()

        def log_message(self, _format, *_args):
            # The default logger includes unsanitized client inputs.
            return

        def read_body(self, operation, correlation):
            lengths = self.headers.get_all('Content-Length', ())
            types = self.headers.get_all('Content-Type', ())
            if (self.headers.get_all('Transfer-Encoding') or len(lengths) != 1
                    or not re.fullmatch(r'[0-9]{1,7}', lengths[0]) or len(types) != 1
                    or types[0].split(';', 1)[0].strip().lower() != 'application/json'):
                raise ServiceError(400)
            length = int(lengths[0])
            if not 0 < length <= MAX_BODY:
                raise ServiceError(400)
            try:
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError('Incomplete request')
                body = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object,
                                  parse_constant=invalid_constant)
                schema = operation['requestBody']['content']['application/json']['schema']
                if not contracts.validator(schema).is_valid(body):
                    raise ValueError('Invalid body')
                if body.pop('correlation_id', correlation) != correlation:
                    raise ValueError('Incorrect correlation ID')
                if 'expected_roster_version' in body and type(body['expected_roster_version']) is not int:
                    raise ValueError('Invalid roster version')
                # PostgreSQL text cannot represent NUL or unpaired surrogate code points.
                if any(b'\x00' in value.encode('utf-8') for value in text_values(body)):
                    raise ValueError('Invalid text')
            except (ValueError, RecursionError, TimeoutError):
                raise ServiceError(400) from None
            return body

        def execute(self, correlation):
            if (self.command, self.path) == ('GET', '/healthz'):
                with connect() as db:
                    db.execute('SELECT 1').fetchone()
                return 200, {'status': 'ok'}
            for method, pattern, operation in ROUTES:
                match = pattern.fullmatch(self.path)
                if method == self.command and match is not None:
                    break
            else:
                raise ServiceError(404)
            principal = authenticate(self.headers, token_validator)
            params = match.groupdict()
            headers = {}
            for parameter in operation['parameters']:
                name = parameter['name']
                if parameter['in'] == 'header':
                    values = self.headers.get_all(name, ())
                    value = values[0] if len(values) == 1 else None
                    headers[name] = value
                else:
                    value = params.get(name)
                if not contracts.validator(parameter['schema']).is_valid(value):
                    raise ServiceError(400)
            modules = authorize(principal, operation, project_id, params.get('module_id'))
            operation_id = operation['operationId']
            body = self.read_body(operation, correlation) if 'requestBody' in operation else None
            with connect() as db:
                if body is None:
                    status, payload = 200, read_resource(db, operation_id, params, modules)
                else:
                    db.execute('SELECT students.bind_verified_actor(%s, %s)',
                               (principal.subject_id, correlation))
                    resource = '/'.join(params.values()) or '-'
                    scope = (principal.subject_id, operation_id, resource, headers['Idempotency-Key'])
                    result = store.mutate(db, scope, body,
                                           lambda: write_resource(db, operation_id, params, body, principal, correlation))
                    status, payload = written_resource(db, operation_id, result)
                response = contracts.response_definition(SPEC, operation['responses'][str(status)])
                contracts.validator(response['content']['application/json']['schema']).validate(payload)
            return status, payload

        def respond(self, status, payload, correlation):
            context = getattr(self, '_telemetry_context', None)
            if context is None or context.correlation_id != correlation:
                context, self._telemetry_started = begin_http(telemetry, getattr(self, 'headers', None), correlation)
            wire = json.dumps(payload, separators=(',', ':')).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(wire)))
            self.send_header('X-Correlation-ID', correlation)
            if context is not None:
                self.send_header('traceparent', context.traceparent)
            self.send_header('Cache-Control', 'no-store')
            if status == 401:
                self.send_header('WWW-Authenticate', 'Bearer')
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(wire)
            observe_http(telemetry, context, status, getattr(self, '_telemetry_started', 0),
                         database_error=getattr(self, '_telemetry_database_error', False))

        def send_error(self, code, message=None, explain=None):
            self.close_connection = True
            correlation = uuid4().hex
            status = 404 if code == 501 else 400
            self.respond(status, {'code': ERROR_CODES[status], 'correlation_id': correlation}, correlation)

        def dispatch(self):
            values = self.headers.get_all('X-Correlation-ID', ())
            correlation = values[0] if len(values) == 1 and valid_id(values[0]) else None
            valid = correlation is not None
            correlation = correlation if valid else uuid4().hex
            self._telemetry_context, self._telemetry_started = begin_http(telemetry, self.headers, correlation)
            with bind(self._telemetry_context):
                try:
                    if not valid and self.path != '/healthz':
                        raise ServiceError(400)
                    status, payload = self.execute(correlation)
                except ServiceError as error:
                    status = error.status
                    payload = {'code': ERROR_CODES[status], 'correlation_id': correlation}
                except Exception as error:
                    log_identity_failure(LOGGER, error)
                    sqlstate = getattr(error, 'sqlstate', None)
                    # Driver errors can have no SQLSTATE (for example a lost connection).
                    # Keep unknown values out of diagnostics while classifying them.
                    self._telemetry_database_error = hasattr(error, 'sqlstate')
                    if isinstance(sqlstate, str) and re.fullmatch(r'[0-9A-Z]{5}', sqlstate) and self.path != '/healthz':
                        # Preserve the existing sanitized logger for uninstrumented callers.
                        # /healthz itself stays quiet: a down database is its expected answer,
                        # not an error to page on; every other request still logs as before.
                        LOGGER.error('Students database failure (SQLSTATE %s)', sqlstate)
                    status = 503
                    payload = {'code': ERROR_CODES[status], 'correlation_id': correlation}
            self.respond(status, payload, correlation)

        do_GET = do_POST = do_PUT = dispatch

    return ThreadingHTTPServer(address, Handler)


def text_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from text_values(item)
    elif isinstance(value, list):
        for item in value:
            yield from text_values(item)
