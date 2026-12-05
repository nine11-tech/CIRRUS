"""S02-04 HTTP acceptance tests with synthetic credentials and service actions."""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import http.client
import io
import json
import threading
import unittest

from scripts.checks import contracts
from services.auth.fake import FakeKeystone, MODULE, PROJECT, TokenRecord, demo_credential, demo_validator
from services.auth.http import Operation, auth_server
from services.auth.policy import Scope

ME = '/api/v1/auth/me'
CHECK = '/api/v1/auth/access-checks'
MODULE_PATH = '/api/v1/students/modules/'
CREATE = '/api/v1/students/students'
NOTIFICATION = '/api/v1/notifications/requests/synthetic-notification'
OTHER_MODULE = 'synthetic-other-module'
OTHER_PROJECT = 'synthetic-other-project'
CROSS_MODULE = 'synthetic-cross-module'
CORRELATION = 'synthetic-auth-trace'
STUDENT = {'student_id': 'SYN-001', 'student_name': 'Synthetic Student'}


class AuthHTTPTests(unittest.TestCase):
    def setUp(self):
        self.effects = []
        self.validator_calls = []
        demo = demo_validator()
        teacher = demo.validate(demo_credential('teacher'))
        admin = demo.validate(demo_credential('admin'))
        self.invalid_identities = {
            'human-string': replace(admin, human='false'),
            'human-integer': replace(admin, human=1),
            'roles-string': replace(teacher, roles='teacher'),
            'roles-integer-item': replace(teacher, roles=frozenset({'teacher', 1})),
            'roles-unknown': replace(teacher, roles=frozenset({'teacher', 'owner'})),
            'self-string': replace(teacher, self_permissions='auth.self.read auth.access-check'),
            'project-string': replace(admin, project_permissions='students.manage'),
            'project-map': replace(admin, project_permissions={'students.manage': False}),
            'module-list': replace(teacher, module_permissions=[MODULE]),
            'module-key': replace(teacher, module_permissions={1: frozenset({'students.read'})}),
            'module-string-grant': replace(teacher, module_permissions={MODULE: 'prefix.students.read'}),
            'module-nested-grant': replace(teacher, module_permissions={MODULE: frozenset({('students.read',)})}),
            'module-unknown-grant': replace(teacher, module_permissions={MODULE: frozenset({'unknown'})}),
            'project-id': replace(teacher, project_id=1),
            'empty-subject': replace(teacher, subject_id=''),
            'invalid-identity-type': {'subject_id': teacher.subject_id},
        }
        invalid_credentials = {
            demo_credential(profile): identity for profile, identity in self.invalid_identities.items()
        }
        extras = {
            'teacher-no-grant': replace(teacher, module_permissions={MODULE: frozenset()}),
            'teacher-no-self': replace(teacher, self_permissions=frozenset()),
            'teacher-project-grant': replace(teacher, project_permissions=frozenset({'students.manage'})),
            'teacher-cross-module-grant': replace(teacher,
                                                  module_permissions={**teacher.module_permissions,
                                                                      CROSS_MODULE: frozenset({'students.read'})}),
            'worker': replace(teacher, roles=frozenset({'worker'}), human=False,
                              module_permissions={MODULE: frozenset({'attendance.read'})}),
            'admin-no-grant': replace(admin, project_permissions=frozenset(),
                                      module_permissions={MODULE: frozenset({'students.manage'})}),
            'admin-other-project': replace(admin, project_id=OTHER_PROJECT),
            'admin-service': replace(admin, human=False),
            'recipient': replace(teacher, module_permissions={MODULE: frozenset({'notifications.read'})}),
            'other-recipient': replace(teacher, subject_id='synthetic-other-teacher',
                                       module_permissions={MODULE: frozenset({'notifications.read'})}),
            'other-recipient-mixed-role': replace(teacher, subject_id='synthetic-other-teacher',
                                                  roles=frozenset({'teacher', 'worker'}),
                                                  module_permissions={MODULE: frozenset({'notifications.read'})}),
            'delegate': replace(teacher, subject_id='synthetic-delegate',
                                module_permissions={MODULE: frozenset({'notifications.read'})}),
        }
        extra_validator = FakeKeystone({
            demo_credential(profile): TokenRecord(identity, 2) for profile, identity in extras.items()
        }, clock=lambda: 1)
        outer = self

        class Validator:
            def validate(self, credential):
                outer.validator_calls.append(credential)
                if credential == demo_credential('validator-error'):
                    raise RuntimeError('private dependency detail ' + credential)
                if credential == demo_credential('validator-invalid-identity'):
                    return replace(teacher, subject_id='bad identity')
                if credential in invalid_credentials:
                    return invalid_credentials[credential]
                return demo.validate(credential) or extra_validator.validate(credential)

        modules = {
            MODULE: Scope(PROJECT, MODULE),
            OTHER_MODULE: Scope(PROJECT, OTHER_MODULE),
            CROSS_MODULE: Scope(OTHER_PROJECT, CROSS_MODULE),
        }
        self.invalid_notification_scopes = {
            'bad-delegates-string': Scope(PROJECT, MODULE, teacher.subject_id, 'prefix-synthetic-delegate'),
            'bad-delegates-item': Scope(PROJECT, MODULE, teacher.subject_id, frozenset({1})),
            'bad-recipient': Scope(PROJECT, MODULE, 1),
        }

        def read_module(identity, params, _body):
            self.effects.append(('read', identity.subject_id))
            return 200, {'module_id': params['module_id'], 'module_name': 'Synthetic Module'}

        def create_student(identity, _params, body):
            self.effects.append(('create', identity.subject_id))
            return 201, {name: body[name] for name in STUDENT}

        def read_roster(identity, params, _body):
            self.effects.append(('roster', identity.subject_id))
            return 200, {
                'module_id': params['module_id'], 'snapshot_id': 'synthetic-roster',
                'roster_version': 1, 'source_id': 'synthetic-source',
                'captured_at': '2026-01-01T00:00:00Z', 'students': [STUDENT],
                'official': True, 'current': True,
            }

        def read_notification(identity, params, _body):
            self.effects.append(('notification', identity.subject_id))
            return 200, {
                'notification_id': params['notification_id'], 'session_id': 'synthetic-session',
                'finalization_id': 'synthetic-finalization', 'status': 'queued',
            }

        notification_scopes = {
            'synthetic-notification': Scope(PROJECT, MODULE, teacher.subject_id, frozenset({'synthetic-delegate'})),
            **self.invalid_notification_scopes,
        }
        self.server = auth_server(('127.0.0.1', 0), Validator(), modules.get, extra_operations=(
            Operation('students', 'GET', '/modules/{module_id}', read_module,
                      lambda params: modules.get(params['module_id'])),
            Operation('students', 'POST', '/students', create_student, lambda _params: Scope(PROJECT)),
            Operation('students', 'GET', '/modules/{module_id}/rosters/current', read_roster,
                      lambda params: modules.get(params['module_id'])),
            Operation('notifications', 'GET', '/requests/{notification_id}', read_notification,
                      lambda params: notification_scopes.get(params['notification_id'])),
        ))
        thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, path=ME, *, profile=None, authorization=(), body=None, extra=(),
                correlation=CORRELATION, idempotency=True):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        try:
            connection.putrequest('POST' if body is not None else 'GET', path)
            if correlation is not None:
                connection.putheader('X-Correlation-ID', correlation)
            if profile is not None:
                connection.putheader('Authorization', 'Bearer ' + demo_credential(profile))
            for header in authorization:
                connection.putheader('Authorization', header)
            if body is not None:
                body = body if isinstance(body, bytes) else json.dumps(body).encode()
                connection.putheader('Content-Type', 'application/json')
                connection.putheader('Content-Length', str(len(body)))
                if idempotency:
                    connection.putheader('Idempotency-Key', 'synthetic-auth-request')
            for key, value in extra:
                connection.putheader(key, value)
            connection.endheaders(body)
            response = connection.getresponse()
            return response.status, json.loads(response.read()), dict(response.getheaders())
        finally:
            connection.close()

    def assert_error(self, result, status, code):
        actual, body, headers = result
        self.assertEqual(actual, status)
        self.assertEqual(body, {'code': code, 'correlation_id': CORRELATION})
        self.assertEqual(headers['X-Correlation-ID'], CORRELATION)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        if status == 401:
            self.assertEqual(headers['WWW-Authenticate'], 'Bearer')

    def test_missing_invalid_expired_and_revoked_credentials_are_401(self):
        for profile in (None, 'unknown', 'expired', 'revoked'):
            with self.subTest(profile=profile):
                self.assert_error(self.request(MODULE_PATH + MODULE, profile=profile), 401, 'unauthenticated')
        self.assertEqual(self.effects, [])

    def test_invalid_authorization_syntax_does_not_call_validator(self):
        valid = 'Bearer ' + demo_credential('teacher')
        for headers in (('Bearer',), ('Basic opaque',), ('Bearer two words',), ('Bearer\topaque',),
                        ('Bearer opaque, opaque',), (valid, valid), ('Bearer ' + 'x' * 9000,)):
            with self.subTest(header_count=len(headers)):
                self.assert_error(self.request(authorization=headers), 401, 'unauthenticated')
        self.assertEqual(self.validator_calls, [])

    def test_valid_identity_comes_from_the_validator(self):
        status, body, headers = self.request(profile='teacher', extra=(('X-User-ID', 'spoofed'),))
        self.assertEqual(status, 200)
        self.assertEqual(body, {
            'subject_id': 'synthetic-teacher', 'project_id': PROJECT,
            'roles': ['teacher'], 'module_ids': [MODULE],
        })
        contracts.validate_http({
            'service': 'auth', 'path': '/me', 'method': 'get', 'direction': 'response',
            'status': '200', 'request_parameters': {'X-Correlation-ID': CORRELATION},
            'response_headers': headers, 'media_type': 'application/json', 'body': body,
        })

    def test_teacher_reads_assigned_module(self):
        status, body, _ = self.request(MODULE_PATH + MODULE, profile='teacher')
        self.assertEqual((status, body['module_id']), (200, MODULE))
        self.assertEqual(self.effects, [('read', 'synthetic-teacher')])

    def test_me_exposes_only_granted_modules_in_the_verified_project(self):
        profile = 'teacher-cross-module-grant'
        status, body, headers = self.request(profile=profile)
        self.assertEqual((status, body), (200, {
            'subject_id': 'synthetic-teacher', 'project_id': PROJECT,
            'roles': ['teacher'], 'module_ids': [MODULE],
        }))
        self.assertNotIn(demo_credential(profile), repr((body, headers)))
        self.assert_error(self.request(MODULE_PATH + CROSS_MODULE, profile=profile), 403, 'forbidden')
        self.assertEqual(self.request(MODULE_PATH + MODULE, profile=profile)[0], 200)
        self.assertEqual(self.effects, [('read', 'synthetic-teacher')])

    def test_teacher_cannot_read_another_module_or_project(self):
        for module in (OTHER_MODULE, CROSS_MODULE):
            self.assert_error(self.request(MODULE_PATH + module, profile='teacher'), 403, 'forbidden')
        self.assert_error(self.request(MODULE_PATH + CROSS_MODULE, profile='teacher-cross-module-grant'),
                          403, 'forbidden')
        self.assertEqual(self.effects, [])

    def test_module_membership_without_action_is_insufficient(self):
        self.assert_error(self.request(MODULE_PATH + MODULE, profile='teacher-no-grant'), 403, 'forbidden')
        self.assertEqual(self.effects, [])

    def test_student_and_teacher_cannot_do_project_admin_operation(self):
        for profile in ('student', 'teacher', 'teacher-project-grant'):
            self.assert_error(self.request(CREATE, profile=profile, body=STUDENT), 403, 'forbidden')
        self.assert_error(self.request(profile='student'), 403, 'forbidden')
        self.assertEqual(self.effects, [])

    def test_admin_requires_human_project_scope_and_action(self):
        for profile in ('admin-no-grant', 'admin-other-project', 'admin-service'):
            self.assert_error(self.request(CREATE, profile=profile, body=STUDENT), 403, 'forbidden')
        self.assertEqual(self.effects, [])
        status, body, _ = self.request(CREATE, profile='admin', body=STUDENT)
        self.assertEqual((status, body), (201, STUDENT))
        self.assertEqual(self.effects, [('create', 'synthetic-admin')])

    def test_spoofed_identity_role_project_and_module_headers_do_not_grant_access(self):
        spoofed = (('X-User-ID', 'synthetic-admin'), ('X-Role', 'admin'),
                   ('X-Project-ID', PROJECT), ('X-Module-ID', MODULE))
        self.assert_error(self.request(CREATE, profile='teacher', body=STUDENT, extra=spoofed), 403, 'forbidden')
        self.assert_error(self.request(CREATE, profile='admin-other-project', body=STUDENT, extra=spoofed),
                          403, 'forbidden')
        self.assert_error(self.request(MODULE_PATH + OTHER_MODULE, profile='teacher', extra=spoofed), 403, 'forbidden')
        self.assertEqual(self.effects, [])

    def test_protected_recipient_or_delegation_is_required_in_addition_to_module_action(self):
        for profile in ('other-recipient', 'other-recipient-mixed-role'):
            result = self.request(NOTIFICATION, profile=profile, extra=(('X-User-ID', 'synthetic-teacher'),))
            self.assert_error(result, 403, 'forbidden')
        self.assert_error(self.request(NOTIFICATION, profile='teacher'), 403, 'forbidden')
        for profile in ('recipient', 'delegate'):
            self.assertEqual(self.request(NOTIFICATION, profile=profile)[0], 200)
        self.assertEqual(self.effects, [('notification', 'synthetic-teacher'), ('notification', 'synthetic-delegate')])

    def test_access_check_is_advisory_and_requires_own_permission(self):
        for module, action, expected in ((MODULE, 'students.read', True), (OTHER_MODULE, 'students.read', False),
                                         (CROSS_MODULE, 'students.read', False), (MODULE, 'students.manage', False)):
            result = self.request(CHECK, profile='teacher', body={'module_id': module, 'action': action})
            self.assertEqual(result[:2], (200, {'allowed': expected}))
        self.assert_error(self.request(CHECK, profile='teacher-no-self',
                                       body={'module_id': MODULE, 'action': 'students.read'}), 403, 'forbidden')
        self.assert_error(self.request(profile='teacher-no-self'), 403, 'forbidden')
        self.assertEqual(self.effects, [])

    def test_access_check_evaluates_its_self_action_only_on_assigned_modules(self):
        for module, expected in ((MODULE, True), (OTHER_MODULE, False), (CROSS_MODULE, False)):
            with self.subTest(module=module):
                result = self.request(CHECK, profile='teacher-cross-module-grant',
                                      body={'module_id': module, 'action': 'auth.access-check'})
                self.assertEqual(result[:2], (200, {'allowed': expected}))
        self.assert_error(self.request(CHECK, profile='teacher-no-self',
                                       body={'module_id': MODULE, 'action': 'auth.access-check'}), 403, 'forbidden')
        self.assertEqual(self.effects, [])

    def test_demo_teacher_roster_grant_is_module_scoped(self):
        for module, expected in ((MODULE, True), (OTHER_MODULE, False), (CROSS_MODULE, False)):
            with self.subTest(module=module):
                result = self.request(CHECK, profile='teacher',
                                      body={'module_id': module, 'action': 'students.roster.read'})
                self.assertEqual(result[:2], (200, {'allowed': expected}))
        self.assertEqual(self.effects, [])
        for module in (OTHER_MODULE, CROSS_MODULE):
            self.assert_error(self.request(MODULE_PATH + module + '/rosters/current', profile='teacher'),
                              403, 'forbidden')
        self.assertEqual(self.effects, [])
        self.assertEqual(self.request(MODULE_PATH + MODULE + '/rosters/current', profile='teacher')[0], 200)
        self.assertEqual(self.effects, [('roster', 'synthetic-teacher')])

    def test_worker_keeps_only_eligible_operation_access(self):
        self.assertEqual(self.request(profile='worker')[0], 200)
        result = self.request(CHECK, profile='worker', body={'module_id': MODULE, 'action': 'attendance.read'})
        self.assertEqual(result[:2], (200, {'allowed': True}))
        self.assert_error(self.request(MODULE_PATH + MODULE, profile='worker'), 403, 'forbidden')
        self.assertEqual(self.effects, [])

    def test_access_check_enforces_headers_closed_schema_and_correlation(self):
        body = {'module_id': MODULE, 'action': 'students.read'}
        for changed in (dict(body, correlation_id='different'), dict(body, subject_id='synthetic-admin'),
                        dict(body, action='unknown'), dict(body, module_id='bad id'),
                        b'{"module_id":"one","module_id":"two","action":"students.read"}',
                        b'{"module_id":Infinity}', b'\xff'):
            self.assert_error(self.request(CHECK, profile='teacher', body=changed), 400, 'validation_error')
        self.assert_error(self.request(CHECK, profile='teacher', body=body, idempotency=False),
                          400, 'validation_error')
        self.assertEqual(self.request(CHECK, profile='teacher', body=dict(body, correlation_id=CORRELATION))[:2],
                         (200, {'allowed': True}))
        self.assertEqual(self.effects, [])

    def test_invalid_correlation_is_replaced_safely(self):
        for correlation in (None, 'not a valid ID'):
            status, body, headers = self.request(profile='teacher', correlation=correlation)
            self.assertEqual(status, 400)
            self.assertEqual(body, {'code': 'validation_error', 'correlation_id': headers['X-Correlation-ID']})
            self.assertRegex(body['correlation_id'], r'^[0-9a-f]{32}$')
        self.assertEqual(self.validator_calls, [])

    def test_validator_exception_fails_closed_and_is_not_logged_or_echoed(self):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            result = self.request(MODULE_PATH + MODULE, profile='validator-error')
        self.assert_error(result, 503, 'dependency_unavailable')
        self.assertEqual(self.effects, [])
        self.assertEqual(output.getvalue(), '')
        self.assertNotIn(demo_credential('validator-error'), repr(result))

    def test_admin_response_contains_only_contract_fields(self):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            status, body, headers = self.request(profile='admin')
        self.assertEqual(status, 200)
        self.assertEqual(set(body), {'subject_id', 'project_id', 'roles', 'module_ids'})
        self.assertEqual(body['roles'], ['admin'])
        self.assertNotIn(demo_credential('admin'), repr((body, headers)))
        self.assertEqual(output.getvalue(), '')

    def test_invalid_adapter_identity_fails_closed(self):
        for path in (ME, MODULE_PATH + MODULE):
            self.assert_error(self.request(path, profile='validator-invalid-identity'), 503, 'dependency_unavailable')
        self.assertEqual(self.effects, [])

    def test_malformed_validator_grants_never_reach_protected_handlers(self):
        for profile in self.invalid_identities:
            for path, body in ((ME, None), (MODULE_PATH + MODULE, None), (CREATE, STUDENT),
                               (CHECK, {'module_id': MODULE, 'action': 'students.read'})):
                with self.subTest(profile=profile, path=path):
                    result = self.request(path, profile=profile, body=body)
                    self.assert_error(result, 503, 'dependency_unavailable')
                    self.assertNotIn(demo_credential(profile), repr(result))
                    self.assertEqual(self.effects, [])

    def test_malformed_recipient_scope_never_reaches_protected_handler(self):
        for suffix in self.invalid_notification_scopes:
            with self.subTest(suffix=suffix):
                result = self.request(NOTIFICATION.rsplit('/', 1)[0] + '/' + suffix, profile='delegate')
                self.assert_error(result, 503, 'dependency_unavailable')
                self.assertEqual(self.effects, [])


if __name__ == '__main__':
    unittest.main()
