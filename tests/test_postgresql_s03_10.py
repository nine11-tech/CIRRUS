"""S03-10 available boundaries: real Students HTTP/PostgreSQL and SQL export.

Attendance SQL fixture tests are database contracts, not an Attendance API or
event consumer implementation. All writes use the existing isolated cluster.
"""
import csv
import io
import os
from pathlib import Path
import unittest

from scripts.checks.postgresql import TemporaryPostgres, PostgresError
from tests import test_postgresql_students as fixtures
from tests import test_postgresql_students_auth as shared

ROOT = Path(__file__).resolve().parents[1]
SQL = ROOT / 'tests/fixtures/postgresql'
FINALIZE = """INSERT INTO attendance.finalizations
 (finalization_id, session_id, result_id, review_id, finalized_by, finalized_at, reason, correlation_id)
 VALUES ('synthetic-final', 'synthetic-session', 'synthetic-result-1', 'synthetic-review',
 'synthetic-finalizer', '2026-01-01T10:01:00Z', 'Synthetic human review', 'synthetic-correlation');"""


class OfficialRosterHTTPTests(fixtures.StudentsHTTPFixture):
    validator_type = shared.SharedValidator

    def test_provenance_retries(self):
        self.prepare()
        self.students[0]['student_name'] = 'Synthetic Official Zeta'
        self.students[1]['student_name'] = 'Synthetic Official Alpha'
        status, snapshot = self.request('POST', self.import_path, body=self.roster())
        self.assertEqual(status, 201)
        self.assertEqual(snapshot['students'], self.students)
        self.assertEqual(snapshot['source_id'], self.source)
        self.assertEqual(snapshot['roster_version'], 1)
        self.assertEqual(snapshot['module_id'], self.modules[0])
        before = self.counts()
        for _ in range(3):
            self.assertEqual(self.request('POST', self.import_path, body=self.roster()), (201, snapshot))
        self.error(self.request('POST', self.import_path, body=self.roster(), key='synthetic-stale'),
                   412, 'precondition_failed')
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.request('GET', self.import_path + '/current', actor='teacher'),
                         (200, dict(snapshot, official=True, current=True)))
        with self.connect() as db:
            rows = db.execute('SELECT student_id, student_name FROM students.roster_rows '
                              'WHERE snapshot_id = %s ORDER BY roster_position',
                              (snapshot['snapshot_id'],)).fetchall()
        self.assertEqual(rows, self.students)

    def test_denied_scope(self):
        self.prepare()
        before = self.database_calls
        for actor, status in ((None, 401), ('invalid-token', 401), ('wrong-module', 403),
                              ('other-project', 403), ('empty', 403)):
            self.error(self.request('GET', self.import_path + '/current', actor=actor),
                       status, 'unauthenticated' if status == 401 else 'forbidden')
        self.assertEqual(self.database_calls, before)

    def test_duplicate_rollback(self):
        self.prepare()
        before = self.counts()
        duplicate = self.roster(students=[self.students[0], self.students[0]])
        self.error(self.request('POST', self.import_path, body=duplicate), 422, 'validation_error')
        self.assertEqual(self.counts(), before)
        self.assertEqual(self.request('POST', self.import_path, body=self.roster())[0], 201)


@unittest.skipUnless(os.environ.get('CIRRUS_POSTGRES_TESTS') == '1',
                     'PostgreSQL opt-in: make test-postgresql')
class ReviewedDatabaseExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cluster = TemporaryPostgres()
        cls.cluster.__enter__()
        cls.addClassCleanup(cls.cluster.__exit__, None, None, None)

    def setUp(self):
        self.db = self.cluster.session()
        self.addCleanup(self.db.close)
        self.db.execute('BEGIN;')
        # Execute the existing SQL fixtures intact: reasons may contain semicolons.
        self.db.execute((SQL / 'base.sql').read_text())
        self.db.execute('SET CONSTRAINTS ALL IMMEDIATE;')
        self.db.execute('SET CONSTRAINTS ALL DEFERRED;')

    def review(self):
        self.db.execute((SQL / 'review.sql').read_text())
        self.db.execute('SET CONSTRAINTS ALL IMMEDIATE;')
        self.db.execute('SET CONSTRAINTS ALL DEFERRED;')

    def rejected(self, statement, sqlstate):
        self.db.execute('SAVEPOINT rejected;')
        with self.assertRaises(PostgresError) as error:
            self.db.execute(statement)
        self.assertEqual(error.exception.sqlstate, sqlstate)
        self.db.execute('ROLLBACK TO SAVEPOINT rejected;')

    def test_reviewed_csv_matches_golden_and_preserves_each_official_row(self):
        self.assertEqual(self.db.execute('SELECT count(*) FROM attendance.final_decisions;'), '0')
        self.review()
        self.db.execute(FINALIZE)
        self.db.execute('SET CONSTRAINTS ALL IMMEDIATE;')
        actual = self.db.execute('COPY (SELECT student_id, student_name, status '
                                 'FROM attendance.final_decisions ORDER BY roster_position) '
                                 'TO STDOUT WITH (FORMAT CSV, HEADER);') + '\n'
        self.assertEqual(actual, (ROOT / 'tests/fixtures/attendance/expected-reviewed.csv').read_text())
        rows = list(csv.DictReader(io.StringIO(actual)))
        self.assertEqual(len(rows), 6)
        self.assertEqual(len({r['student_id'] for r in rows}), 6)
        self.assertEqual(len({r['student_name'] for r in rows}), 6)
        self.assertEqual([r['status'] for r in rows], ['P', 'P', 'A', 'P', 'P', 'A'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM attendance.decision_audit;'), '6')
        self.rejected(FINALIZE.replace('synthetic-final\'', 'synthetic-final-2\''), '23505')
        self.assertEqual(self.db.execute('SELECT count(*) FROM attendance.finalizations;'), '1')
        self.assertEqual(self.db.execute('SELECT count(*) FROM attendance.decision_audit;'), '6')

    def test_duplicate_event_and_session_fail_and_transaction_remains_usable(self):
        for table, columns in (
            ('sessions', 'session_id, snapshot_id, created_by, correlation_id'),
            ('recognition_results', 'result_id, session_id, job_id, event_id, schema_version, '
             'outcome, detection_count, correlation_id'),
        ):
            self.rejected(f'INSERT INTO attendance.{table} ({columns}) '
                          f'SELECT {columns} FROM attendance.{table};', '23505')
        # A distinct result ID still cannot reuse the event ID.
        self.rejected("INSERT INTO attendance.recognition_results "
                      "(result_id, session_id, job_id, event_id, schema_version, outcome, detection_count, correlation_id) "
                      "SELECT 'synthetic-replayed', session_id, 'synthetic-other-job', event_id, schema_version, "
                      "outcome, detection_count, correlation_id FROM attendance.recognition_results;", '23505')
        self.assertEqual(self.db.execute('SELECT count(*) FROM attendance.sessions;'), '1')
        self.assertEqual(self.db.execute('SELECT count(*) FROM attendance.recognition_results;'), '1')
        self.assertEqual(self.db.execute('SELECT count(*) FROM attendance.decision_audit;'), '0')
        self.rejected(FINALIZE, '23503')
        self.review()
        self.db.execute(FINALIZE)
        self.db.execute('SET CONSTRAINTS ALL IMMEDIATE;')
        self.db.execute('ROLLBACK;')
        for table in ('sessions', 'recognition_results', 'finalizations', 'decision_audit'):
            self.assertEqual(self.db.execute(f'SELECT count(*) FROM attendance.{table};'), '0')
