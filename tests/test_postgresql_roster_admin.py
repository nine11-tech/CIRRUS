"""The frozen roster, loaded by a verified cirrus-admin into the real Students process.

Real: `python -m services.students`, its Keystone validator over TLS, PostgreSQL and the deployed
login students_api with the grants of database/roles/students_api.sql. Synthetic: Keystone itself.
"""
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import sys
import unittest

from scripts.checks.postgresql import TemporaryPostgres
from tests.keystone_fixtures import (ADMIN_GROUP, ADMINISTRATOR, GROUP, MODULE, OTHER_MODULE, PROJECT, Reply)
from tests.service_process import ServiceProcessCase, free_port

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'database'))
import roles  # noqa: E402

LOGIN = 'students_api'
KEY = 'synthetic-login-key-0123'
FROZEN = json.loads((ROOT / 'tests/fixtures/attendance/official-roster.json').read_text(encoding='utf-8'))
ORDER = ['SYN-003', 'SYN-001', 'SYN-006', 'SYN-002', 'SYN-005', 'SYN-004']
CURRENT = f'/modules/{MODULE}/rosters/current'


@unittest.skipUnless(os.getenv('CIRRUS_POSTGRES_TESTS') == '1', 'PostgreSQL opt-in: make test-postgresql')
class RosterAdministratorProcessTests(ServiceProcessCase):
    def setUp(self):
        super().setUp()
        from psycopg.conninfo import make_conninfo
        self.cluster = TemporaryPostgres()
        self.cluster.__enter__()
        self.addCleanup(self.cluster.__exit__, None, None, None)
        env = self.cluster.env
        self.cluster.sql(roles.role_sql(env['PGDATABASE'], LOGIN, roles.catalogue()[LOGIN],
                                        roles.scram_verifier(KEY)))
        self.port = free_port()
        self.settings = {
            **self.settings, 'CIRRUS_STUDENTS_BIND_HOST': '127.0.0.1', 'CIRRUS_STUDENTS_PORT': str(self.port),
            'CIRRUS_STUDENTS_PROJECT_ID': PROJECT, 'CIRRUS_STUDENTS_DSN_FILE': self.private('dsn', make_conninfo(
                host=env['PGHOST'], port=env['PGPORT'], dbname=env['PGDATABASE'], user=LOGIN, password=KEY))}
        self.keystone.add_administrator()
        self.process = self.start('services.students', self.settings, self.port)

    def call(self, method, path, bearer, body=None, key='synthetic-key'):
        headers = {'Authorization': 'Bearer ' + bearer, 'X-Correlation-ID': 'synthetic-roster-load',
                   'Idempotency-Key': key, 'Content-Type': 'application/json'}
        with closing(HTTPConnection('127.0.0.1', self.port, timeout=30)) as connection:
            connection.request(method, '/api/v1/students' + path, None if body is None else json.dumps(body), headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())

    def writes(self):
        """The same calls, keys and order as an import of the frozen roster."""
        yield 'POST', '/modules', {'module_id': MODULE, 'module_name': 'Synthetic Module'}, 'module', 201
        for row in FROZEN['students']:
            name = row['student_id']
            yield 'POST', '/students', row, 'student-' + name, 201
            yield 'PUT', f'/modules/{MODULE}/enrollments/{name}', {'state': 'enrolled'}, 'enroll-' + name, 200
        yield 'POST', f'/modules/{MODULE}/rosters', {
            'source_id': 'synthetic-administration', 'expected_roster_version': 0,
            'students': FROZEN['students']}, 'publish', 201

    def load(self, bearer):
        for method, path, body, key, expected in self.writes():
            status, answer = self.call(method, path, bearer, body, key)
            self.assertEqual(status, expected, (method, path, answer))
        return answer

    def test_the_frozen_roster_loads_once_in_the_exact_order(self):
        bearer = self.keystone.login(ADMINISTRATOR)
        self.assertEqual(self.call('GET', CURRENT, bearer)[0], 404)       # allowed, and nothing there yet
        published = self.load(bearer)
        status, current = self.call('GET', CURRENT, bearer)
        self.assertEqual((status, current['roster_version'], current['official'], current['current']),
                         (200, 1, True, True))
        self.assertEqual([row['student_id'] for row in current['students']], ORDER)
        self.assertEqual(current['students'], FROZEN['students'])
        # A second import answers from its receipts: same snapshot, still version 1.
        self.assertEqual(self.load(bearer), published)
        self.assertEqual(self.call('GET', CURRENT, bearer), (200, current))
        self.assertEqual(self.cluster.sql('SELECT count(*), min(captured_by) FROM students.roster_snapshots;').strip(),
                         f'1|{ADMINISTRATOR}')
        # The teacher of the module reads the same roster, and still cannot write.
        teacher = self.keystone.login()
        self.assertEqual(self.call('GET', CURRENT, teacher), (200, current))
        for method, path, body, key, _expected in self.writes():
            self.assertEqual(self.call(method, path, teacher, body, 'teacher-' + key)[0], 403, path)
        # No right the import does not need: directory reads stay closed.
        self.assertEqual(self.call('GET', '/modules/' + MODULE, bearer)[0], 403)
        self.assertEqual(self.call('GET', '/students/SYN-003', bearer)[0], 403)
        self.assertEqual(self.call('GET', '/modules', bearer), (200, {'items': []}))
        self.assertEqual(self.process.terminate(), 0)
        self.assert_no_secret(self.process.output(), KEY, bearer)

    def test_refusals_write_nothing(self):
        user = ADMINISTRATOR
        self.keystone.group_roles['other-project', ADMIN_GROUP] = ['cirrus-admin']
        self.keystone.add_user('synthetic-direct', roles=['cirrus-admin'])                 # role without a group
        self.keystone.add_user('synthetic-openstack-admin', roles=['admin'], groups=[ADMIN_GROUP])
        trust = self.keystone.token(user, roles=('cirrus-admin',))
        self.keystone.tokens[trust].trust = {'id': 'synthetic-trust', 'impersonation': True}
        self.keystone.memberships['synthetic-both'] = {GROUP, ADMIN_GROUP}
        refused = {
            'OpenStack admin': self.keystone.login('synthetic-openstack-admin'),
            'direct role': self.keystone.login('synthetic-direct'),
            'with teacher': self.keystone.token('synthetic-both', roles=('cirrus-admin', 'teacher')),
            'with admin': self.keystone.token(user, roles=('cirrus-admin', 'admin')),
            'other project': self.keystone.token(user, project='other-project', roles=('cirrus-admin',)),
            'trust': trust,
            'application credential': self.keystone.token(user, roles=('cirrus-admin',),
                                                          methods=('application_credential',)),
        }
        for label, bearer in refused.items():
            for method, path, body, key, _expected in self.writes():
                with self.subTest(label=label, path=path):
                    self.assertEqual(self.call(method, path, bearer, body, key)[0], 403)
            with self.subTest(label=label, path=CURRENT):
                self.assertEqual(self.call('GET', CURRENT, bearer)[0], 403)
        # A verified administrator is refused on a module that is not in the reviewed file.
        bearer = self.keystone.login(user)
        self.assertEqual(self.call('POST', '/modules/synthetic-unknown/rosters', bearer, {
            'source_id': 'synthetic', 'expected_roster_version': 0, 'students': FROZEN['students']})[0], 403)
        self.assertEqual(self.call('PUT', '/modules/synthetic-unknown/enrollments/SYN-003', bearer,
                                   {'state': 'enrolled'})[0], 403)
        self.assertEqual(self.call('GET', '/modules/synthetic-unknown/rosters/current', bearer)[0], 403)
        self.assertEqual(self.cluster.sql('SELECT (SELECT count(*) FROM students.modules) '
                                          '+ (SELECT count(*) FROM students.students);').strip(), '0')

    def test_removal_and_keystone_failure_stop_the_next_request(self):
        bearer = self.keystone.login(ADMINISTRATOR)
        body = {'module_id': MODULE, 'module_name': 'Synthetic Module'}
        self.assertEqual(self.call('POST', '/modules', bearer, body)[0], 201)
        other = {'module_id': OTHER_MODULE, 'module_name': 'Synthetic Module'}
        self.keystone.memberships[ADMINISTRATOR] = set()
        self.assertEqual(self.call('POST', '/modules', bearer, other, 'other')[0], 403)
        # The replay of a request that worked is refused too: rights come before receipts.
        self.assertEqual(self.call('POST', '/modules', bearer, body)[0], 403)
        self.keystone.memberships[ADMINISTRATOR] = {ADMIN_GROUP}
        self.keystone.fault = lambda _method, path: Reply(500) if path.endswith('/groups') else None
        self.assertEqual(self.call('POST', '/modules', bearer, other, 'other')[0], 503)
        self.keystone.fault = None
        self.stop_keystone()
        self.assertEqual(self.call('POST', '/modules', bearer, other, 'other')[0], 503)
        self.assertEqual(self.cluster.sql('SELECT module_id FROM students.modules;').strip(), MODULE)


if __name__ == '__main__':
    unittest.main()
