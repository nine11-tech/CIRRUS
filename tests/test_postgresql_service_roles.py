"""students_api and attendance_finalizer: the services' own PostgreSQL tests, rerun as the role.

As tests/test_postgresql_attendance_role.py does for attendance_api, the grants are not
restated here. Each role is built from the catalogue with database/roles.py's own SQL, and:

- the Students HTTP tests (tests/test_postgresql_students.py, test_postgresql_students_auth.py)
  run with every connection the server opens switched to students_api (SET ROLE). The tests'
  own setup and assertions keep the bootstrap user;
- the finalization outbox tests of tests/test_postgresql_attendance.py run with every
  connection the dispatcher (finalization_outbox.dispatch_one) opens switched to
  attendance_finalizer. Attendance's HTTP server, which writes the outbox row, keeps its own.

A missing grant shows up as a failing request or a permission error. The exact privilege sets
and the denials are in tests/test_postgresql_roles.py.
"""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'database'))
import roles  # noqa: E402

ENABLED = os.environ.get('CIRRUS_POSTGRES_TESTS') == '1'
# The finalization outbox tests of test_postgresql_attendance.py; the class's other tests are
# Attendance HTTP tests, which test_postgresql_attendance_role.py already reruns.
FINALIZER_TESTS = ('test_outbox_retry_and_crash_after_ack', 'test_photo_and_finalization_outboxes_publish_independently')


def role_sql(database, role):
    # NOLOGIN: these tests switch to the role with SET ROLE and never log in as it.
    grants = roles.catalogue()[role]
    return roles.role_sql(database, role, grants, roles.scram_verifier('unused-login-key-0123')) \
        + f'ALTER ROLE {role} NOLOGIN;\n'


def as_role(connect, role, seen=None):
    def connect_as_role():
        db = connect()
        db.execute(f'SET ROLE {role}')
        if seen is not None:
            seen.append(db.execute('SELECT current_user AS u').fetchone()['u'])
        return db
    return connect_as_role


def only(cls, names):
    """Keep only these inherited tests: unittest collects callable test_* attributes only."""
    for name in dir(cls):
        if name.startswith('test_') and name not in names and not name.startswith('test_as_role_'):
            setattr(cls, name, None)
    return cls


if ENABLED:
    from tests import test_postgresql_attendance as runtime
    from tests import test_postgresql_students as students
    from tests import test_postgresql_students_auth as students_auth

    def students_as_role(base):
        class AsStudentsApi(base):
            @classmethod
            def setUpClass(cls):
                super().setUpClass()
                cls.cluster.sql(role_sql(cls.cluster.env['PGDATABASE'], 'students_api'))

            def setUp(self):
                original = students.students_server
                self.roles_seen = []

                def server(address, connect, *args, **kwargs):
                    return original(address, as_role(connect, 'students_api', self.roles_seen), *args, **kwargs)
                with patch.object(students, 'students_server', server):
                    super().setUp()

            def test_as_role_writes(self):
                # Short name: the fixture derives module IDs (max 64 characters) from it.
                status, _ = self.request('POST', students.API_MODULES,
                                         body={'module_id': self.modules[0], 'module_name': 'Synthetic Module'})
                self.assertEqual(status, 201)
                self.assertEqual(set(self.roles_seen), {'students_api'})
                # With the EXECUTE grant taken away, a write fails: the server is not the bootstrap user.
                function = 'students.bind_verified_actor(students.identifier, students.identifier)'
                self.cluster.sql(f'REVOKE EXECUTE ON FUNCTION {function} FROM students_api;')
                try:
                    status, _ = self.request('POST', students.API_MODULES, key='synthetic-other',
                                             body={'module_id': self.modules[1], 'module_name': 'Synthetic Module'})
                    self.assertGreaterEqual(status, 500)
                finally:
                    self.cluster.sql(f'GRANT EXECUTE ON FUNCTION {function} TO students_api;')
        AsStudentsApi.__name__ = AsStudentsApi.__qualname__ = f'{base.__name__}AsStudentsApi'
        return AsStudentsApi

    StudentsHTTPAsRoleTests = students_as_role(students.StudentsHTTPTests)
    SharedAuthStudentsAsRoleTests = students_as_role(students_auth.SharedAuthStudentsTests)

    class FinalizationOutboxAsRoleTests(runtime.AttendancePostgresTests):
        @classmethod
        def setUpClass(cls):
            super().setUpClass()
            cls.cluster.sql(role_sql(cls.cluster.env['PGDATABASE'], 'attendance_finalizer'))

        def setUp(self):
            super().setUp()
            original = runtime.outbox.dispatch_one
            self.roles_seen = []

            def dispatch_one(connect, publisher):
                return original(as_role(connect, 'attendance_finalizer', self.roles_seen), publisher)
            patcher = patch.object(runtime.outbox, 'dispatch_one', dispatch_one)
            patcher.start()
            self.addCleanup(patcher.stop)
            self.addCleanup(lambda: self.assertEqual(set(self.roles_seen), {'attendance_finalizer'}))

        def test_as_role_delivery_needs_its_column_grant(self):
            self.assertEqual(self.request('POST', self.path + '/finalizations', self.final_body())[0], 201)

            class Publisher:
                def publish(self, topic, key, value):
                    return True
            self.cluster.sql('REVOKE UPDATE (delivered_at) ON attendance.finalization_outbox FROM attendance_finalizer;')
            try:
                with self.assertRaises(Exception) as caught:
                    runtime.outbox.dispatch_one(self.connect, Publisher())
                self.assertIn('permission denied', str(caught.exception))
            finally:
                self.cluster.sql('GRANT UPDATE (delivered_at) ON attendance.finalization_outbox TO attendance_finalizer;')
            self.assertTrue(runtime.outbox.dispatch_one(self.connect, Publisher()))

    only(FinalizationOutboxAsRoleTests, FINALIZER_TESTS)


if __name__ == '__main__':
    unittest.main()
