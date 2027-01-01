"""`python -m services.students` on PostgreSQL, and the SQL rights each Students operation needs."""
from http.client import HTTPConnection
from contextlib import closing
import json
import os
import threading
import unittest

from scripts.checks.postgresql import TemporaryPostgres
from services.attendance.clients import Dependencies, RestClient
from services.auth.service_token import ServiceTokenProvider
from services.students import store
from services.students.http import students_server
from tests.keystone_fixtures import (GROUP, MODULE, OTHER_MODULE, PROJECT, SECOND_TEACHER, TEACHER, service_map)
from tests.service_process import TRACE, ServiceProcessCase, free_port
from tests.test_postgresql_students import MANAGE, READ, ROSTER, principal

ROLE = 'synthetic_students_login'
SCHEMA = 'USAGE ON SCHEMA students'
ACTOR = 'EXECUTE ON FUNCTION students.bind_verified_actor(students.identifier, students.identifier)'
WRITE = {SCHEMA, ACTOR, 'SELECT ON students.mutation_receipts', 'INSERT ON students.mutation_receipts'}
READ_MODULE = {SCHEMA, 'SELECT ON students.modules'}
READ_ROSTER = {SCHEMA, 'SELECT ON students.roster_snapshots', 'SELECT ON students.roster_rows'}
LOCK_MODULE = {'SELECT ON students.modules', 'UPDATE (created_at) ON students.modules'}
# Operation -> exactly the grants its SQL needs. The test below proves both directions.
NEEDS = {
    'listModules': READ_MODULE,
    'getModule': READ_MODULE,
    'getStudent': {SCHEMA, 'SELECT ON students.students', 'SELECT ON students.enrollments'},
    'getCurrentOfficialRoster': READ_ROSTER,
    'getRosterSnapshot': READ_ROSTER,
    'createStudent': WRITE | {'SELECT ON students.students', 'INSERT ON students.students'},
    'createModule': WRITE | {'SELECT ON students.modules', 'INSERT ON students.modules'},
    'setEnrollment': WRITE | LOCK_MODULE | {
        'SELECT ON students.students', 'SELECT ON students.enrollments', 'INSERT ON students.enrollments',
        'UPDATE (state) ON students.enrollments', 'UPDATE (updated_at) ON students.enrollments'},
    'createRosterSnapshot': WRITE | LOCK_MODULE | READ_ROSTER | {
        'SELECT ON students.enrollments', 'INSERT ON students.roster_snapshots',
        'UPDATE (row_count) ON students.roster_snapshots', 'INSERT ON students.roster_rows'},
}


@unittest.skipUnless(os.getenv('CIRRUS_POSTGRES_TESTS') == '1', 'PostgreSQL opt-in: make test-postgresql')
class StudentsProcessTests(ServiceProcessCase):
    @classmethod
    def setUpClass(cls):
        cls.cluster = TemporaryPostgres()
        cls.cluster.__enter__()
        cls.addClassCleanup(cls.cluster.__exit__, None, None, None)
        from psycopg.conninfo import make_conninfo

        def dsn(user):
            # The cluster authenticates locally by trust (ignores any password), but the
            # service's own startup rules require one present in the DSN regardless.
            return make_conninfo(host=cls.cluster.env['PGHOST'], port=cls.cluster.env['PGPORT'],
                                 dbname=cls.cluster.env['PGDATABASE'], user=user,
                                 password='NOT_SET')

        cls.dsn = dsn(ROLE)
        cls.cluster.sql(f'CREATE ROLE {ROLE} LOGIN;')
        cls.snapshots = {}
        with store.postgres_connector(dsn(cls.cluster.env['PGUSER']))() as db:
            db.execute('SELECT students.bind_verified_actor(%s, %s)', ('synthetic-seed', TRACE))
            for module in (MODULE, OTHER_MODULE):
                student = {'student_id': 'student-of-' + module, 'student_name': 'Synthetic Student'}
                store.create_module(db, {'module_id': module, 'module_name': 'Synthetic Module'})
                store.create_student(db, student)
                store.set_enrollment(db, module, student['student_id'], 'enrolled')
                cls.snapshots[module] = store.import_snapshot(db, module, {
                    'source_id': 'synthetic-source', 'expected_roster_version': 0, 'students': [student]},
                    'synthetic-seed', TRACE)

    def grant(self, grants):
        """Give the login exactly these rights."""
        self.cluster.sql(f'DROP OWNED BY {ROLE};' + ''.join(f'GRANT {right} TO {ROLE};' for right in sorted(grants)))

    def setUp(self):
        super().setUp()
        self.grant(READ_MODULE | READ_ROSTER | NEEDS['getStudent'])      # what teachers and services can reach
        self.port = free_port()
        self.settings = {
            **self.settings, 'CIRRUS_STUDENTS_BIND_HOST': '127.0.0.1', 'CIRRUS_STUDENTS_PORT': str(self.port),
            'CIRRUS_STUDENTS_PROJECT_ID': PROJECT, 'CIRRUS_STUDENTS_DSN_FILE': self.private('dsn', self.dsn)}

    def students(self, path, bearer, method='GET', body=None):
        return self.request(self.port, '/api/v1/students' + path, bearer, method, body)

    def test_a_teacher_reads_their_module_and_no_other(self):
        process = self.start('services.students', self.settings, self.port)
        self.assertEqual(self.request(self.port, '/healthz'), (200, {'status': 'ok'}))
        self.assertEqual(self.request(self.port, '/healthz', method='POST', bearer='synthetic', body={})[0], 404)
        bearer = self.keystone.login()
        self.assertEqual(self.students('/modules', bearer),
                         (200, {'items': [{'module_id': MODULE, 'module_name': 'Synthetic Module'}]}))
        status, roster = self.students(f'/modules/{MODULE}/rosters/current', bearer)
        self.assertEqual((status, roster['snapshot_id'], roster['official']), (200, self.snapshots[MODULE], True))
        self.assertEqual(self.students('/rosters/' + self.snapshots[MODULE], bearer)[0], 200)
        self.assertEqual(self.students('/students/student-of-' + MODULE, bearer)[0], 200)
        # The other module exists and has a roster, so each refusal is about the rights.
        self.assertEqual(self.students('/modules/' + OTHER_MODULE, bearer)[0], 403)
        self.assertEqual(self.students(f'/modules/{OTHER_MODULE}/rosters/current', bearer)[0], 403)
        self.assertEqual(self.students('/rosters/' + self.snapshots[OTHER_MODULE], bearer)[0], 404)
        self.assertEqual(self.students('/students/student-of-' + OTHER_MODULE, bearer)[0], 404)
        self.assertEqual(self.students('/modules', bearer, 'POST',
                                       {'module_id': 'synthetic-new', 'module_name': 'New'})[0], 403)
        self.keystone.add_user(SECOND_TEACHER, roles=['teacher'])
        self.assertEqual(self.students('/modules/' + MODULE, self.keystone.login(SECOND_TEACHER))[0], 403)
        self.assertEqual(self.students('/modules', 'synthetic-unknown-bearer')[0], 401)
        self.keystone.memberships[TEACHER] = set()
        self.assertEqual(self.students('/modules/' + MODULE, bearer)[0], 403)
        self.keystone.memberships[TEACHER] = {GROUP}
        self.stop_keystone()
        self.assertEqual(self.students('/modules', bearer),
                         (503, {'code': 'dependency_unavailable', 'correlation_id': TRACE}))
        self.assertEqual(self.request(self.port, '/healthz')[0], 200)
        self.assertEqual(process.terminate(), 0)
        output = process.output()
        self.assertIn('Keystone token validation failed: no response', output)
        self.assert_no_secret(output, self.dsn, ROLE)

    def test_variables_libpq_does_not_read_do_not_stop_the_start(self):
        image = {'PGDATA': '/var/lib/postgresql/18/docker', 'PG_MAJOR': '18', 'PG_VERSION': '18.0-1.synthetic'}
        process = self.start('services.students', {**self.settings, **image}, self.port)
        self.assertEqual(self.request(self.port, '/healthz'), (200, {'status': 'ok'}))
        self.assertEqual(process.terminate(), 0)

    def test_attendance_reads_the_roster_with_its_service_identity(self):
        self.start('services.students', self.settings, self.port)
        provider = ServiceTokenProvider(self.keystone.attendance_service, project_id=PROJECT,
                                        cafile=self.settings['CIRRUS_KEYSTONE_CA_FILE'])
        client = RestClient(f'http://127.0.0.1:{self.port}/api/v1/students', provider, synthetic_http=True)
        attendance = Dependencies(client, None)
        roster = attendance.current_roster(MODULE, TRACE)
        self.assertEqual((roster['snapshot_id'], roster['module_id']), (self.snapshots[MODULE], MODULE))
        # The service holds one read right on one module, and nothing else.
        bearer = provider()
        for path, expected in ((f'/modules/{MODULE}/rosters/current', 200), ('/rosters/' + self.snapshots[MODULE], 200),
                               (f'/modules/{OTHER_MODULE}/rosters/current', 403), ('/modules/' + MODULE, 403),
                               ('/modules', 403), ('/students/student-of-' + MODULE, 403)):
            with self.subTest(path=path):
                self.assertEqual(self.students(path, bearer)[0], expected)
        # Recognition is a reviewed service too, but the map gives it nothing here.
        self.assertEqual(self.students(f'/modules/{MODULE}/rosters/current',
                                       self.keystone.service_token('synthetic-recognition-service'))[0], 403)

    def test_a_service_identity_missing_from_the_map_is_refused(self):
        services = service_map()
        del services['synthetic-attendance-service']
        self.settings['CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE'] = self.private('services.json', services)
        self.start('services.students', self.settings, self.port)
        self.assertEqual(self.students(f'/modules/{MODULE}/rosters/current',
                                       self.keystone.service_token('synthetic-attendance-service'))[0], 403)

    def test_each_operation_needs_exactly_these_grants(self):
        """With its grants an operation works; without any single one of them it answers 503.

        The administrator is a stand-in that holds every right at once: a real cirrus-admin has no
        students.read (tests/test_postgresql_roster_admin.py).
        """
        class Administrator:
            def validate(self, _credential):
                return principal('synthetic-admin', 'admin', [(MODULE, right) for right in (READ, ROSTER, MANAGE)],
                                 project_permissions=[MANAGE])

        server = students_server(('127.0.0.1', 0), store.postgres_connector(self.dsn), Administrator(),
                                 project_id=PROJECT)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        student, numbers = 'student-of-' + MODULE, iter(range(1, 1000))
        version = [1]

        def call(operation):
            number = next(numbers)
            method, path, body = {
                'listModules': ('GET', '/modules', None),
                'getModule': ('GET', '/modules/' + MODULE, None),
                'getStudent': ('GET', '/students/' + student, None),
                'getCurrentOfficialRoster': ('GET', f'/modules/{MODULE}/rosters/current', None),
                'getRosterSnapshot': ('GET', '/rosters/' + self.snapshots[MODULE], None),
                'createStudent': ('POST', '/students', {'student_id': f'new-{number}', 'student_name': 'New'}),
                'createModule': ('POST', '/modules', {'module_id': f'new-{number}', 'module_name': 'New'}),
                'setEnrollment': ('PUT', f'/modules/{MODULE}/enrollments/{student}', {'state': 'enrolled'}),
                'createRosterSnapshot': ('POST', f'/modules/{MODULE}/rosters', {
                    'source_id': 'synthetic-source', 'expected_roster_version': version[0],
                    'students': [{'student_id': student, 'student_name': 'Synthetic Student'}]}),
            }[operation]
            headers = {'Authorization': 'Bearer synthetic', 'X-Correlation-ID': TRACE,
                       'Idempotency-Key': f'key-{number}', 'Content-Type': 'application/json'}
            with closing(HTTPConnection('127.0.0.1', server.server_port, timeout=30)) as connection:
                connection.request(method, '/api/v1/students' + path, None if body is None else json.dumps(body), headers)
                return connection.getresponse().status

        for operation, grants in NEEDS.items():
            self.grant(grants)
            with self.subTest(operation=operation):
                self.assertIn(call(operation), (200, 201))
                version[0] += operation == 'createRosterSnapshot'
            for right in sorted(grants):
                self.grant(grants - {right})
                with self.subTest(operation=operation, without=right), \
                        self.assertLogs('services.students.http', level='ERROR') as logs:
                    self.assertEqual(call(operation), 503)
                    self.assertIn('SQLSTATE 42501', logs.output[0])


if __name__ == '__main__':
    unittest.main()
