"""S03-10 real HTTP/PostgreSQL integration and separate SQL contract checks.

Recognition result data and Swift writes are synthetic adapters. The SQL fixture
tests are independent database contracts, not an event consumer implementation.
"""
import csv
import io
import os
from pathlib import Path
import unittest
import json
import threading
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from hashlib import md5
from http.client import HTTPConnection
from types import SimpleNamespace
from unittest.mock import Mock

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


class IntegratedAttendanceHTTPTests(fixtures.StudentsHTTPFixture):
    """Real service HTTP and PostgreSQL; Recognition data and Swift are synthetic adapters."""
    validator_type = shared.SharedValidator

    def test_official_roster_through_reviewed_http_export(self):
        from infrastructure.swift.http_adapter import WireObjectRef
        from services.attendance.clients import Dependencies, RestClient
        from services.attendance.http import attendance_server
        from services.attendance.photos import PhotoUploadService
        from services.recognition.api import recognition_server
        from tests.test_attendance_service import fixtures as attendance_fixtures
        from tests.test_attendance_upload import IMAGE, multipart
        from tests.test_recognition_api import Repository

        golden_roster, result, review = attendance_fixtures()
        self.students = golden_roster['students']
        self.prepare()
        status, roster = self.request('POST', self.import_path, body=self.roster())
        self.assertEqual(status, 201)
        self.assertEqual(self.request('GET', self.import_path + '/current', actor='teacher')[0], 200)
        teacher = self.validator.identities['teacher']
        grants = set(teacher.module_permissions[self.modules[0]])
        grants.update('attendance.' + action for action in ('create', 'read', 'upload', 'reconcile', 'review', 'finalize', 'export'))
        grants.add('recognition.read')
        self.validator.identities['teacher'] = replace(teacher, module_permissions={self.modules[0]: frozenset(grants)})

        repo = Repository()
        binding = Mock()
        recognition = recognition_server(('127.0.0.1', 0), token_validator=self.validator,
                                         repository=repo, bindings=binding, project_id=fixtures.PROJECT)
        self._serve(recognition)
        students_client = RestClient(f'http://127.0.0.1:{self.server.server_port}/api/v1/students',
                                     lambda: 'teacher', synthetic_http=True)
        recognition_client = RestClient(f'http://127.0.0.1:{recognition.server_port}/api/v1/recognition',
                                        lambda: 'teacher', synthetic_http=True)

        class Writer:
            def upload(self, **kwargs):
                etag = md5(kwargs['content'], usedforsecurity=False).hexdigest()
                return SimpleNamespace(ref=WireObjectRef(kwargs['container'], kwargs['object_id'], etag),
                                       delete_at=kwargs['delete_at'])

        upload = PhotoUploadService(connect=self.connect, writer=Writer(), project_id=fixtures.PROJECT,
                                    container='synthetic-private', max_photo_bytes=1048576, retention_seconds=3600)
        attendance = attendance_server(('127.0.0.1', 0), self.connect, self.validator,
                                       Dependencies(students_client, recognition_client),
                                       project_id=fixtures.PROJECT, upload_service=upload)
        self._serve(attendance)

        def request(method, path, body=None, *, actor='teacher', key='synthetic-key', content_type='application/json'):
            headers = {'X-Correlation-ID': fixtures.TRACE, 'Idempotency-Key': key}
            if actor is not None:
                headers['Authorization'] = 'Bearer ' + actor
            if body is not None:
                headers['Content-Type'] = content_type
                if not isinstance(body, bytes):
                    body = json.dumps(body)
            with closing(HTTPConnection('127.0.0.1', attendance.server_port, timeout=10)) as conn:
                conn.request(method, '/api/v1/attendance' + path, body, headers)
                response = conn.getresponse()
                raw = response.read()
                return response.status, raw.decode() if response.getheader('Content-Type', '').startswith('text/csv') else json.loads(raw)

        def error(result, status, code):
            self.assertEqual(result, (status, {'code': code, 'correlation_id': fixtures.TRACE}))

        selection = {'module_id': self.modules[0], 'snapshot_id': roster['snapshot_id'], 'roster_version': 1}
        for actor in (None, 'invalid-token'):
            error(request('POST', '/sessions', selection, actor=actor), 401, 'unauthenticated')
        for actor in ('other-project', 'wrong-module', 'empty', 'student'):
            error(request('POST', '/sessions', selection, actor=actor), 403, 'forbidden')
        status, session = request('POST', '/sessions', selection, key='create')
        self.assertEqual(status, 201, session)
        path = '/sessions/' + session['session_id']
        ctype, photo_body = multipart(('Content-Disposition: form-data; name="file"; filename="synthetic.png"\r\nContent-Type: image/png', IMAGE))
        status, first = request('POST', path + '/photos', photo_body, key='upload-first', content_type=ctype)
        self.assertEqual(status, 201, first)
        status, photo = request('POST', path + '/photos', photo_body, key='upload', content_type=ctype)
        self.assertEqual(status, 201, photo)
        self.assertEqual(request('POST', path + '/photos', photo_body, key='upload-first', content_type=ctype), (201, first))
        result.update(session_id=session['session_id'], snapshot_id=roster['snapshot_id'],
                      photo_id=first['photo_id'], correlation_id=fixtures.TRACE)
        repo.result = result
        binding.resolve.return_value = dict(session_id=session['session_id'], photo_id=first['photo_id'],
                                            snapshot_id=roster['snapshot_id'], roster_version=1,
                                            correlation_id=fixtures.TRACE, module_id=self.modules[0],
                                            owner_id=teacher.subject_id)  # #198: Attendance sends the owner to services.
        reconcile = {'recognition_result_id': result['result_id'], 'expected_revision': 3}
        error(request('POST', path + '/reconciliations', reconcile, key='stale-photo'), 409, 'conflict')
        result['photo_id'] = photo['photo_id']
        binding.resolve.return_value['photo_id'] = photo['photo_id']
        error(request('POST', path + '/reconciliations', dict(reconcile, expected_revision=2),
                      key='stale-revision'), 412, 'precondition_failed')
        review.update(snapshot_id=roster['snapshot_id'], recognition_result_id=result['result_id'], expected_revision=4)
        error(request('POST', path + '/finalizations', {'review_id': 'missing', 'expected_revision': 3,
                                                        'reason': 'Synthetic premature attempt'}), 409, 'conflict')
        self.assertEqual(request('POST', path + '/reconciliations', reconcile, key='reconcile')[0], 200)
        self.assertEqual(request('POST', path + '/reconciliations', reconcile, key='reconcile')[0], 200)
        altered = deepcopy(result)
        altered['detections'][0]['assessment'] = 'unknown'
        altered['detections'][0]['candidates'] = []
        repo.result = altered
        error(request('POST', path + '/reconciliations', dict(reconcile, expected_revision=4),
                      key='conflicting-result'), 409, 'conflict')
        repo.result = result
        status, reviewed = request('POST', path + '/reviews', review, key='review')
        self.assertEqual(status, 201, reviewed)
        final = {'review_id': reviewed['review_id'], 'expected_revision': reviewed['revision'], 'reason': 'Synthetic human review'}
        status, finalized = request('POST', path + '/finalizations', final, key='final')
        self.assertEqual(status, 201, finalized)
        before_export = request('GET', path + '/export')
        self.assertEqual(before_export[0], 200)
        with self.connect() as db:
            before = {table: db.execute(f'SELECT count(*) AS n FROM attendance.{table}').fetchone()['n']
                      for table in ('finalizations', 'finalization_outbox', 'audit_log', 'mutation_receipts', 'outbox')}
        self.assertEqual(before, {'finalizations': 1, 'finalization_outbox': 1, 'audit_log': 5,
                                  'mutation_receipts': 4, 'outbox': 2})
        self.assertEqual(request('POST', path + '/finalizations', final, key='final'), (201, finalized))
        self.assertEqual(request('POST', path + '/reconciliations', reconcile, key='reconcile')[0], 200)
        error(request('POST', path + '/finalizations', final, key='final-replay'), 409, 'conflict')
        error(request('POST', path + '/reconciliations', reconcile, key='reconcile-replay'), 409, 'conflict')
        error(request('POST', path + '/reviews', review, key='review-replay'), 409, 'conflict')
        with self.connect() as db:
            self.assertEqual({table: db.execute(f'SELECT count(*) AS n FROM attendance.{table}').fetchone()['n']
                              for table in before}, before)
        status, csv_output = request('GET', path + '/export')
        self.assertEqual(status, 200)
        self.assertEqual((status, csv_output), before_export)
        self.assertEqual(csv_output, (ROOT / 'tests/fixtures/attendance/expected-reviewed.csv').read_text())
        exported = list(csv.DictReader(io.StringIO(csv_output)))
        self.assertEqual([(row['student_id'], row['student_name']) for row in exported],
                         [(row['student_id'], row['student_name']) for row in self.students])
        self.assertEqual(len(exported), len({row['student_id'] for row in exported}))
        self.assertEqual([row['status'] for row in exported], ['P', 'P', 'A', 'P', 'P', 'A'])
        with self.connect() as db:
            for table in ('finalizations', 'finalization_outbox'):
                self.assertEqual(db.execute(f'SELECT count(*) AS n FROM attendance.{table} WHERE session_id=%s',
                                            (session['session_id'],)).fetchone()['n'], 1)
            self.assertEqual(db.execute('SELECT count(*) AS n FROM attendance.outbox').fetchone()['n'], 2)
            self.assertEqual(db.execute('SELECT count(*) AS n FROM attendance.mutation_receipts').fetchone()['n'], 4)
            # Each authorized CSV download appends its own export audit.
            self.assertEqual(db.execute('SELECT count(*) AS n FROM attendance.audit_log').fetchone()['n'], 6)

    def _serve(self, server):
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)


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
