"""GET /healthz of Students stays quiet about a down database; every other request still logs."""
from contextlib import closing
from http.client import HTTPConnection
import json
import threading
import unittest

from services.students.http import Principal, students_server

PROJECT = 'synthetic-project'
TRACE = 'synthetic-healthz-trace'
BEARER = 'synthetic-admin-token'


class DatabaseFailure(Exception):
    """A driver error carrying a real SQLSTATE, as a genuine PostgreSQL failure would."""

    def __init__(self, sqlstate):
        super().__init__('synthetic database failure')
        self.sqlstate = sqlstate


class FailingDB:
    def __init__(self, sqlstate):
        self.sqlstate = sqlstate

    def execute(self, *_args, **_kwargs):
        raise DatabaseFailure(self.sqlstate)

    def __enter__(self):
        return self

    def __exit__(self, *_exc_info):
        return False


class Validator:
    def validate(self, credential):
        if credential != BEARER:
            return None
        return Principal('synthetic-admin', PROJECT, True, frozenset({'admin'}),
                         frozenset({'students.manage'}), frozenset())


class HealthzLoggingTests(unittest.TestCase):
    def start(self, sqlstate):
        server = students_server(('127.0.0.1', 0), lambda: FailingDB(sqlstate), Validator(), project_id=PROJECT)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def request(self, server, path, *, bearer=None):
        headers = {'X-Correlation-ID': TRACE}
        if bearer is not None:
            headers |= {'Authorization': 'Bearer ' + bearer, 'Content-Type': 'application/json',
                       'Idempotency-Key': 'synthetic-key'}
        with closing(HTTPConnection('127.0.0.1', server.server_port, timeout=10)) as connection:
            connection.request('GET', path, None, headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())

    def test_healthz_writes_no_error_line_for_a_genuine_sqlstate_failure(self):
        server = self.start('57P03')  # cannot_connect_now
        with self.assertNoLogs('services.students.http', level='ERROR'):
            status, body = self.request(server, '/healthz')
        self.assertEqual((status, body['code']), (503, 'dependency_unavailable'))

    def test_other_requests_still_log_a_genuine_sqlstate_failure(self):
        server = self.start('42501')  # insufficient_privilege, as a real grant failure would raise
        with self.assertLogs('services.students.http', level='ERROR') as logs:
            status, body = self.request(server, '/api/v1/students/modules', bearer=BEARER)
        self.assertEqual((status, body['code']), (503, 'dependency_unavailable'))
        self.assertIn('SQLSTATE 42501', logs.output[0])


if __name__ == '__main__':
    unittest.main()
