"""Attendance's own PostgreSQL tests, rerun with the service connected as attendance_api.

database/roles/attendance_api.sql must be enough for everything the Attendance HTTP service and
its photo dispatcher do. Rather than restate that, this module reruns:

- the S03-01 runtime tests (tests/test_postgresql_attendance.py): every connection the HTTP
  server opens switches to attendance_api (SET ROLE), while the tests' own setup and
  assertions keep the bootstrap user;
- the S02-19 upload store tests (tests/test_postgresql_attendance_store.py): every connection
  switches, because their seeding is only INSERTs the role is granted anyway.

The role is built from the catalogue with database/roles.py's own SQL. A missing grant shows
up as a failing Attendance request or a permission error.
"""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'database'))
import roles  # noqa: E402

ROLE = 'attendance_api'
ENABLED = os.environ.get('CIRRUS_POSTGRES_TESTS') == '1'


def role_sql(database):
    grants = roles.catalogue()[ROLE]
    # NOLOGIN: these tests switch to the role with SET ROLE and never log in as it.
    return roles.role_sql(database, ROLE, grants, roles.scram_verifier('unused-login-key-0123')) \
        + f'ALTER ROLE {ROLE} NOLOGIN;\n'


def as_role(connect):
    def connect_as_role():
        db = connect()
        db.execute(f'SET ROLE {ROLE}')
        return db
    return connect_as_role


if ENABLED:
    from tests import test_postgresql_attendance as runtime
    from tests import test_postgresql_attendance_store as upload

    class AttendanceRuntimeAsRoleTests(runtime.AttendancePostgresTests):
        @classmethod
        def setUpClass(cls):
            super().setUpClass()
            cls.cluster.sql(role_sql(cls.cluster.env['PGDATABASE']))

        def setUp(self):
            original = runtime.attendance_server

            def server(address, connect, *args, **kwargs):
                return original(address, as_role(connect), *args, **kwargs)
            with patch.object(runtime, 'attendance_server', server):
                super().setUp()

        def test_the_server_really_runs_as_the_role(self):
            # With one grant taken away, the same request fails: the server is not the superuser.
            self.assertEqual(self.request('GET', self.path)[0], 200)
            self.cluster.sql(f'REVOKE SELECT ON attendance.sessions FROM {ROLE};')
            try:
                self.assertEqual(self.request('GET', self.path)[0], 503)
            finally:
                self.cluster.sql(f'GRANT SELECT ON attendance.sessions TO {ROLE};')
            self.assertEqual(self.request('GET', self.path)[0], 200)

    class AttendanceUploadAsRoleTests(upload.AttendanceStorePostgresTests):
        @classmethod
        def setUpClass(cls):
            super().setUpClass()
            with cls.connector() as db:
                db.execute(role_sql(db.execute('SELECT current_database() AS d').fetchone()['d']))
            cls.connector = staticmethod(as_role(cls.connector))

        def test_the_store_really_runs_as_the_role(self):
            with self.connector() as db:
                self.assertEqual(db.execute('SELECT current_user AS u').fetchone()['u'], ROLE)

        def test_photo_dispatcher_publishes_as_the_role(self):
            # The dispatcher thread main() starts (services/attendance/outbox.py): read unpublished
            # photo events, produce them, then mark them published. The upload tests never run it.
            from infrastructure.swift.http_adapter import WireObjectRef
            from services.attendance import outbox
            from services.attendance.store import complete_upload

            binding = self.seed_session()
            reservation = self.reservation(binding, b'synthetic-dispatch-bytes')
            event_id = f"dispatch{binding['suffix']}"
            complete_upload(self.connector, reservation,
                            WireObjectRef(reservation.container, reservation.object_id, reservation.expected_etag),
                            now=lambda: '2026-12-10T00:00:00Z', make_id=lambda: event_id)

            class Producer:
                def __init__(self):
                    self.sent = []

                def produce(self, topic, key=None, value=None, on_delivery=None, **_):
                    self.sent.append((topic, key))
                    if on_delivery:
                        on_delivery(None, None)

                def flush(self, timeout=None):
                    return 0

            producer = Producer()
            outbox.publish_once(producer, self.connector)
            self.assertIn(('photo.stored', reservation.photo_id.encode()), producer.sent)
            with self.connector() as db:
                row = db.execute('SELECT published_at FROM attendance.outbox WHERE event_id = %s',
                                 (event_id,)).fetchone()
            self.assertIsNotNone(row['published_at'])


if __name__ == '__main__':
    unittest.main()
