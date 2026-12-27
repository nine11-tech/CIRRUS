"""One synthetic Keystone for the access-rights tests. No real identity, host or credential.

FakeKeystone answers only the calls CIRRUS makes: token issue (password and application
credential), token validation, a user's groups and a group's roles on a project. It keeps
live state, so a test can remove a membership or revoke a token between two requests.
Every secret and bearer is generated per instance.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
from unittest.mock import patch

from scripts.checks import contracts
from services.auth.policy import Scope, allows

PROJECT = 'synthetic-project'
SERVICE_PROJECT = 'service-project'
MODULE = 'synthetic-module'
OTHER_MODULE = 'synthetic-other-module'
GROUP = 'synthetic-teachers'
TEACHER = 'synthetic-teacher'
SECOND_TEACHER = 'synthetic-second-teacher'
ADMINISTRATOR = 'synthetic-roster-administrator'
ADMIN_GROUP = 'synthetic-roster-administrators'
VALIDATION = 'synthetic-validation'
ATTENDANCE_SERVICE = 'synthetic-attendance-service'
RECOGNITION_SERVICE = 'synthetic-recognition-service'
SERVICES = ('auth', 'students', 'attendance', 'recognition', 'notifications')


def operations():
    """Every published operation: (service, operationId) -> x-authorization."""
    return {(service, operation['operationId']): operation['x-authorization']
            for service in SERVICES
            for methods in contracts.http_spec(service)['paths'].values()
            for operation in methods.values()}


def allowed_operations(identity, services=SERVICES, module=MODULE, project=PROJECT):
    """Operation IDs the contract rules let this identity call on one module."""
    return {name for (service, name), rule in operations().items()
            if service in services and allows(
                identity, rule, Scope(project) if rule.get('project_scope_required') else Scope(project, module))}


class Reply:
    def __init__(self, status, document=None, headers=None):
        self.status, self.headers = status, headers or {}
        self.body = document if isinstance(document, bytes) else json.dumps(document or {}).encode()

    def read(self, size=-1):
        return self.body if size < 0 else self.body[:size]

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


@dataclass
class Token:
    subject: str
    project: str
    roles: list
    methods: list
    expires_at: datetime
    revoked: bool = False
    trust: dict | None = None


class FakeKeystone:
    def __init__(self, *, start=None, lifetime=timedelta(hours=1)):
        self.now = start          # None: the real clock
        self.lifetime = lifetime
        self.passwords, self.applications, self.tokens = {}, {}, {}
        self.memberships = {}     # subject -> set of group IDs
        self.group_roles = {}     # (project, group) -> list of role names
        self.calls = []           # (method, path), in order
        self.requests = []
        self.fault = None         # callable(method, path) -> Reply, exception or None
        self.add_user(TEACHER, roles=['teacher'], groups=[GROUP])
        self.group_roles[PROJECT, GROUP] = ['teacher']
        self.validation = self.add_application(VALIDATION, SERVICE_PROJECT, ['service'])
        self.attendance_service = self.add_application(ATTENDANCE_SERVICE, PROJECT, ['worker'])
        self.recognition_service = self.add_application(RECOGNITION_SERVICE, PROJECT, ['worker'])

    def clock(self):
        return self.now or datetime.now(timezone.utc)

    def advance(self, **delta):
        self.now += timedelta(**delta)

    # Provisioning ---------------------------------------------------------------------
    def add_user(self, subject, *, roles, groups=(), project=PROJECT):
        self.passwords[subject] = (secrets.token_urlsafe(16), project, list(roles))
        self.memberships[subject] = set(groups)

    def add_administrator(self):
        """The roster administrator as the Auth README creates it: one user, one group, one role."""
        self.add_user(ADMINISTRATOR, roles=['cirrus-admin'], groups=[ADMIN_GROUP])
        self.group_roles[PROJECT, ADMIN_GROUP] = ['cirrus-admin']

    def add_application(self, subject, project, roles, url='https://identity.example/v3'):
        name, value = secrets.token_hex(16), secrets.token_urlsafe(24)
        self.applications[name] = (value, subject, project, list(roles))
        self.memberships.setdefault(subject, set())
        return dict(zip(('auth_type', 'auth_url', 'application_credential_id', 'application_credential_secret'),
                        ('v3applicationcredential', url, name, value)))

    def token(self, subject=TEACHER, *, project=PROJECT, roles=('teacher',), methods=('password',), lifetime=None):
        """Issue any token directly, including shapes the login path never returns."""
        value = secrets.token_urlsafe(32)
        self.tokens[value] = Token(subject, project, list(roles), list(methods),
                                   self.clock() + (lifetime or self.lifetime))
        return value

    def service_token(self, subject, **changes):
        return self.token(subject, **{'roles': ('worker',), 'methods': ('application_credential',), **changes})

    def login(self, subject=TEACHER):
        """The same request #173's signInWithPassword sends; returns the token Keystone issues."""
        value, project, _roles = self.passwords[subject]
        reply = self.handle('POST', '/auth/tokens', {}, json.dumps({'auth': {
            'identity': {'methods': ['password'], 'password': {'user': {
                'name': subject, 'domain': {'name': 'Default'}, 'password': value}}},
            'scope': {'project': {'id': project}}}}).encode())
        assert reply.status == 201
        return reply.headers['X-Subject-Token']

    # Protocol -------------------------------------------------------------------------
    def handle(self, method, path, headers, body=b''):
        self.calls.append((method, path))
        headers = {name.lower(): value for name, value in headers.items()}
        self.requests.append((method, path, headers, body))
        if self.fault is not None:
            outcome = self.fault(method, path)
            if isinstance(outcome, BaseException):
                raise outcome
            if outcome is not None:
                return outcome
        if (method, path) == ('POST', '/auth/tokens'):
            return self._issue(json.loads(body)['auth'])
        caller = self._live(headers.get('x-auth-token'))
        if caller is None:
            return Reply(401)
        if caller.roles != ['service']:
            return Reply(403)
        if (method, path) == ('GET', '/auth/tokens'):
            subject = self._live(headers.get('x-subject-token'))
            return Reply(404) if subject is None else Reply(200, self._document(subject))
        parts = path.strip('/').split('/')
        if method == 'GET' and len(parts) == 3 and parts[0] == 'users' and parts[2] == 'groups':
            return self._collection('groups', [{'id': group} for group in sorted(self.memberships.get(parts[1], ()))])
        if method == 'GET' and len(parts) == 5 and parts[0] == 'projects' and parts[4] == 'roles':
            return self._collection('roles', [{'id': 'role-' + name, 'name': name}
                                              for name in self.group_roles.get((parts[1], parts[3]), ())])
        raise AssertionError('CIRRUS made an unexpected Keystone call: ' + method + ' ' + path)

    def open(self, request, timeout):
        """urllib opener interface, for clients that take one."""
        path = request.full_url.split('/v3', 1)[1]
        return self.handle(request.get_method(), path, dict(request.header_items()), request.data)

    def _live(self, value):
        record = self.tokens.get(value)
        return record if record and not record.revoked and record.expires_at > self.clock() else None

    def _issue(self, auth):
        identity = auth['identity']
        if identity['methods'] == ['password']:
            user = identity['password']['user']
            value, project, roles = self.passwords.get(user['name'], (None, None, None))
            if value is None or not secrets.compare_digest(value, user['password']) or auth['scope'] != {'project': {'id': project}}:
                return Reply(401)
            subject, methods = user['name'], ['password']
        else:
            sent = identity['application_credential']
            value, subject, project, roles = self.applications.get(sent['id'], (None,) * 4)
            if value is None or not secrets.compare_digest(value, sent['secret']):
                return Reply(401)
            methods = ['application_credential']
        bearer = self.token(subject, project=project, roles=roles, methods=methods)
        return Reply(201, self._document(self.tokens[bearer]), {'X-Subject-Token': bearer})

    @staticmethod
    def _document(token):
        return {'token': {'user': {'id': token.subject}, 'project': {'id': token.project},
                          'roles': [{'name': name} for name in token.roles], 'methods': token.methods,
                          'expires_at': token.expires_at.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z'),
                          **({} if token.trust is None else {'OS-TRUST:trust': token.trust})}}

    @staticmethod
    def _collection(key, items):
        return Reply(200, {key: items, 'links': {'next': None}})


def module_scopes(*modules, project=PROJECT):
    return {module: {'project_id': project, 'required_role': 'teacher'} for module in modules or (MODULE,)}


def private_json(folder, name, document):
    path = Path(folder) / name
    path.unlink(missing_ok=True)
    path.write_text(document if isinstance(document, str) else json.dumps(document), encoding='utf-8')
    path.chmod(0o400)
    return str(path)


@contextmanager
def environment(folder, keystone, *, scopes=None, cafile='synthetic-ca', **extra):
    """Exactly the factory settings, from private files. No ambient variable is visible."""
    settings = {
        'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE': private_json(folder, 'validation.json', keystone.validation),
        'CIRRUS_KEYSTONE_CA_FILE': cafile,
        'CIRRUS_KEYSTONE_SERVICE_PROJECT_ID': SERVICE_PROJECT,
        'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE': private_json(
            folder, 'scopes.json', module_scopes() if scopes is None else scopes),
        **extra,
    }
    with patch.dict(os.environ, settings, clear=True):
        yield


def build(factory, folder, keystone, **settings):
    """Run a real factory; only its network opener is replaced."""
    with environment(folder, keystone, **settings), \
            patch('services.auth.keystone.ssl.create_default_context'), \
            patch('services.auth.keystone.urllib.request.build_opener', return_value=keystone):
        validator = factory()
    validator.clock = keystone.clock
    return validator


def service_map(modules=(MODULE,), project=PROJECT):
    """The reviewed private map: Keystone user ID -> project, modules and permissions."""
    return {subject: {'project_id': project, 'modules': list(modules), 'permissions': permissions}
            for subject, permissions in ((ATTENDANCE_SERVICE, ['students.roster.read', 'recognition.read']),
                                         (RECOGNITION_SERVICE, ['attendance.read']))}
