"""S03-07 owner-local transactions against real, private temporary PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

from database import migrate
from infrastructure.swift.retention import Policy, Ref, RetentionError, SwiftExpiry
from scripts.checks.postgresql import TemporaryPostgres
from services.attendance.retention import worker as attendance_worker
from services.students.retention import worker as students_worker
from services.students.store import postgres_connector
from tests.retention_fixtures import Clock, SwiftHTTPFake, Validator


ENABLED = os.environ.get('CIRRUS_POSTGRES_TESTS') == '1'
ROOT = Path(__file__).resolve().parents[1]


class RetentionScenarios:
    @classmethod
    def setUpClass(cls):
        cls.cluster = TemporaryPostgres().__enter__()
        cls.addClassCleanup(cls.cluster.__exit__, None, None, None)
        from psycopg.conninfo import make_conninfo

        info = {name: cls.cluster.env[pg] for name, pg in (
            ('host', 'PGHOST'), ('port', 'PGPORT'), ('user', 'PGUSER'), ('dbname', 'PGDATABASE'),
        )}
        cls.connect = staticmethod(postgres_connector(make_conninfo(**info)))

    def setUp(self):
        self.resource_id = 'synthetic-' + uuid4().hex
        self.scope_id = 'synthetic-' + uuid4().hex
        self.clock = Clock()
        self.fake = SwiftHTTPFake(self.clock)
        self.swift = SwiftExpiry(self.fake, container='synthetic-private', clock=self.clock)
        self.validator = Validator(self.owner)
        self.worker = self.factory(self.connect, self.swift, self.validator, project_id='synthetic-project',
                                   worker_id='synthetic-retention-worker', policy=Policy(60),
                                   data_mode='synthetic', clock=self.clock)
        self.seed()

    def seed(self):
        with self.connect() as db:
            if self.owner == 'students':
                db.execute('INSERT INTO students.students(student_id, student_name) VALUES (%s, %s)',
                           (self.scope_id, 'Synthetic Student'))
                db.execute('INSERT INTO students.reference_objects '
                           '(reference_id, student_id, container, object_id, etag) VALUES (%s, %s, %s, %s, %s)',
                           (self.resource_id, self.scope_id, 'synthetic-private', self.resource_id, 'a' * 32))
            else:
                db.execute('INSERT INTO attendance.roster_snapshots '
                           '(snapshot_id, module_id, roster_version, source_id, captured_at, copied_by, correlation_id, row_count) '
                           "VALUES (%s, %s, 1, 'synthetic-source', to_timestamp(%s), 'synthetic-admin', 'synthetic-trace', 1)",
                           (self.scope_id, self.scope_id, self.clock()))
                db.execute('INSERT INTO attendance.roster_rows '
                           "(snapshot_id, student_id, roster_position, student_name) VALUES (%s, 'synthetic-student', 1, 'Synthetic Student')",
                           (self.scope_id,))
                db.execute('INSERT INTO attendance.sessions(session_id, snapshot_id, created_by, correlation_id) '
                           "VALUES (%s, %s, 'synthetic-teacher', 'synthetic-trace')", (self.scope_id, self.scope_id))
                db.execute('INSERT INTO attendance.photo_objects '
                           '(photo_id, session_id, container, object_id, etag, stored_at, stored_by, correlation_id) '
                           "VALUES (%s, %s, %s, %s, %s, to_timestamp(%s), 'synthetic-teacher', 'synthetic-trace')",
                           (self.resource_id, self.scope_id, 'synthetic-private', self.resource_id, 'a' * 32, self.clock()))

    def plan(self):
        return self.worker.plan(self.resource_id, credential='synthetic-credential', correlation_id='synthetic-plan')

    def run_job(self, job, attempt=None):
        return self.worker.run(job, credential='synthetic-credential', correlation_id='synthetic-run',
                               attempt_id=attempt or uuid4().hex)

    def rows(self, query, params=()):
        with self.connect() as db:
            return db.execute(query, params).fetchall()

    def events(self, job):
        return [row['event'] for row in self.rows(
            f'SELECT event FROM {self.owner}.retention_audit WHERE job_id = %s ORDER BY audit_id', (job,))]

    def job(self, job_id):
        return self.rows(f'SELECT * FROM {self.owner}.retention_jobs WHERE job_id = %s', (job_id,))[0]

    def metadata_exists(self):
        owner = self.worker.owner
        return bool(self.rows(f'SELECT 1 FROM {self.owner}.{owner.table} WHERE {owner.key} = %s', (self.resource_id,)))

    def expire(self):
        self.clock.value = self.fake.delete_at or self.clock.value + 60

    def delete_metadata(self):
        with self.connect() as db:
            if self.owner == 'students':
                db.execute("SELECT students.bind_verified_actor('synthetic-admin', 'synthetic-manual-cleanup')")
            else:
                # Rehearse a prior authorized cleanup that removed metadata but
                # has not marked the retained intent complete yet.
                job = db.execute('SELECT * FROM attendance.retention_jobs WHERE resource_id = %s',
                                 (self.resource_id,)).fetchone()
                self.clock.value = (job['verified_expiry'] or job['planned_expiry']).timestamp()
                self.fake.absent = True
                self.assertIsNone(self.swift.head(Ref('synthetic-private', self.resource_id, 'a' * 32)))
                self.worker._audit(db, job['job_id'], 'manual-absence', 'api_absence_observed',
                                   self.validator.identity.subject_id, 'synthetic-manual-cleanup')
            db.execute(f'DELETE FROM {self.owner}.{self.worker.owner.table} WHERE {self.worker.owner.key} = %s',
                       (self.resource_id,))

    def test_plan_and_schedule_are_distinct_durable_evidence(self):
        job = self.plan()
        self.assertEqual(self.events(job), ['intent_created'])
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.plan(), job)
        self.assertEqual(self.run_job(job), 'schedule_verified')
        self.assertIsNotNone(self.job(job)['verified_expiry'])
        self.assertTrue(self.metadata_exists())
        self.assertIsNone(self.job(job)['completed_at'])

    def test_active_object_no_cleanup_even_when_absent(self):
        job = self.plan()
        self.run_job(job)
        calls = len(self.fake.calls)
        self.fake.absent = True
        self.clock.value += 59
        self.assertEqual(self.run_job(job), 'not_due')
        self.assertEqual(len(self.fake.calls), calls)
        self.assertTrue(self.metadata_exists())

    def test_expiry_cleanup_and_audit(self):
        job = self.plan()
        self.run_job(job)
        self.expire()
        self.assertEqual(self.run_job(job, 'synthetic-cleanup'), 'metadata_deleted')
        self.assertFalse(self.metadata_exists())
        self.assertIsNotNone(self.job(job)['completed_at'])
        events = self.events(job)
        self.assertLess(events.index('schedule_verified'), events.index('api_absence_observed'))
        self.assertLess(events.index('api_absence_observed'), events.index('metadata_deleted'))
        audit = self.rows(f'SELECT * FROM {self.owner}.retention_audit WHERE job_id = %s', (job,))
        self.assertTrue(all(row['actor_id'] == 'synthetic-retention-worker' for row in audit))
        self.assertTrue(all(row['database_role'] == 'cirrus_test' for row in audit))
        self.assertTrue(all(row['correlation_id'] in ('synthetic-plan', 'synthetic-run') for row in audit))
        self.assertEqual(audit[-1]['occurred_at'].timestamp(), self.clock())
        for forbidden in ('photo_bytes', 'embedding', 'token', 'credential', 'Synthetic Student'):
            self.assertNotIn(forbidden, repr(audit))
        if self.owner == 'students':
            sensitive = self.rows('SELECT actor_id, correlation_id FROM students.sensitive_audit '
                                  "WHERE resource_id = %s AND action = 'reference_delete'", (self.resource_id,))
            self.assertEqual(sensitive, [{'actor_id': 'synthetic-retention-worker', 'correlation_id': 'synthetic-run'}])
        self.assertNotIn('DELETE', [call[0] for call in self.fake.calls])

    def test_expired_but_still_present_no_metadata_loss(self):
        job = self.plan()
        self.run_job(job)
        self.expire()
        self.fake.serve_expired = True
        self.assertEqual(self.run_job(job), 'object_present')
        self.assertTrue(self.metadata_exists())
        self.assertNotIn('api_absence_observed', self.events(job))
        self.fake.serve_expired = False
        self.assertEqual(self.run_job(job), 'metadata_deleted')

    def test_already_absent_pending_intent(self):
        job = self.plan()
        self.fake.absent = True
        self.assertEqual(self.run_job(job), 'object_absent')
        self.assertTrue(self.metadata_exists())
        self.expire()
        self.assertEqual(self.run_job(job), 'metadata_deleted')
        self.assertNotIn('schedule_verified', self.events(job))

    def test_missing_metadata_requires_absence(self):
        job = self.plan()
        self.run_job(job)
        self.delete_metadata()
        self.expire()
        self.fake.failure = 503
        self.assertEqual(self.run_job(job), 'swift_unavailable')
        self.assertIsNone(self.job(job)['completed_at'])
        self.fake.failure = None
        self.assertEqual(self.run_job(job), 'metadata_already_missing')
        self.assertIn('api_absence_observed', self.events(job))

    def test_missing_metadata_cannot_create_intent(self):
        self.resource_id = 'synthetic-missing-' + uuid4().hex
        with self.assertRaisesRegex(RetentionError, 'metadata_missing'):
            self.plan()
        self.assertEqual(self.fake.calls, [])

    def test_inconsistent_metadata_defense(self):
        job = self.plan()
        with patch.object(self.worker, '_metadata', return_value={
            'resource_scope': 'synthetic-different', 'container': 'synthetic-private',
            'object_id': self.resource_id, 'etag': 'a' * 32,
        }):
            self.assertEqual(self.run_job(job), 'metadata_mismatch')
        self.assertEqual(self.fake.calls, [])
        self.assertTrue(self.metadata_exists())

    def test_swift_errors_do_not_cleanup_or_leak(self):
        job = self.plan()
        self.run_job(job)
        self.expire()
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            for failure in (401, 403, 500, OSError('synthetic-private-detail')):
                self.fake.failure = failure
                self.assertEqual(self.run_job(job), 'swift_unavailable')
                self.assertTrue(self.metadata_exists())
                self.assertIsNone(self.job(job)['completed_at'])
        self.assertEqual(output.getvalue(), '')
        self.assertNotIn('synthetic-private-detail', repr(self.events(job)))
        self.fake.failure = None
        self.assertEqual(self.run_job(job), 'metadata_deleted')

    def test_database_rollback_keeps_start_and_metadata(self):
        job = self.plan()
        self.run_job(job)
        self.expire()
        with self.connect() as db:
            db.execute(f"""CREATE FUNCTION {self.owner}.reject_cleanup_test() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN IF NEW.event = 'metadata_deleted' THEN RAISE EXCEPTION 'synthetic-private-detail'; END IF;
                RETURN NEW; END; $$""")
            db.execute(f'CREATE TRIGGER reject_cleanup_test BEFORE INSERT ON {self.owner}.retention_audit '
                       f'FOR EACH ROW EXECUTE FUNCTION {self.owner}.reject_cleanup_test()')
        try:
            with self.assertRaisesRegex(RetentionError, '^database_unconfirmed$'):
                self.run_job(job, 'synthetic-rollback')
            self.assertTrue(self.metadata_exists())
            self.assertIsNone(self.job(job)['completed_at'])
            self.assertNotIn('api_absence_observed', self.events(job))
            self.assertEqual(self.rows(f'SELECT event FROM {self.owner}.retention_audit '
                                        "WHERE job_id = %s AND attempt_id = 'synthetic-rollback'", (job,)),
                             [{'event': 'attempt_started'}])
            if self.owner == 'students':
                self.assertEqual(self.rows('SELECT 1 FROM students.sensitive_audit WHERE resource_id = %s',
                                           (self.resource_id,)), [])
        finally:
            with self.connect() as db:
                db.execute(f'DROP TRIGGER reject_cleanup_test ON {self.owner}.retention_audit')
                db.execute(f'DROP FUNCTION {self.owner}.reject_cleanup_test()')
        self.assertEqual(self.run_job(job, 'synthetic-rollback'), 'metadata_deleted')

    def test_swift_post_survives_database_rollback_without_renewal(self):
        job = self.plan()
        original = self.worker._audit

        def fail(db, job_id, attempt, event, *args, **kwargs):
            if event == 'schedule_verified':
                raise OSError('synthetic-private-detail')
            return original(db, job_id, attempt, event, *args, **kwargs)

        with patch.object(self.worker, '_audit', side_effect=fail):
            with self.assertRaisesRegex(RetentionError, 'database_unconfirmed'):
                self.run_job(job, 'synthetic-recover')
        self.assertIsNone(self.job(job)['verified_expiry'])
        self.assertEqual(self.fake.delete_at, self.clock() + 60)
        self.clock.value += 10
        self.assertEqual(self.run_job(job, 'synthetic-recover'), 'schedule_verified')
        self.assertEqual(sum(call[0] == 'POST' for call in self.fake.calls), 1)

    def test_lost_commit_acknowledgement_replay(self):
        job = self.plan()
        self.run_job(job)
        self.expire()
        count = 0

        @contextmanager
        def lost_ack():
            nonlocal count
            count += 1
            with self.connect() as db:
                yield db
            if count == 2:
                raise OSError('synthetic-private-detail')

        with patch.object(self.worker, 'connect', lost_ack):
            with self.assertRaisesRegex(RetentionError, 'database_unconfirmed'):
                self.run_job(job, 'synthetic-lost-ack')
        self.assertFalse(self.metadata_exists())
        self.assertEqual(self.run_job(job, 'synthetic-lost-ack'), 'metadata_deleted')
        self.assertEqual(self.events(job).count('metadata_deleted'), 1)

    def test_retries_and_policy_change_do_not_renew(self):
        job = self.plan()
        self.run_job(job, 'synthetic-schedule')
        expiry = self.fake.delete_at
        self.worker.policy = Policy(900, 'after')
        self.assertEqual(self.plan(), job)
        self.assertEqual(self.job(job)['retention_seconds'], 60)
        self.assertEqual(self.run_job(job, 'synthetic-schedule'), 'schedule_verified')
        self.expire()
        self.assertEqual(self.run_job(job, 'synthetic-cleanup'), 'metadata_deleted')
        calls = len(self.fake.calls)
        events = len(self.events(job))
        self.assertEqual(self.run_job(job, 'synthetic-cleanup'), 'metadata_deleted')
        self.assertEqual(len(self.fake.calls), calls)
        self.assertEqual(len(self.events(job)), events)
        self.assertEqual(self.run_job(job), 'already_completed')
        self.assertEqual(self.fake.delete_at, expiry)

    def test_concurrent_cleanup(self):
        for same_attempt in (True, False):
            if not same_attempt:
                self.setUp()
            job = self.plan()
            self.run_job(job)
            self.expire()
            barrier = threading.Barrier(2)

            def run(index):
                barrier.wait(timeout=5)
                return self.run_job(job, 'concurrent-same' if same_attempt else f'concurrent-{index}')

            with ThreadPoolExecutor(max_workers=2) as threads:
                results = list(threads.map(run, (1, 2)))
            self.assertEqual(sorted(results), ['metadata_deleted', 'metadata_deleted'] if same_attempt
                             else ['already_completed', 'metadata_deleted'])
            self.assertEqual(self.events(job).count('metadata_deleted'), 1)
            self.assertEqual(self.events(job).count('api_absence_observed'), 1)

    def test_relative_expiry_uses_confirmed_server_time(self):
        self.worker.policy = Policy(60, 'after')
        job = self.plan()
        self.assertEqual(self.run_job(job), 'schedule_verified')
        self.assertEqual(self.job(job)['verified_expiry'].timestamp(), self.fake.delete_at)
        self.clock.value += 60
        self.assertEqual(self.run_job(job), 'not_due')
        self.expire()
        self.assertEqual(self.run_job(job), 'metadata_deleted')

    def test_pending_intent_is_recovered_after_missed_deadline(self):
        job = self.plan()
        self.fake.failure = 503
        self.assertEqual(self.run_job(job), 'swift_unavailable')
        self.clock.value += 80
        self.fake.failure = None
        self.assertEqual(self.run_job(job), 'schedule_verified_late')
        self.assertGreater(self.fake.delete_at, self.clock())
        self.assertTrue(self.metadata_exists())
        self.expire()
        self.assertEqual(self.run_job(job), 'metadata_deleted')

    def test_job_and_container_scope(self):
        job = self.plan()
        self.worker.project_id = 'synthetic-other-project'
        self.validator.identity = self.validator.identity.__class__(
            self.validator.identity.subject_id, 'synthetic-other-project', frozenset({'worker'}), False,
            project_permissions=self.validator.identity.project_permissions)
        with self.assertRaisesRegex(RetentionError, 'job_scope'):
            self.run_job(job)
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.events(job), ['intent_created'])

    def test_attempt_correlation_cannot_be_rebound(self):
        job = self.plan()
        self.run_job(job, 'synthetic-attempt')
        with self.assertRaisesRegex(RetentionError, 'attempt_conflict'):
            self.worker.run(job, credential='synthetic-credential', correlation_id='synthetic-other-trace',
                            attempt_id='synthetic-attempt')

    def test_owner_role_executes_complete_workflow_without_cross_grants(self):
        from psycopg.conninfo import make_conninfo

        role = 'retention_' + uuid4().hex
        schema, table = self.owner, self.worker.owner.table
        with self.connect() as db:
            db.execute(f'CREATE ROLE {role} LOGIN')
            db.execute(f'GRANT USAGE ON SCHEMA {schema} TO {role}')
            db.execute(f'GRANT SELECT, DELETE ON {schema}.{table} TO {role}')
            db.execute(f'GRANT UPDATE({self.worker.owner.key}) ON {schema}.{table} TO {role}')
            db.execute(f'GRANT SELECT, INSERT ON {schema}.retention_jobs, {schema}.retention_audit TO {role}')
            db.execute(f'GRANT UPDATE(verified_expiry, last_attempt_at, completed_at) ON {schema}.retention_jobs TO {role}')
            db.execute(f'GRANT USAGE ON SEQUENCE {schema}.retention_audit_audit_id_seq TO {role}')
            if schema == 'students':
                db.execute(f'GRANT EXECUTE ON FUNCTION students.bind_verified_actor(students.identifier, students.identifier) TO {role}')
        info = {name: self.cluster.env[pg] for name, pg in (
            ('host', 'PGHOST'), ('port', 'PGPORT'), ('dbname', 'PGDATABASE'),
        )}
        connect = postgres_connector(make_conninfo(user=role, **info))
        self.worker.connect = connect
        job = self.plan()
        self.assertEqual(self.run_job(job), 'schedule_verified')
        self.expire()
        self.assertEqual(self.run_job(job), 'metadata_deleted')
        self.assertFalse(self.metadata_exists())
        audit = self.rows(f'SELECT DISTINCT database_role FROM {schema}.retention_audit WHERE job_id = %s', (job,))
        self.assertEqual(audit, [{'database_role': role}])
        from psycopg.errors import InsufficientPrivilege

        foreign = 'attendance' if schema == 'students' else 'students'
        with self.assertRaises(InsufficientPrivilege), connect() as db:
            db.execute(f'SELECT 1 FROM {foreign}.retention_jobs')
        with self.assertRaises(InsufficientPrivilege), connect() as db:
            db.execute(f"UPDATE {schema}.retention_jobs SET retention_seconds = 1 WHERE job_id = %s", (job,))

    def test_bound_batch_excludes_active_and_retries(self):
        job = self.plan()
        results = self.worker.run_batch(credential='synthetic-credential', correlation_id='synthetic-batch')
        self.assertEqual(results[job], 'schedule_verified')
        self.assertNotIn(job, self.worker.run_batch(credential='synthetic-credential', correlation_id='synthetic-batch'))
        self.expire()
        self.assertEqual(self.worker.run_batch(credential='synthetic-credential', correlation_id='synthetic-batch')[job],
                         'metadata_deleted')

    def test_immutable_evidence_and_metadata_identity(self):
        job = self.plan()
        statements = [f'DELETE FROM {self.owner}.retention_jobs WHERE job_id = %s',
                      f'DELETE FROM {self.owner}.retention_audit WHERE job_id = %s',
                      f"UPDATE {self.owner}.retention_jobs SET retention_seconds = 1 WHERE job_id = %s",
                      f"UPDATE {self.owner}.retention_audit SET actor_id = 'synthetic-other' WHERE job_id = %s"]
        from psycopg.errors import CheckViolation

        for statement in statements:
            with self.assertRaises(CheckViolation), self.connect() as db:
                db.execute(statement, (job,))
        for table in ('retention_audit', 'retention_jobs'):
            with self.assertRaises(CheckViolation), self.connect() as db:
                db.execute(f'TRUNCATE {self.owner}.{table} CASCADE')
        with self.assertRaises(CheckViolation), self.connect() as db:
            db.execute(f"UPDATE {self.owner}.{self.worker.owner.table} SET etag = %s WHERE {self.worker.owner.key} = %s",
                       ('b' * 32, self.resource_id))
        self.run_job(job)
        self.expire()
        self.run_job(job)
        with self.assertRaises(CheckViolation):
            self.seed_reused_identity()

    def seed_reused_identity(self):
        with self.connect() as db:
            if self.owner == 'students':
                db.execute('INSERT INTO students.reference_objects '
                           '(reference_id, student_id, container, object_id, etag) VALUES (%s, %s, %s, %s, %s)',
                           (self.resource_id, self.scope_id, 'synthetic-private', self.resource_id, 'a' * 32))
            else:
                db.execute('INSERT INTO attendance.photo_objects '
                           '(photo_id, session_id, container, object_id, etag, stored_at, stored_by, correlation_id) '
                           "VALUES (%s, %s, %s, %s, %s, to_timestamp(%s), 'synthetic-teacher', 'synthetic-trace')",
                           (self.resource_id, self.scope_id, 'synthetic-private', self.resource_id, 'a' * 32, self.clock()))


@unittest.skipUnless(ENABLED, 'PostgreSQL opt-in: make test-postgresql')
class StudentsRetentionTests(RetentionScenarios, unittest.TestCase):
    owner = 'students'
    factory = staticmethod(students_worker)


@unittest.skipUnless(ENABLED, 'PostgreSQL opt-in: make test-postgresql')
class AttendanceRetentionTests(RetentionScenarios, unittest.TestCase):
    owner = 'attendance'
    factory = staticmethod(attendance_worker)

    def test_finalized_evidence_survives_photo_cleanup(self):
        from tests.test_postgresql_schema import FINALIZE

        fixtures = ROOT / 'tests/fixtures/postgresql'
        base = (fixtures / 'base.sql').read_text().replace(
            'FROM attendance.roster_rows;', "FROM attendance.roster_rows WHERE snapshot_id='synthetic-roster';")
        with self.connect() as db:
            db.execute(base + (fixtures / 'review.sql').read_text() + FINALIZE)
            db.execute("INSERT INTO attendance.selected_photos VALUES ('synthetic-session','synthetic-photo')")
            db.execute("INSERT INTO attendance.audit_log (session_id,actor_id,correlation_id,action,finalization_id,reason) "
                       "VALUES ('synthetic-session','synthetic-finalizer','synthetic-correlation',"
                       "'finalized','synthetic-final','Synthetic review')")
        self.resource_id = 'synthetic-photo'
        self.fake.etag = '0' * 32
        tables = ('finalizations', 'reviews', 'review_decisions', 'review_resolutions', 'recognition_results', 'audit_log')
        before = {table: self.rows(f'SELECT * FROM attendance.{table} ORDER BY 1') for table in tables}
        job = self.plan()
        self.run_job(job)
        self.expire()
        self.assertEqual(self.run_job(job), 'metadata_deleted')
        self.assertEqual({table: self.rows(f'SELECT * FROM attendance.{table} ORDER BY 1') for table in tables}, before)
        self.assertEqual(self.rows("SELECT * FROM attendance.selected_photos WHERE session_id='synthetic-session'"), [])
        self.assertIn('api_absence_observed', self.events(job))

    def test_delete_requires_current_transaction_absence_proof(self):
        from psycopg.errors import CheckViolation

        job = self.plan()
        self.run_job(job)
        self.expire()
        with self.assertRaises(CheckViolation), self.connect() as db:
            db.execute('DELETE FROM attendance.photo_objects WHERE photo_id=%s', (self.resource_id,))
        # A committed observation from another transaction cannot authorize deletion.
        with self.connect() as db:
            self.worker._audit(db, job, 'old-absence', 'api_absence_observed',
                               'synthetic-retention-worker', 'synthetic-trace')
        with self.assertRaises(CheckViolation), self.connect() as db:
            db.execute('DELETE FROM attendance.photo_objects WHERE photo_id=%s', (self.resource_id,))
        self.assertTrue(self.metadata_exists())

    def test_synthetic_upload_retention_preserves_outbox_and_replay(self):
        from psycopg.errors import CheckViolation
        from types import SimpleNamespace
        from infrastructure.swift.http_adapter import WireObjectRef
        from services.attendance import store

        # Only the test adapter supplies the synthetic object name. The normal
        # uploader's random IDs are deliberately ineligible for this worker.
        photo = 'synthetic-photo-' + uuid4().hex
        obj = 'synthetic-object-' + uuid4().hex
        args = dict(requester_id='synthetic-teacher', session_id=self.scope_id,
                    idempotency_key='synthetic-key', request_digest='b' * 64,
                    expected_etag='a' * 32, correlation_id='synthetic-trace',
                    container='synthetic-private', content_type='image/png',
                    retention_seconds=60, delete_at=int(self.clock()) + 60, now_epoch=int(self.clock()))
        with patch('services.attendance.store.uuid4', side_effect=[SimpleNamespace(hex=photo), SimpleNamespace(hex=obj)]):
            reservation = store.reserve_upload(self.connect, **args)
        ref = WireObjectRef(reservation.container, obj, reservation.expected_etag)
        event = 'synthetic-event-' + uuid4().hex
        store.complete_upload(self.connect, reservation, ref, now=lambda: '2027-01-15T08:00:00Z',
                              make_id=lambda: event)
        self.assertEqual(store.reserve_upload(self.connect, **args).photo_id, photo)
        self.resource_id = photo
        job = self.plan()
        self.assertEqual(self.run_job(job), 'schedule_verified')
        self.expire()
        self.assertEqual(self.run_job(job), 'metadata_deleted')
        self.assertEqual(self.rows('SELECT photo_id, published_at FROM attendance.outbox WHERE event_id=%s',
                                   (event,)), [{'photo_id': photo, 'published_at': None}])
        for statement, value in (
            ("UPDATE attendance.photo_upload_requests SET object_id='synthetic-other' WHERE photo_id=%s", photo),
            ('DELETE FROM attendance.photo_upload_requests WHERE photo_id=%s', photo),
            ("UPDATE attendance.outbox SET occurred_at='changed' WHERE event_id=%s", event),
            ('DELETE FROM attendance.outbox WHERE event_id=%s', event),
        ):
            with self.assertRaises(CheckViolation), self.connect() as db:
                db.execute(statement, (value,))
        for table in ('photo_upload_requests', 'outbox'):
            with self.assertRaises(CheckViolation), self.connect() as db:
                db.execute(f'TRUNCATE attendance.{table} CASCADE')
        with self.assertRaises(store.ServiceError) as replay:
            store.reserve_upload(self.connect, **args)
        self.assertEqual(replay.exception.status, 409)
        with self.assertRaises(store.ServiceError) as completion:
            store.complete_upload(self.connect, reservation, ref)
        self.assertEqual(completion.exception.status, 409)
        self.assertEqual(self.rows('SELECT photo_id FROM attendance.selected_photos WHERE session_id=%s',
                                   (self.scope_id,)), [])
        store.mark_published(self.connect, [event])
        self.assertIsNotNone(self.rows('SELECT published_at FROM attendance.outbox WHERE event_id=%s',
                                       (event,))[0]['published_at'])
        with self.assertRaises(CheckViolation), self.connect() as db:
            db.execute('UPDATE attendance.outbox SET published_at=NULL WHERE event_id=%s', (event,))
        self.assertEqual(self.events(job).count('api_absence_observed'), 1)

    def test_normal_upload_object_name_is_not_eligible(self):
        with self.connect() as db:
            db.execute('INSERT INTO attendance.photo_objects '
                       '(photo_id, session_id, container, object_id, etag, stored_at, stored_by, correlation_id) '
                       "VALUES (%s,%s,'synthetic-private',%s,%s,to_timestamp(%s),'synthetic-teacher','synthetic-trace')",
                       ('regular-photo', self.scope_id, uuid4().hex, 'a' * 32, self.clock()))
        with self.assertRaisesRegex(RetentionError, 'synthetic_scope'):
            self.worker.plan('regular-photo', credential='synthetic-credential', correlation_id='synthetic-plan')

    def test_selected_and_replaced_photo_cleanup(self):
        replaced = 'synthetic-' + uuid4().hex
        with self.connect() as db:
            db.execute('INSERT INTO attendance.selected_photos (session_id, photo_id) VALUES (%s, %s)',
                       (self.scope_id, self.resource_id))
            db.execute('INSERT INTO attendance.photo_objects '
                       '(photo_id, session_id, container, object_id, etag, stored_at, stored_by, correlation_id) '
                       "VALUES (%s, %s, 'synthetic-private', %s, %s, to_timestamp(%s), 'synthetic-teacher', 'synthetic-trace')",
                       (replaced, self.scope_id, replaced, 'a' * 32, self.clock()))
            db.execute('UPDATE attendance.selected_photos SET photo_id = %s WHERE session_id = %s',
                       (replaced, self.scope_id))
        job = self.plan()
        self.run_job(job)
        self.expire()
        self.assertEqual(self.run_job(job), 'metadata_deleted')
        self.assertEqual(self.rows('SELECT photo_id FROM attendance.selected_photos WHERE session_id = %s',
                                   (self.scope_id,)), [{'photo_id': replaced}])
        self.resource_id = replaced
        self.fake = SwiftHTTPFake(self.clock)
        self.swift = SwiftExpiry(self.fake, container='synthetic-private', clock=self.clock)
        self.worker.swift = self.swift
        job = self.plan()
        self.run_job(job)
        self.expire()
        self.assertEqual(self.run_job(job), 'metadata_deleted')
        self.assertEqual(self.rows('SELECT photo_id FROM attendance.selected_photos WHERE session_id = %s',
                                   (self.scope_id,)), [])


@unittest.skipUnless(ENABLED, 'PostgreSQL opt-in: make test-postgresql')
class RetentionMigrationTests(unittest.TestCase):
    def test_upgrade_preserves_legacy_rows_and_checksums_and_retry(self):
        with TemporaryPostgres() as cluster:
            cluster.sql('CREATE DATABASE retention_upgrade')
            cluster.env['PGDATABASE'] = 'retention_upgrade'
            with patch.dict(os.environ, cluster.env, clear=True):
                migrate.apply('retention_upgrade', cluster.bins['psql'], migrate.MIGRATIONS[:8])
            cluster.sql("BEGIN;\n\\ir '" + str(ROOT / 'tests/fixtures/postgresql/base.sql') + "'\nCOMMIT;")
            prior = cluster.sql('SELECT * FROM cirrus_migrations.history ORDER BY event_id')
            original = migrate.file_sql

            def broken(name):
                sql, checksum = original(name)
                return (sql + '\nSELECT missing_column;', checksum) if name == migrate.MIGRATIONS[8] else (sql, checksum)

            with patch.dict(os.environ, cluster.env, clear=True), patch.object(migrate, 'file_sql', side_effect=broken):
                with self.assertRaisesRegex(RuntimeError, '005_synthetic_retention'):
                    migrate.apply('retention_upgrade', cluster.bins['psql'])
            self.assertEqual(cluster.sql('SELECT * FROM cirrus_migrations.history ORDER BY event_id'), prior)
            self.assertEqual(cluster.sql("SELECT to_regclass('students.retention_jobs') IS NULL").strip(), 't')
            with patch.dict(os.environ, cluster.env, clear=True):
                migrate.apply('retention_upgrade', cluster.bins['psql'])
                migrate.apply('retention_upgrade', cluster.bins['psql'])
            self.assertEqual(cluster.sql('SELECT * FROM cirrus_migrations.history WHERE event_id <= 8 ORDER BY event_id'), prior)
            for owner, table in (('students', 'reference_objects'), ('attendance', 'photo_objects')):
                self.assertEqual(cluster.sql(f'SELECT count(*) FROM {owner}.{table}').strip(), '1')
                self.assertEqual(cluster.sql(f'SELECT count(*) FROM {owner}.retention_jobs').strip(), '0')
            self.assertEqual(cluster.sql('SELECT count(*) FROM cirrus_migrations.history').strip(), str(len(migrate.MIGRATIONS)))

    def test_owner_roles_and_public_cannot_touch_other_service(self):
        with TemporaryPostgres() as cluster:
            cluster.sql('CREATE ROLE retention_students; CREATE ROLE retention_attendance; '
                        'GRANT USAGE ON SCHEMA students TO retention_students; '
                        'GRANT USAGE ON SCHEMA attendance TO retention_attendance; '
                        'GRANT SELECT, INSERT, UPDATE ON students.retention_jobs TO retention_students; '
                        'GRANT SELECT, INSERT, UPDATE ON attendance.retention_jobs TO retention_attendance;')
            for role, owner, foreign in (('retention_students', 'students', 'attendance'),
                                          ('retention_attendance', 'attendance', 'students')):
                result = cluster.sql(f"""SET ROLE {role};
                    SELECT count(*) FROM {owner}.retention_jobs;
                    DO $$ BEGIN
                        BEGIN EXECUTE 'SELECT 1 FROM {foreign}.retention_jobs';
                            RAISE EXCEPTION 'unexpected permission';
                        EXCEPTION WHEN insufficient_privilege THEN NULL; END;
                        BEGIN EXECUTE 'DELETE FROM {owner}.retention_audit';
                            RAISE EXCEPTION 'unexpected permission';
                        EXCEPTION WHEN insufficient_privilege THEN NULL; END;
                    END $$; RESET ROLE;""")
                self.assertEqual(result.strip(), '0')
