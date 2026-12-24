"""A failed Keystone call gives the client 503 and the operator one line without any secret."""
from contextlib import closing
from datetime import datetime, timezone
import http.client
import io
import json
import logging
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error

from services.attendance import http as attendance_http
from services.attendance.clients import Dependencies, RestClient
from services.auth import keystone as subject
from services.auth.http import auth_server, single_module
from services.auth.service_token import ServiceTokenProvider
from services.recognition.api import recognition_server
from services.recognition.bindings import AttendanceBindings
from services.students.http import students_server
from tests.keystone_fixtures import GROUP, MODULE, PROJECT, TEACHER, FakeKeystone, Reply, build

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
TRACE = 'synthetic-log-trace'
DETAIL = 'synthetic-keystone-detail'
GROUPS, ROLES = f'/users/{TEACHER}/groups', f'/projects/{PROJECT}/groups/{GROUP}/roles'
PHOTOS = '/api/v1/attendance/sessions/synthetic-session/photos'
# One request per place that turns a Keystone failure into 503.
REQUESTS = {
    'auth': ('GET', '/api/v1/auth/me'),
    'students': ('GET', '/api/v1/students/modules'),
    'recognition': ('GET', '/api/v1/recognition/jobs?session_id=synthetic-session&photo_id=synthetic-photo'),
    'attendance': ('GET', '/api/v1/attendance/sessions/synthetic-session'),
    'upload': ('POST', PHOTOS),
}


def unreachable(*_args):
    raise AssertionError('the dependency must not be used')


class FailureLogTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.keystone = FakeKeystone(start=START)
        self.bearer = self.keystone.login()
        # Everything any logger writes, formatted as an operator would read it, traceback included.
        self.output = io.StringIO()
        handler = logging.StreamHandler(self.output)
        root = logging.getLogger()
        level = root.level
        root.setLevel(logging.DEBUG)
        root.addHandler(handler)
        self.addCleanup(root.removeHandler, handler)
        self.addCleanup(root.setLevel, level)

    def provider(self, credential):
        return ServiceTokenProvider(credential, cafile='synthetic-ca', project_id=PROJECT,
                                    opener=self.keystone, clock=self.keystone.clock)

    def start(self, service, *, bindings=None, dependencies=None, connect=unreachable):
        address = ('127.0.0.1', 0)
        factory = {'auth': subject.auth_validator, 'students': subject.students_validator,
                   'recognition': subject.recognition_validator}.get(service, subject.live_attendance_validator)
        validator = build(factory, self.folder, self.keystone)
        if service == 'auth':
            server = auth_server(address, validator, single_module(PROJECT, MODULE))
        elif service == 'students':
            server = students_server(address, connect, validator, project_id=PROJECT)
        elif service == 'recognition':
            server = recognition_server(address, token_validator=validator, repository=None,
                                        bindings=bindings, project_id=PROJECT)
        else:
            server = attendance_http.attendance_server(address, connect, validator, dependencies, project_id=PROJECT)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def call(self, port, method, path, body=None):
        headers = {'Authorization': 'Bearer ' + self.bearer, 'X-Correlation-ID': TRACE,
                   'Idempotency-Key': 'synthetic-key', 'Content-Type': 'application/json'}
        with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=10)) as connection:
            connection.request(method, path, None if body is None else json.dumps(body), headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())

    def lines(self):
        text = self.output.getvalue()
        self.output.seek(0)
        self.output.truncate()
        return text.splitlines()

    def assert_unavailable(self, answer):
        self.assertEqual(answer, (503, {'code': 'dependency_unavailable', 'correlation_id': TRACE}))

    def test_each_service_writes_one_line_and_still_answers_503(self):
        def refuse(target, outcome):
            return lambda method, path: outcome if (method, path) == target else None

        def reply(status):
            return Reply(status, {'error': {'message': DETAIL + self.bearer}}, {'X-Debug': DETAIL})

        login, check = ('POST', '/auth/tokens'), ('GET', '/auth/tokens')
        cases = (
            (login, reply(401), 'service login failed: HTTP 401'),
            (login, TimeoutError(DETAIL), 'service login failed: timeout'),
            (check, reply(500), 'token validation failed: HTTP 500'),
            (check, Reply(200, b'{' + DETAIL.encode()), 'token validation failed: HTTP 200'),
            (check, Reply(200, b' ' * (1024 * 1024 + 1)), 'token validation failed: HTTP 200'),
            (check, urllib.error.URLError(TimeoutError(DETAIL)), 'token validation failed: timeout'),
            (check, urllib.error.URLError(ConnectionRefusedError(DETAIL)), 'token validation failed: no response'),
            (('GET', GROUPS), reply(403), 'group lookup failed: HTTP 403'),
            (('GET', GROUPS), Reply(200, {'groups': [{'id': DETAIL + '/'}], 'links': {}}),
             'group lookup failed: HTTP 200'),
            (('GET', ROLES), reply(403), 'role lookup failed: HTTP 403'),
            (('GET', ROLES), Reply(200, {'roles': [{'id': 'a'}], 'links': {}}), 'role lookup failed: HTTP 200'),
            (('GET', ROLES), TimeoutError(DETAIL), 'role lookup failed: timeout'),
        )
        for service, (method, path) in REQUESTS.items():
            for target, outcome, expected in cases:
                self.keystone.fault = None
                port = self.start(service)
                self.keystone.fault = refuse(target, outcome)
                with self.subTest(service=service, expected=expected):
                    self.assert_unavailable(self.call(port, method, path))
                    # The whole output, so no token, ID, URL, body or second line can be in it.
                    self.assertEqual(self.lines(), ['Keystone ' + expected])

    def test_an_outbound_login_failure_is_logged_by_the_calling_service(self):
        with patch('services.recognition.bindings.ssl.create_default_context'):
            bindings = AttendanceBindings('https://attendance.example/api/v1/attendance', cafile='synthetic-ca',
                                          bearer_source=self.provider(self.keystone.recognition_service))
        students = RestClient('https://students.example/api/v1/students',
                              self.provider(self.keystone.attendance_service))
        recognition = self.start('recognition', bindings=bindings)
        attendance = self.start('attendance', dependencies=Dependencies(students, students),
                                connect=lambda: closing(io.StringIO()))
        # Attendance reads the roster while it creates a session; only that call matters here.
        create = patch('services.attendance.runtime_store.execute',
                       lambda _db, _operation, _params, _body, _identity, _project, _key, trace, dependencies:
                       dependencies.current_roster(MODULE, trace))
        session = {'module_id': MODULE, 'snapshot_id': 'synthetic-roster', 'roster_version': 1}
        for port, request in ((recognition, REQUESTS['recognition']),
                              (attendance, ('POST', '/api/v1/attendance/sessions', session))):
            for outcome, expected in ((Reply(401, {'detail': DETAIL}), 'HTTP 401'), (TimeoutError(DETAIL), 'timeout')):
                self.keystone.fault = lambda method, _path, outcome=outcome: self.refuse_worker(method, outcome)
                with self.subTest(request=request[1], expected=expected), create:
                    self.assert_unavailable(self.call(port, *request))
                    self.assertEqual(self.lines(), ['Keystone service login failed: ' + expected])

    def refuse_worker(self, method, outcome):
        """Refuse the calling service's login, but let the validation service log in."""
        if method != 'POST':
            return None
        sent = json.loads(self.keystone.requests[-1][3])['auth']['identity']['application_credential']['id']
        return None if sent == self.keystone.validation['application_credential_id'] else outcome

    def test_callers_waiting_for_one_renewal_report_its_reason(self):
        gate, entered = threading.Event(), threading.Event()

        def fault(*_args):
            entered.set()
            gate.wait(5)
            return Reply(503)

        self.keystone.fault = fault
        provider, seen = self.provider(self.keystone.attendance_service), []

        def run():
            try:
                provider()
            except subject.IdentityUnavailable as error:
                seen.append((error.operation, error.outcome))

        first = threading.Thread(target=run)
        first.start()
        self.assertTrue(entered.wait(5))
        others = [threading.Thread(target=run) for _ in range(4)]
        for thread in others:
            thread.start()
        gate.set()
        for thread in (first, *others):
            thread.join(10)
        self.assertEqual(seen, [('service login', 'HTTP 503')] * 5)

    def test_a_refused_caller_is_not_a_failure(self):
        for service in ('auth', 'students', 'recognition', 'attendance'):
            port = self.start(service)
            with self.subTest(service=service):
                bearer, self.bearer = self.bearer, 'synthetic-unknown-bearer'
                self.assertEqual(self.call(port, *REQUESTS[service])[0], 401)
                self.bearer = bearer
                self.assertEqual(self.lines(), [])

    def test_no_secret_reaches_the_log(self):
        """Fail each call in turn for each service, then search for every value CIRRUS sent or received."""
        hidden = {TEACHER, PROJECT, GROUP, DETAIL, '/v3', 'https://', 'identity.example', 'Bearer', TRACE}
        for application in self.keystone.applications:
            hidden |= {application, self.keystone.applications[application][0]}
        text = ''
        for service, request in REQUESTS.items():
            for failing in (('POST', '/auth/tokens'), ('GET', '/auth/tokens'), ('GET', GROUPS), ('GET', ROLES)):
                port = self.start(service)
                self.keystone.fault = lambda *call, failing=failing: (
                    Reply(500, {'detail': DETAIL + self.bearer}) if call == failing else None)
                self.assert_unavailable(self.call(port, *request))
                self.keystone.fault = None
                text += '\n'.join(self.lines()) + '\n'
        self.assertEqual(len(text.splitlines()), len(REQUESTS) * 4)
        for value in hidden | set(self.keystone.tokens):
            self.assertNotIn(value, text)

    def test_other_errors_are_left_to_the_service(self):
        logger = logging.getLogger('services.synthetic')
        self.assertFalse(subject.log_identity_failure(logger, RuntimeError(DETAIL)))
        self.assertEqual(self.lines(), [])


if __name__ == '__main__':
    unittest.main()
