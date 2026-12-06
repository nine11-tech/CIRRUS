"""S02-05 acceptance over HTTP and the disposable PostgreSQL harness."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from http.client import HTTPConnection
import json
import os
import threading
import time
import unittest

from scripts.checks.postgresql import TemporaryPostgres
from services.students import store
from services.students.http import Principal, students_server
from services.students.store import postgres_connector

PROJECT = 'synthetic-project'
TRACE = 'synthetic-students-trace'
READ = 'students.read'
ROSTER = 'students.roster.read'
MANAGE = 'students.manage'
MODULES = ('synthetic-module-a', 'synthetic-module-b')
API_MODULES = '/modules'
API_STUDENTS = '/students'
API_ROSTERS = '/rosters'


def principal(subject, role, permissions=(), project=PROJECT, human=True, project_permissions=()):
    return Principal(subject, project, human, frozenset({role}), frozenset(project_permissions),
                     frozenset(permissions))


class Validator:
    def __init__(self, modules):
        a, b = modules
        admin = principal('synthetic-admin', 'admin',
                          [(module, grant) for module in (a, b) for grant in (READ, ROSTER, MANAGE)],
                          project_permissions=[MANAGE])
        self.identities = {
            'admin': admin,
            'teacher': principal('synthetic-teacher', 'teacher', [(a, READ), (a, ROSTER)]),
            'student': principal('synthetic-student', 'student', [(a, MANAGE), (a, ROSTER)]),
            'other-project': replace(admin, project_id='synthetic-foreign-project'),
            'no-project-grant': replace(admin, project_permissions=frozenset()),
            'service-admin': replace(admin, human=False),
            'invalid': replace(admin, human='false'),
            'admin-missing-module': replace(admin, module_grants=frozenset({('synthetic-unknown', MANAGE)})),
        }

    def validate(self, credential):
        if credential == 'validator-failure':
            raise RuntimeError('synthetic-private-dependency-detail')
        return self.identities.get(credential)


@unittest.skipUnless(os.environ.get('CIRRUS_POSTGRES_TESTS') == '1',
                     'PostgreSQL integration opt-in: make test-postgresql (own temporary cluster)')
class StudentsHTTPFixture(unittest.TestCase):
    validator_type = Validator

    @classmethod
    def setUpClass(cls):
        cls.cluster = TemporaryPostgres()
        cls.cluster.__enter__()
        cls.addClassCleanup(cls.cluster.__exit__, None, None, None)
        from psycopg.conninfo import make_conninfo

        options = {name: cls.cluster.env[pg] for name, pg in (
            ('host', 'PGHOST'), ('port', 'PGPORT'), ('user', 'PGUSER'), ('dbname', 'PGDATABASE'),
        )}
        cls.connect = staticmethod(postgres_connector(make_conninfo(**options)))

    def setUp(self):
        suffix = self._testMethodName.removeprefix('test_')
        self.modules = tuple(f'{module}-{suffix}' for module in MODULES)
        self.students = [{'student_id': f'SYN-{number}-{suffix}', 'student_name': f"Synthetic O'Example {number}"}
                         for number in (2, 1)]
        self.module_path = f'{API_MODULES}/{self.modules[0]}'
        self.import_path = self.module_path + '/rosters'
        self.source = 'synthetic-official-source'
        self.validator = self.validator_type(self.modules)
        self.database_calls = 0

        def request_connection():
            self.database_calls += 1
            return self.connect()

        self.server = students_server(('127.0.0.1', 0), request_connection, self.validator, project_id=PROJECT)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, *, actor='admin', body=None, key='synthetic-idem', trace=TRACE, extra=None):
        headers = {'X-Correlation-ID': trace, **(extra or {})}
        if actor is not None:
            headers['Authorization'] = f'Bearer {actor}'
        if key is not None:
            headers['Idempotency-Key'] = key
        if body is not None:
            headers['Content-Type'] = 'application/json'
            if not isinstance(body, bytes):
                body = json.dumps(body)
        with closing(HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)) as connection:
            connection.request(method, '/api/v1/students' + path, body, headers)
            response = connection.getresponse()
            self.assertEqual(response.getheader('X-Correlation-ID'), trace)
            self.assertEqual(response.getheader('Cache-Control'), 'no-store')
            return response.status, json.loads(response.read())

    def error(self, result, status, code):
        self.assertEqual(result, (status, {'code': code, 'correlation_id': TRACE}))

    def prepare(self, *, enroll=True):
        for student in self.students:
            self.assertEqual(self.request('POST', API_STUDENTS, body=student, key=student['student_id']),
                             (201, student))
        for module in self.modules:
            body = {'module_id': module, 'module_name': 'Synthetic Module'}
            self.assertEqual(self.request('POST', API_MODULES, body=body, key=module), (201, body))
        if enroll:
            for student in self.students:
                self.assertEqual(self.enroll(student['student_id']), (200, {'state': 'enrolled'}))

    def enroll(self, student_id, state='enrolled', key='synthetic-enrollment'):
        return self.request('PUT', f'{self.module_path}/enrollments/{student_id}', body={'state': state}, key=key)

    def roster(self, **changes):
        return {'source_id': self.source, 'expected_roster_version': 0, 'students': self.students, **changes}

    def counts(self):
        with self.connect() as db:
            return db.execute(
                'SELECT (SELECT count(*) FROM students.students) AS students, '
                '(SELECT count(*) FROM students.modules) AS modules, '
                '(SELECT count(*) FROM students.enrollments) AS enrollments, '
                '(SELECT count(*) FROM students.roster_snapshots) AS snapshots, '
                '(SELECT count(*) FROM students.roster_rows) AS rows, '
                '(SELECT count(*) FROM students.mutation_receipts) AS receipts',
            ).fetchone()


class StudentsHTTPTests(StudentsHTTPFixture):
    def test_records(self):
        self.prepare()
        student = self.students[0]
        self.error(self.request('POST', API_STUDENTS, body=student, key='different-key'), 409, 'conflict')
        self.error(self.request('POST', API_STUDENTS, body=dict(student, student_id='bad id')),
                   400, 'validation_error')
        self.error(self.request('POST', API_STUDENTS, body=dict(student, student_name='x\u0000y')),
                   400, 'validation_error')
        self.error(self.request('POST', API_MODULES, body={'module_id': 'Bad Module', 'module_name': 'Synthetic'}),
                   400, 'validation_error')
        request = f"{API_STUDENTS}/{student['student_id']}"
        self.assertEqual(self.request('GET', request, actor='teacher'), (200, student))
        status, visible = self.request('GET', API_MODULES, actor='teacher')
        self.assertEqual((status, visible), (200, {'items': [
            {'module_id': self.modules[0], 'module_name': 'Synthetic Module'},
        ]}))
        self.assertEqual(self.request('GET', self.module_path, actor='teacher')[0], 200)
        self.error(self.enroll('synthetic-missing-student'), 404, 'not_found')
        self.error(self.enroll(student['student_id'], 'unsupported-state'), 400, 'validation_error')
        self.error(self.request('PUT', f"/modules/synthetic-unknown/enrollments/{student['student_id']}",
                                actor='admin-missing-module', body={'state': 'enrolled'}), 404, 'not_found')
        before = self.counts()
        self.assertEqual(self.enroll(student['student_id'], key='synthetic-same-state')[0], 200)
        self.assertEqual(self.counts()['enrollments'], before['enrollments'])
        self.assertEqual(self.enroll(student['student_id'], state='withdrawn', key='synthetic-withdraw')[0], 200)
        self.assertEqual(self.enroll(student['student_id']), (200, {'state': 'enrolled'}))
        self.error(self.request('GET', request, actor='teacher'), 404, 'not_found')

    def test_audit_actor(self):
        self.prepare()
        student_id = self.students[0]['student_id']
        trace = 'synthetic-audit-trace'
        status, payload = self.request(
            'PUT', f'{self.module_path}/enrollments/{student_id}',
            body={'state': 'withdrawn'}, key='synthetic-audit-withdrawal', trace=trace,
        )
        self.assertEqual((status, payload), (200, {'state': 'withdrawn'}))
        with self.connect() as db:
            row = db.execute(
                'SELECT actor_id, correlation_id, module_id, resource_id, before_state, after_state '
                'FROM students.sensitive_audit WHERE action = %s AND correlation_id = %s',
                ('enrollment_update', trace),
            ).fetchone()
        self.assertEqual(row, {
            'actor_id': 'synthetic-admin', 'correlation_id': trace,
            'module_id': self.modules[0], 'resource_id': student_id,
            'before_state': 'enrolled', 'after_state': 'withdrawn',
        })

    def test_snapshot(self):
        self.prepare()
        self.error(self.request('GET', self.import_path + '/current', actor='teacher'), 404, 'not_found')
        status, snapshot = self.request('POST', self.import_path, body=self.roster())
        self.assertEqual(status, 201)
        self.assertEqual(snapshot['students'], self.students)
        self.assertEqual((snapshot['source_id'], snapshot['module_id'], snapshot['roster_version']),
                         (self.source, self.modules[0], 1))
        with self.connect() as db:
            stored = db.execute(
                'SELECT captured_by, correlation_id, row_count FROM students.roster_snapshots WHERE snapshot_id = %s',
                (snapshot['snapshot_id'],),
            ).fetchone()
        self.assertEqual(stored, {'captured_by': 'synthetic-admin', 'correlation_id': TRACE, 'row_count': 2})
        historical = API_ROSTERS + '/' + snapshot['snapshot_id']
        self.assertEqual(self.request('GET', historical, actor='teacher'), (200, snapshot))
        self.assertEqual(self.request('GET', self.import_path + '/current', actor='teacher'),
                         (200, dict(snapshot, official=True, current=True)))
        second = self.roster(expected_roster_version=1, students=list(reversed(self.students)))
        status, second_snapshot = self.request('POST', self.import_path, body=second, key='synthetic-next')
        self.assertEqual((status, second_snapshot['roster_version']), (201, 2))
        self.assertEqual(self.request('POST', self.import_path, body=self.roster(), trace='synthetic-retry'),
                         (201, snapshot))
        self.assertEqual(self.request('GET', self.import_path + '/current', actor='teacher'),
                         (200, dict(second_snapshot, official=True, current=True)))
        self.assertEqual(self.request('GET', historical, actor='teacher'), (200, snapshot))
        self.error(self.request('POST', self.import_path, body=second), 409, 'conflict')
        self.error(self.request('POST', self.import_path, body=self.roster(), key='new-key'),
                   412, 'precondition_failed')
        self.error(self.request('GET', API_ROSTERS + '/synthetic-missing', actor='teacher'), 404, 'not_found')
        self.assertEqual(self.enroll(self.students[0]['student_id'], 'withdrawn', key='withdraw-after-import')[0], 200)
        self.assertEqual(self.request('GET', historical, actor='teacher'), (200, snapshot))

    def test_bad_import(self):
        self.prepare(enroll=False)
        self.enroll(self.students[0]['student_id'])
        before = self.counts()
        for body, status in (
            (self.roster(), 422),
            (self.roster(students=[self.students[0], dict(self.students[0], student_name='Synthetic Duplicate')]), 422),
            (self.roster(students=[]), 400),
            (self.roster(students=[{'student_id': self.students[0]['student_id']}]), 400),
            (self.roster(students=[{'student_id': 1, 'student_name': 'Synthetic Name'}]), 400),
            (self.roster(expected_roster_version=True), 400),
            (self.roster(expected_roster_version=0.0), 400),
            (self.roster(correlation_id='synthetic-different'), 400),
            (self.roster(source_id='wrong source'), 400),
            ({'expected_roster_version': 0, 'students': self.students}, 400),
            (b'{"source_id":"synthetic-source","source_id":"synthetic-other"}', 400),
        ):
            with self.subTest(body=body):
                self.error(self.request('POST', self.import_path, body=body), status, 'validation_error')
        self.error(self.request('POST', '/modules/synthetic-unknown/rosters',
                                actor='admin-missing-module', body=self.roster()), 404, 'not_found')
        self.error(self.request('POST', self.import_path, body=self.roster(), key=None), 400, 'validation_error')
        self.assertEqual(self.counts(), before)
        self.enroll(self.students[1]['student_id'], 'withdrawn')
        before = self.counts()
        self.error(self.request('POST', self.import_path, body=self.roster()), 422, 'validation_error')
        self.assertEqual(self.counts(), before)

    def test_access(self):
        self.prepare()
        status, foreign = self.request('POST', f'/modules/{self.modules[1]}/rosters', body=self.roster(
            students=self.students), key='synthetic-before-enrollment')
        self.error((status, foreign), 422, 'validation_error')
        for student in self.students:
            self.assertEqual(self.request('PUT', f"/modules/{self.modules[1]}/enrollments/{student['student_id']}",
                                          body={'state': 'enrolled'}), (200, {'state': 'enrolled'}))
        status, foreign = self.request('POST', f'/modules/{self.modules[1]}/rosters', body=self.roster())
        self.assertEqual(status, 201)
        before = self.counts()
        spoof = {'X-Role': 'admin', 'X-Project-ID': PROJECT, 'X-User-ID': 'synthetic-admin'}
        for actor, status, code in (
            (None, 401, 'unauthenticated'), ('teacher', 403, 'forbidden'), ('student', 403, 'forbidden'),
            ('other-project', 403, 'forbidden'), ('invalid', 503, 'dependency_unavailable'),
            ('validator-failure', 503, 'dependency_unavailable'),
        ):
            self.error(self.request('POST', self.import_path, actor=actor, body=self.roster(), extra=spoof),
                       status, code)
        for actor in ('service-admin', 'no-project-grant'):
            self.error(self.request('POST', API_STUDENTS, actor=actor, body=self.students[0], extra=spoof),
                       403, 'forbidden')
        self.error(self.request('GET', f'/modules/{self.modules[1]}/rosters/current', actor='teacher'),
                   403, 'forbidden')
        self.error(self.request('GET', API_ROSTERS + '/' + foreign['snapshot_id'], actor='teacher'),
                   404, 'not_found')
        self.error(self.request('GET', API_ROSTERS + '/synthetic-missing', actor='teacher'),
                   404, 'not_found')
        self.error(self.request('GET', API_ROSTERS + '/' + foreign['snapshot_id'], actor='other-project'),
                   403, 'forbidden')
        self.assertEqual(self.counts(), before)

    def test_concurrency(self):
        self.prepare()
        before = self.counts()
        barrier = threading.Barrier(2)

        def submit(index):
            barrier.wait(timeout=5)
            return self.request('POST', self.import_path, key=f'concurrent-{index}', body=self.roster(
                source_id=f'synthetic-source-{index}'))

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(submit, range(2)))
        self.assertEqual(sorted(status for status, _ in results), [201, 412])
        after = self.counts()
        self.assertEqual((after['snapshots'] - before['snapshots'], after['rows'] - before['rows'],
                          after['receipts'] - before['receipts']), (1, 2, 1))

        def replay(_index):
            barrier.wait(timeout=5)
            return self.request('POST', self.import_path, key='same-key', body=self.roster(expected_roster_version=1))

        with ThreadPoolExecutor(max_workers=2) as workers:
            first, second = workers.map(replay, range(2))
        self.assertEqual(first[0], 201)
        self.assertEqual(first, second)
        self.assertEqual(self.counts()['snapshots'], after['snapshots'] + 1)

    def test_rollback(self):
        self.prepare()
        before = self.counts()
        # Inject a failure after the header and first row were accepted by PostgreSQL.
        self.cluster.sql("""
            CREATE FUNCTION students.reject_test_second_row() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.roster_position = 2 THEN RAISE EXCEPTION 'synthetic-private-sql-detail'; END IF;
                RETURN NEW;
            END; $$;
            CREATE TRIGGER test_reject_second_row BEFORE INSERT ON students.roster_rows
                FOR EACH ROW EXECUTE FUNCTION students.reject_test_second_row();
        """)
        try:
            self.error(self.request('POST', self.import_path, body=self.roster()), 503, 'dependency_unavailable')
            self.assertEqual(self.counts(), before)
        finally:
            self.cluster.sql('DROP TRIGGER test_reject_second_row ON students.roster_rows; '
                             'DROP FUNCTION students.reject_test_second_row();')
        self.assertEqual(self.request('POST', self.import_path, body=self.roster())[0], 201)

    def test_audit_and_receipt_rollback(self):
        self.prepare()
        student_id = self.students[0]['student_id']
        trace = 'synthetic-rollback-audit'
        key = 'synthetic-rollback-receipt'
        before = self.counts()
        with self.connect() as db:
            contexts = db.execute('SELECT count(*) AS n FROM students.audit_context').fetchone()['n']
        self.cluster.sql("""
            CREATE FUNCTION students.reject_test_enrollment_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.operation = 'setEnrollment' THEN
                    RAISE EXCEPTION 'synthetic-private-sql-detail' USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END; $$;
            CREATE TRIGGER test_reject_enrollment_receipt BEFORE INSERT ON students.mutation_receipts
                FOR EACH ROW EXECUTE FUNCTION students.reject_test_enrollment_receipt();
        """)
        try:
            with self.assertLogs('services.students.http', level='ERROR') as messages:
                result = self.request('PUT', self.module_path + '/enrollments/' + student_id,
                                      body={'state': 'withdrawn'}, key=key, trace=trace)
            self.assertEqual(result, (503, {'code': 'dependency_unavailable', 'correlation_id': trace}))
            self.assertEqual(messages.output, [
                'ERROR:services.students.http:Students database failure (SQLSTATE 23514)',
            ])
            self.assertNotIn('synthetic-private-sql-detail', repr(result) + repr(messages.output))
            self.assertEqual(self.counts(), before)
            with self.connect() as db:
                self.assertEqual(db.execute(
                    'SELECT state FROM students.enrollments WHERE module_id = %s AND student_id = %s',
                    (self.modules[0], student_id),
                ).fetchone()['state'], 'enrolled')
                self.assertEqual(db.execute(
                    'SELECT count(*) AS n FROM students.sensitive_audit WHERE correlation_id = %s', (trace,),
                ).fetchone()['n'], 0)
                self.assertEqual(db.execute('SELECT count(*) AS n FROM students.audit_context').fetchone()['n'],
                                 contexts)
        finally:
            self.cluster.sql('DROP TRIGGER test_reject_enrollment_receipt ON students.mutation_receipts; '
                             'DROP FUNCTION students.reject_test_enrollment_receipt();')
        self.assertEqual(self.request('PUT', self.module_path + '/enrollments/' + student_id,
                                      body={'state': 'withdrawn'}, key=key, trace=trace),
                         (200, {'state': 'withdrawn'}))
        self.assertEqual(self.request('PUT', self.module_path + '/enrollments/' + student_id,
                                      body={'state': 'withdrawn'}, key=key),
                         (200, {'state': 'withdrawn'}))
        with self.connect() as db:
            rows = db.execute(
                'SELECT actor_id, module_id, before_state, after_state FROM students.sensitive_audit '
                'WHERE correlation_id = %s', (trace,),
            ).fetchall()
        self.assertEqual(rows, [{
            'actor_id': 'synthetic-admin', 'module_id': self.modules[0],
            'before_state': 'enrolled', 'after_state': 'withdrawn',
        }])

    def assert_blocked_by(self, blocked, blocker, future):
        # Observe a real PostgreSQL lock dependency, never infer blocking from a sleep.
        deadline = time.monotonic() + 5
        with self.connect() as observer:
            while time.monotonic() < deadline:
                blockers = observer.execute('SELECT pg_blocking_pids(%s) AS blockers', (blocked,)).fetchone()['blockers']
                if blocker in blockers:
                    return
                if future.done():
                    future.result()  # Surface unexpected transaction failures before the lock assertion.
                    break
                time.sleep(0.01)
        self.fail('Expected the module row lock to serialize withdrawal and publication')

    def test_withdrawal_waits_for_import(self):
        self.prepare()
        checked = threading.Event()
        release = threading.Event()
        withdrawal_started = threading.Event()
        pids = {}

        class PausedEnrollmentCheck:
            def __init__(self, db):
                self.db = db

            def __getattr__(self, name):
                return getattr(self.db, name)

            def execute(self, query, params=None):
                cursor = self.db.execute(query, params)
                if query.startswith('SELECT student_id FROM students.enrollments'):
                    # The enrollment result is fixed, and the importer still holds the module lock.
                    checked.set()
                    if not release.wait(timeout=10):
                        raise TimeoutError('Synthetic import synchronization timeout')
                return cursor

        def publish():
            with self.connect() as db:
                pids['import'] = db.info.backend_pid
                db.execute('SELECT students.bind_verified_actor(%s, %s)',
                           ('synthetic-admin', 'synthetic-concurrent-import'))
                return store.mutate(db, ('synthetic-admin', 'createRosterSnapshot', self.modules[0], 'import'),
                                    self.roster(), lambda: store.import_snapshot(
                                        PausedEnrollmentCheck(db), self.modules[0], self.roster(),
                                        'synthetic-admin', 'synthetic-concurrent-import'))

        def withdraw():
            with self.connect() as db:
                db.execute("SET LOCAL lock_timeout = '8s'")
                db.execute('SELECT students.bind_verified_actor(%s, %s)',
                           ('synthetic-admin', 'synthetic-concurrent-withdraw'))
                pids['withdraw'] = db.info.backend_pid
                withdrawal_started.set()
                return store.mutate(
                    db, ('synthetic-admin', 'setEnrollment', self.modules[0] + '/' + self.students[0]['student_id'],
                         'withdraw'), {'state': 'withdrawn'},
                    lambda: store.set_enrollment(db, self.modules[0], self.students[0]['student_id'], 'withdrawn'),
                )

        with ThreadPoolExecutor(max_workers=2) as workers:
            publication = workers.submit(publish)
            try:
                self.assertTrue(checked.wait(timeout=5))
                withdrawal = workers.submit(withdraw)
                self.assertTrue(withdrawal_started.wait(timeout=5))
                self.assert_blocked_by(pids['withdraw'], pids['import'], withdrawal)
            finally:
                release.set()
            snapshot_id = publication.result(timeout=10)
            self.assertEqual(withdrawal.result(timeout=10), 'withdrawn')
        with self.connect() as db:
            self.assertEqual(store.snapshot(db, snapshot_id)['students'], self.students)
            self.assertEqual(db.execute(
                'SELECT state FROM students.enrollments WHERE module_id = %s AND student_id = %s',
                (self.modules[0], self.students[0]['student_id']),
            ).fetchone()['state'], 'withdrawn')

    def test_import_observes_prior_withdrawal(self):
        self.prepare()
        withdrawn = threading.Event()
        release = threading.Event()
        importing = threading.Event()
        pids = {}
        before = self.counts()

        def withdraw():
            with self.connect() as db:
                pids['withdraw'] = db.info.backend_pid
                db.execute('SELECT students.bind_verified_actor(%s, %s)',
                           ('synthetic-admin', 'synthetic-withdraw-first'))
                store.set_enrollment(db, self.modules[0], self.students[0]['student_id'], 'withdrawn')
                withdrawn.set()
                if not release.wait(timeout=10):
                    raise TimeoutError('Synthetic withdrawal synchronization timeout')

        def publish():
            with self.connect() as db:
                pids['import'] = db.info.backend_pid
                db.execute("SET LOCAL lock_timeout = '8s'")
                db.execute('SELECT students.bind_verified_actor(%s, %s)',
                           ('synthetic-admin', 'synthetic-import-after'))
                importing.set()
                return store.mutate(
                    db, ('synthetic-admin', 'createRosterSnapshot', self.modules[0], 'import-after'),
                    self.roster(), lambda: store.import_snapshot(
                        db, self.modules[0], self.roster(), 'synthetic-admin', 'synthetic-import-after'),
                )

        with ThreadPoolExecutor(max_workers=2) as workers:
            withdrawal = workers.submit(withdraw)
            try:
                self.assertTrue(withdrawn.wait(timeout=5))
                publication = workers.submit(publish)
                self.assertTrue(importing.wait(timeout=5))
                self.assert_blocked_by(pids['import'], pids['withdraw'], publication)
            finally:
                release.set()
            withdrawal.result(timeout=10)
            with self.assertRaises(store.ServiceError) as caught:
                publication.result(timeout=10)
            self.assertEqual(caught.exception.status, 422)
        after = self.counts()
        self.assertEqual((after['snapshots'], after['rows'], after['receipts']),
                         (before['snapshots'], before['rows'], before['receipts']))
