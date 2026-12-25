"""Small HTTP adapter for the S01-08 Auth API and reusable protected operations."""
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import re
from uuid import uuid4

from scripts.checks import contracts
from services.observability.context import bind
from services.observability.telemetry import begin_http, observe_http

from .keystone import log_identity_failure
from .policy import Identity, Scope, allows, authenticate

LOGGER = logging.getLogger(__name__)

MAX_BODY = 16 * 1024
ERROR_CODES = {
    400: 'validation_error', 401: 'unauthenticated', 403: 'forbidden',
    404: 'not_found', 503: 'dependency_unavailable',
}
ID_SCHEMA = contracts.validator({'$ref': 'https://cirrus.invalid/contracts/common/v1.json#/$defs/Id'})
ME_ROLES = frozenset(contracts.http_spec('auth')['paths']['/me']['get']['responses']['200']
                     ['content']['application/json']['schema']['properties']['roles']['items']['enum'])
IDENTITY_ROLES = ME_ROLES | {'student'}
RESOURCE_SERVICES = ('students', 'attendance', 'recognition', 'notifications')
AUTH_RULES = tuple(
    operation['x-authorization']
    for service in ('auth', *RESOURCE_SERVICES)
    for methods in contracts.http_spec(service)['paths'].values()
    for operation in methods.values()
)
PERMISSIONS = frozenset(rule['required_permission'] for rule in AUTH_RULES)
MODULE_RULES = tuple(rule for rule in AUTH_RULES if rule.get('module_scope_required'))


class RequestError(Exception):
    def __init__(self, status):
        self.status = status


def valid_id(value):
    return type(value) is str and ID_SCHEMA.is_valid(value)


def valid_string_set(values, valid_item):
    return type(values) is frozenset and all(type(item) is str and valid_item(item) for item in values)


def verified_identity(identity):
    if (type(identity) is not Identity or type(identity.human) is not bool
            or not valid_id(identity.subject_id) or not valid_id(identity.project_id)
            or not valid_string_set(identity.roles, IDENTITY_ROLES.__contains__)
            or not valid_string_set(identity.self_permissions, PERMISSIONS.__contains__)
            or not valid_string_set(identity.project_permissions, PERMISSIONS.__contains__)
            or type(identity.module_permissions) is not dict):
        raise RequestError(503)
    # Validate a request-local snapshot so later updates to the validator's grants
    # cannot change the values after validation.
    module_permissions = identity.module_permissions.copy()
    if not all(valid_id(module_id) and valid_string_set(grants, PERMISSIONS.__contains__)
               for module_id, grants in module_permissions.items()):
        raise RequestError(503)
    return replace(identity, module_permissions=module_permissions)


def verified_scope(scope):
    if (type(scope) is not Scope or not valid_id(scope.project_id)
            or (scope.module_id is not None and not valid_id(scope.module_id))
            or (scope.recipient_id is not None and not valid_id(scope.recipient_id))
            or not valid_string_set(scope.delegated_subjects, valid_id)):
        raise RequestError(503)
    return scope


@dataclass(frozen=True)
class Operation:
    service: str
    method: str
    path: str
    action: Callable[[Identity, dict, dict | None], tuple[int, dict]]
    resolve_scope: Callable[[dict], Scope | None] | None = None
    pattern: re.Pattern = field(init=False)
    contract: dict = field(init=False)

    def __post_init__(self):
        spec = contracts.http_spec(self.service)
        contract = spec['paths'][self.path][self.method.lower()]
        segments = (spec['servers'][0]['url'] + self.path).split('/')
        pattern = '/'.join(
            f'(?P<{part[1:-1]}>[^/]+)' if part.startswith('{') else re.escape(part) for part in segments
        )
        object.__setattr__(self, 'pattern', re.compile(pattern))
        object.__setattr__(self, 'contract', contract)
        rule = contract['x-authorization']
        if (rule.get('module_scope_required') or rule.get('project_scope_required')) and not self.resolve_scope:
            raise ValueError('Protected operation requires a trusted scope resolver')


def module_scope(resolve_module, identity, module_id):
    scope = resolve_module(module_id)
    if scope is None:
        return None
    scope = verified_scope(scope)
    if scope.project_id == identity.project_id and scope.module_id == module_id:
        return scope


def auth_operations(resolve_module):
    def current_identity(identity, _params, _body):
        return 200, {
            'subject_id': identity.subject_id,
            'project_id': identity.project_id,
            'roles': sorted(identity.effective_roles & ME_ROLES),
            'module_ids': sorted(
                module_id for module_id in identity.module_permissions
                if module_scope(resolve_module, identity, module_id) is not None
            ),
        }

    def module_access(identity, _params, body):
        module_id = body['module_id']
        scope = module_scope(resolve_module, identity, module_id)
        if scope is None:
            return 200, {'allowed': False}
        action = body['action']
        if action == 'auth.access-check':
            allowed = module_id in identity.module_permissions and allows(identity, access_check_rule)
        else:
            allowed = any(rule['required_permission'] == action and allows(identity, rule, scope)
                          for rule in MODULE_RULES)
        return 200, {'allowed': allowed}

    access_check = Operation('auth', 'POST', '/access-checks', module_access)
    access_check_rule = access_check.contract['x-authorization']
    return (
        Operation('auth', 'GET', '/me', current_identity),
        access_check,
    )


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('Duplicate JSON field')
    return obj


def reject_constant(_value):
    raise ValueError('Invalid JSON constant')


def make_handler(validator, operations, telemetry=None):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(5)
            super().setup()

        def log_message(self, _format, *_args):
            # BaseHTTPRequestHandler includes the raw request target in access logs.
            return

        def send_error(self, code, message=None, explain=None):
            # The HTTP parser may pass raw client input in its error arguments.
            self.close_connection = True
            trace = uuid4().hex
            self.respond(code, {'code': 'validation_error', 'correlation_id': trace}, trace)

        def respond(self, status, payload, correlation):
            context = getattr(self, '_telemetry_context', None)
            if context is None or context.correlation_id != correlation:
                context, self._telemetry_started = begin_http(telemetry, getattr(self, 'headers', None), correlation)
            body = json.dumps(payload, separators=(',', ':')).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Correlation-ID', correlation)
            if context is not None:
                self.send_header('traceparent', context.traceparent)
            if status == 401:
                self.send_header('WWW-Authenticate', 'Bearer')
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(body)
            observe_http(telemetry, context, status, getattr(self, '_telemetry_started', 0))

        def read_json(self):
            lengths = self.headers.get_all('Content-Length', ())
            content_types = self.headers.get_all('Content-Type', ())
            if (self.headers.get_all('Transfer-Encoding') or len(lengths) != 1
                    or not re.fullmatch(r'[0-9]{1,5}', lengths[0]) or len(content_types) != 1
                    or content_types[0].split(';', 1)[0].strip().lower() != 'application/json'):
                raise RequestError(400)
            length = int(lengths[0])
            if not 0 < length <= MAX_BODY:
                raise RequestError(400)
            try:
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError('Truncated JSON')
                return json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object, parse_constant=reject_constant)
            except (ValueError, RecursionError, TimeoutError):
                raise RequestError(400) from None

        def execute(self, correlation):
            if (self.command, self.path) == ('GET', '/healthz'):
                # The process answers. Keystone is not asked: a probe must not depend on it.
                return 200, {'status': 'ok'}
            for route in operations:
                match = route.pattern.fullmatch(self.path)
                if route.method == self.command and match:
                    break
            else:
                raise RequestError(404)
            identity = authenticate(self.headers.get_all('Authorization', ()), validator)
            if identity is None:
                raise RequestError(401)
            identity = verified_identity(identity)

            params = match.groupdict()
            for parameter in route.contract['parameters']:
                name = parameter['name']
                if parameter['in'] == 'header':
                    values = self.headers.get_all(name, ())
                    valid = (len(values) == 1 and contracts.validator(parameter['schema']).is_valid(values[0]))
                else:
                    valid = contracts.validator(parameter['schema']).is_valid(params.get(name))
                if not valid:
                    raise RequestError(400)
            scope = route.resolve_scope(params) if route.resolve_scope else None
            if route.resolve_scope and scope is None:
                raise RequestError(404)
            if scope is not None:
                scope = verified_scope(scope)
            if not allows(
                identity, route.contract['x-authorization'], scope,
                teacher_recipient=route.contract['operationId'] == 'getNotificationStatus',
            ):
                raise RequestError(403)
            body = None
            if 'requestBody' in route.contract:
                body = self.read_json()
                schema = route.contract['requestBody']['content']['application/json']['schema']
                if (not contracts.validator(schema).is_valid(body)
                        or body.get('correlation_id', correlation) != correlation):
                    raise RequestError(400)
            status, payload = route.action(identity, params, body)
            spec = contracts.http_spec(route.service)
            response = contracts.response_definition(spec, route.contract['responses'][str(status)])
            contracts.validator(response['content']['application/json']['schema']).validate(payload)
            return status, payload

        def dispatch(self):
            values = self.headers.get_all('X-Correlation-ID', ())
            valid = len(values) == 1 and ID_SCHEMA.is_valid(values[0])
            correlation = values[0] if valid else uuid4().hex
            self._telemetry_context, self._telemetry_started = begin_http(telemetry, self.headers, correlation)
            with bind(self._telemetry_context):
                try:
                    if not valid and self.path != '/healthz':
                        raise RequestError(400)
                    status, payload = self.execute(correlation)
                except RequestError as exc:
                    status = exc.status
                    payload = {'code': ERROR_CODES[status], 'correlation_id': correlation}
                except Exception as error:
                    # Validator and dependency failures must fail closed without exposing exception text.
                    log_identity_failure(LOGGER, error)
                    status = 503
                    payload = {'code': ERROR_CODES[status], 'correlation_id': correlation}
            self.respond(status, payload, correlation)

        do_GET = dispatch
        do_POST = dispatch
        do_PUT = dispatch

    return Handler


def auth_server(address, validator, resolve_module, *, extra_operations=(), telemetry=None):
    return ThreadingHTTPServer(address, make_handler(validator, (*auth_operations(resolve_module), *extra_operations), telemetry))


def single_module(project_id, module_id):
    """Local fixture resolver for the CLI. Real resource services supply their own."""
    return lambda selected: Scope(project_id, module_id) if selected == module_id else None
