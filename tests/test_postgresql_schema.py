"""SQLSTATE-based positive/failure tests against an exclusively owned cluster."""
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests/fixtures/postgresql'
SPEC = importlib.util.spec_from_file_location('postgresql_check', ROOT / 'scripts/checks/postgresql.py')
postgresql = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(postgresql)

FINALIZE = """INSERT INTO attendance.finalizations
 (finalization_id, session_id, result_id, review_id, finalized_by, finalized_at, reason, correlation_id)
 VALUES ('synthetic-final', 'synthetic-session', 'synthetic-result-1', 'synthetic-review',
 'synthetic-finalizer', '2026-01-01T10:01:00Z', 'Human-reviewed synthetic finalization', 'synthetic-correlation');"""

VERSIONED_RESULT = """INSERT INTO attendance.recognition_results
 (result_id, session_id, job_id, schema_version, outcome, detection_count, correlation_id)
 VALUES ('versioned-result', 'synthetic-session', 'versioned-job', {version},
 'completed', 0, 'synthetic-correlation');"""


class MigrationPolicyTests(unittest.TestCase):
    def test_runtime_migration_keeps_typed_service_local_storage(self):
        sql = (ROOT / 'database/migrations/attendance/003_service_runtime.sql').read_text()
        sql = re.sub(r'--[^\n]*', '', sql)
        self.assertEqual(set(re.findall(r'REFERENCES\s+(\w+)\.', sql, re.I)), {'attendance'})
        self.assertNotRegex(sql.lower(), r'\b(?:bytea|oid|jsonb?|vector)\b|\b(?:real|double precision)\s*\[\]')

    def test_only_service_local_foreign_keys(self):
        # Guard the architectural boundary even when PostgreSQL is unavailable.
        for service in ('students', 'attendance'):
            sql = (ROOT / f'database/migrations/{service}/001_initial.sql').read_text()
            sql = re.sub(r'--[^\n]*', '', sql)
            references = re.findall(r'REFERENCES\s+(\w+)\.', sql, re.I)
            self.assertTrue(references)
            self.assertEqual(set(references), {service})
            self.assertNotRegex(sql.lower(), r'\b(?:bytea|oid|jsonb?|vector)\b|\b(?:real|double precision)\s*\[\]')


@unittest.skipUnless(os.environ.get('CIRRUS_POSTGRES_TESTS') == '1',
                     'PostgreSQL integration opt-in: make test-postgresql (own temporary cluster)')
class PostgreSQLSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cluster = postgresql.TemporaryPostgres()
        try:
            cls.cluster.__enter__()
        except subprocess.CalledProcessError as error:
            raise RuntimeError(f'PostgreSQL cluster/migration failed: {error.stderr}') from error
        cls.addClassCleanup(cls.cluster.__exit__, None, None, None)

    def run_sql(self, extra, review=False):
        sql = 'BEGIN;\n' + (FIXTURES / 'base.sql').read_text()
        if review:
            sql += (FIXTURES / 'review.sql').read_text()
        sql += '\n' + extra + '\nSET CONSTRAINTS ALL IMMEDIATE;\nROLLBACK;\n'
        try:
            return self.cluster.sql(sql).strip()
        except subprocess.CalledProcessError as error:
            self.fail(error.stderr)

    def rejected(self, statement, state='23514', review=False):
        self.run_sql(f"""DO $test$ BEGIN
          BEGIN
            {statement}
            SET CONSTRAINTS ALL IMMEDIATE;
            RAISE EXCEPTION 'Expected rejection did not occur';
          EXCEPTION WHEN SQLSTATE '{state}' THEN NULL;
          END;
        END; $test$;""", review=review)

    def test_fresh_database_tables_constraints_and_ownership(self):
        self.assertEqual(self.cluster.sql("""SELECT count(*) FROM information_schema.tables
            WHERE table_schema IN ('students', 'attendance') AND table_type = 'BASE TABLE';""").strip(), '35')
        # S03-01 adds seven normalized runtime tables; the no-JSON policy below stays intact.
        self.assertEqual(self.cluster.sql("""SELECT count(*) FROM information_schema.tables
            WHERE table_schema='attendance' AND table_name IN
            ('mutation_receipts','result_receipts','review_drafts','draft_decisions',
             'draft_resolutions','audit_log','finalization_outbox','selected_photos',
             'recognition_event_receipts');""").strip(), '9')
        self.assertEqual(self.cluster.sql("""SELECT count(*) FROM pg_constraint c
            JOIN pg_class a ON a.oid=c.conrelid JOIN pg_class b ON b.oid=c.confrelid
            WHERE c.contype='f' AND a.relnamespace<>b.relnamespace
            AND a.relnamespace IN ('students'::regnamespace, 'attendance'::regnamespace);""").strip(), '0')

    def test_valid_students_modules_enrollment_and_object_reference(self):
        self.assertEqual(self.run_sql("""SELECT count(*) FROM students.enrollments e
            JOIN students.students s USING (student_id) JOIN students.modules m USING (module_id)
            WHERE e.state='enrolled';"""), '6')

    def test_recognition_compatible_versions_preserved_exactly(self):
        for version in ('1.0.0', '1.1.0', '1.10.0', '1.0.1', '1.0001.02', '1.1234567.123456'):
            with self.subTest(version=version):
                inserted = VERSIONED_RESULT.format(version=f"'{version}'")
                self.assertEqual(self.run_sql(inserted + """
                    SELECT schema_version FROM attendance.recognition_results
                    WHERE result_id='versioned-result';"""), version)

    def test_recognition_incompatible_and_malformed_versions_rejected(self):
        for version in ('2.0.0', '0.9.0', '1.1', 'v1.1.0', '1.x.0', '', '1.1.0-beta',
                        '1.1.0-rc1', '1.1.0+build', ' 1.1.0', '1.1.0 ', '1.1.0\t',
                        '1.1.0\n', '\n1.1.0', '1.1\n.0', '1.1.0\r\n', '1.١.0'):
            with self.subTest(version=version):
                self.rejected(VERSIONED_RESULT.format(version=f"'{version}'"), '23514')

    def test_recognition_null_version_rejected(self):
        self.rejected(VERSIONED_RESULT.format(version='NULL'), '23502')

    def test_recognition_missing_version_rejected(self):
        self.rejected("""INSERT INTO attendance.recognition_results
            (result_id, session_id, job_id, outcome, detection_count, correlation_id)
            VALUES ('versioned-result', 'synthetic-session', 'versioned-job',
            'completed', 0, 'synthetic-correlation');""", '23502')

    def test_recognition_long_compatible_versions_preserved_exactly(self):
        # Kafka's compatible-consumer policy has no 16-character ceiling.
        for version in ('1.12345678.123456', '1.123456789.123456789',
                        '1.' + '0' * 64 + '.0002'):
            with self.subTest(version=version):
                self.assertGreater(len(version), 16)
                inserted = VERSIONED_RESULT.format(version=f"'{version}'")
                self.assertEqual(self.run_sql(inserted + """
                    SELECT schema_version FROM attendance.recognition_results
                    WHERE result_id='versioned-result';"""), version)

    def test_identifiers_and_required_fields(self):
        for bad_id in ('bad id', 'éleve', '-first', 'x' * 65):
            state = '22001' if len(bad_id) > 64 else '23514'
            self.rejected(f"INSERT INTO students.students (student_id,student_name) VALUES ('{bad_id}','Synthetic');", state)
        self.rejected("INSERT INTO students.students (student_id,student_name) VALUES ('synthetic-new',NULL);", '23502')
        self.rejected("INSERT INTO students.enrollments VALUES ('synthetic-module','SYN-003','invalid',CURRENT_TIMESTAMP);")

    def test_duplicate_student_enrollment_and_roster_records(self):
        for statement in (
            "INSERT INTO students.students VALUES ('SYN-001', 'Duplicate', CURRENT_TIMESTAMP);",
            "INSERT INTO students.modules VALUES ('synthetic-module', 'Duplicate', CURRENT_TIMESTAMP);",
            "INSERT INTO students.enrollments VALUES ('synthetic-module', 'SYN-001', 'enrolled', CURRENT_TIMESTAMP);",
            "INSERT INTO students.roster_rows VALUES ('synthetic-roster', 'SYN-001', 2, 'Duplicate');",
            "INSERT INTO students.roster_snapshots VALUES ('duplicate-version', 'synthetic-module', 1, 'synthetic-source', CURRENT_TIMESTAMP, 'synthetic-admin', 'synthetic-correlation', 1);",
            "INSERT INTO attendance.proposals VALUES ('synthetic-session', 'synthetic-result-1', 'synthetic-roster', 'SYN-001', 'P');",
        ):
            with self.subTest(statement=statement):
                self.rejected(statement, '23505')

    def test_invalid_foreign_keys_and_outside_roster_decisions(self):
        self.rejected("INSERT INTO students.enrollments VALUES ('missing', 'SYN-001', 'enrolled', CURRENT_TIMESTAMP);", '23503')
        self.rejected("INSERT INTO students.enrollments VALUES ('synthetic-module', 'missing', 'enrolled', CURRENT_TIMESTAMP);", '23503')
        self.rejected("INSERT INTO attendance.proposals VALUES ('synthetic-session', 'synthetic-result-1', 'synthetic-roster', 'outsider', 'P');", '23503')
        self.rejected("INSERT INTO attendance.review_decisions VALUES ('synthetic-review', 'synthetic-roster', 'outsider', 'P', 'Synthetic reason');", '23503', review=True)

    def test_snapshot_order_names_survive_reference_changes(self):
        result = self.run_sql("""SELECT students.bind_verified_actor('synthetic-admin', 'synthetic-reference-change');
        UPDATE students.students SET student_name='Synthetic renamed' WHERE student_id='SYN-003';
            UPDATE students.enrollments SET state='withdrawn' WHERE student_id='SYN-003';
            SELECT string_agg(student_id || ':' || student_name, ',' ORDER BY roster_position)
            FROM attendance.roster_rows;""")
        self.assertTrue(result.startswith('SYN-003:Synthetic Student Gamma,SYN-001:Synthetic Student Alpha,'))

    def test_snapshot_mutation_extra_and_missing_rows_rejected(self):
        for service in ('students', 'attendance'):
            with self.subTest(service=service):
                self.rejected(f"UPDATE {service}.roster_rows SET student_name='Changed';")
                self.rejected(f"DELETE FROM {service}.roster_rows;")
                self.rejected(f"UPDATE {service}.roster_snapshots SET roster_version=2;")
                self.rejected(f"INSERT INTO {service}.roster_rows VALUES ('synthetic-roster', 'SYN-003', 7, 'Extra');")
        self.rejected("""INSERT INTO students.roster_snapshots VALUES
            ('incomplete-roster', 'synthetic-module', 2, 'synthetic-source', CURRENT_TIMESTAMP,
             'synthetic-admin', 'synthetic-correlation', 2);
            INSERT INTO students.roster_rows VALUES ('incomplete-roster', 'SYN-001', 1, 'Synthetic');""")
        self.rejected("""INSERT INTO attendance.roster_snapshots
            (snapshot_id,module_id,roster_version,source_id,captured_at,copied_by,correlation_id,row_count)
            VALUES ('incomplete-roster','synthetic-module',2,'synthetic-source',CURRENT_TIMESTAMP,
             'synthetic-worker','synthetic-correlation',2);
            INSERT INTO attendance.roster_rows VALUES ('incomplete-roster','SYN-001',1,'Synthetic');""")

    def test_proposals_cannot_create_absence_and_unreviewed_finalization_fails(self):
        self.rejected("INSERT INTO attendance.proposals VALUES ('synthetic-session', 'synthetic-result-1', 'synthetic-roster', 'SYN-003', 'A');")
        self.rejected(FINALIZE, '23503')
        self.assertEqual(self.run_sql('SELECT count(*) FROM attendance.final_decisions;'), '0')
        self.assertEqual(self.run_sql('SELECT state FROM attendance.session_states;'), 'review_required')

    def test_reviewed_state_distinct_from_finalized(self):
        self.assertEqual(self.run_sql('SELECT state FROM attendance.session_states;', review=True), 'reviewed')
        self.assertEqual(self.run_sql('SELECT count(*) FROM attendance.final_decisions;', review=True), '0')
        self.assertEqual(self.run_sql(FINALIZE + 'SELECT state FROM attendance.session_states;', review=True), 'finalized')

    def test_final_pa_order_matches_s01_02(self):
        self.assertEqual(self.run_sql(FINALIZE + """SELECT string_agg(student_id || ':' || status, ',' ORDER BY roster_position)
            FROM attendance.final_decisions;""", review=True), 'SYN-003:P,SYN-001:P,SYN-006:A,SYN-002:P,SYN-005:P,SYN-004:A')

    def test_finalization_is_unique_per_session(self):
        self.rejected(FINALIZE + FINALIZE.replace("'synthetic-final'", "'synthetic-final-2'"), '23505', review=True)

    def test_correction_before_finalization_preserves_before_after(self):
        correction = (FIXTURES / 'review.sql').read_text().replace("'synthetic-review'", "'synthetic-review-2'")
        correction = correction.replace('SET revision = 3', 'SET revision = 4').replace("'synthetic-roster', 3,", "'synthetic-roster', 4,")
        correction = correction.replace('10:00:00', '10:00:30').replace("'SYN-001', 'P',", "'SYN-001', 'A',")
        self.assertEqual(self.run_sql("SET CONSTRAINTS ALL IMMEDIATE; SET CONSTRAINTS ALL DEFERRED;" + correction + """
            SELECT previous_decision || ':' || proposed_status || ':' || decided_status
            FROM attendance.decision_audit WHERE review_id='synthetic-review-2' AND student_id='SYN-001';
            """, review=True), 'P:P:A')

    def test_reviewed_proposals_and_flags_cannot_be_extended(self):
        self.rejected("INSERT INTO attendance.review_flags VALUES ('synthetic-session','synthetic-result-1','extra-flag');", review=True)

    def test_invalid_status_blank_reason_and_duplicate_decision(self):
        for status, reason in (('X', 'Synthetic reason'), ('A', '   ')):
            fixture = (FIXTURES / 'review.sql').read_text().replace(
                "'SYN-006', 'A', 'Absence explicitly confirmed by synthetic roll call'",
                f"'SYN-006', '{status}', '{reason}'")
            self.rejected(fixture)
        self.rejected("INSERT INTO attendance.review_decisions VALUES ('synthetic-review', 'synthetic-roster', 'SYN-001', 'P', 'Duplicate');", '23505', review=True)

    def test_missing_individual_absence_blocks_review(self):
        fixture = (FIXTURES / 'review.sql').read_text().replace(
            " ('synthetic-review', 'synthetic-roster', 'SYN-006', 'A', 'Absence explicitly confirmed by synthetic roll call'),\n", '')
        self.rejected(fixture)

    def test_unresolved_flag_blocks_review(self):
        fixture = (FIXTURES / 'review.sql').read_text().replace(
            " ('synthetic-review', 'synthetic-session', 'synthetic-result-1', 'synthetic-roster', 'face-unknown', 'SYN-002', 'Unknown manually identified'),\n", '')
        self.rejected(fixture)

    def test_explicit_exclusion_resolves_flag(self):
        fixture = (FIXTURES / 'review.sql').read_text().replace("'face-unknown', 'SYN-002'", "'face-unknown', NULL")
        self.assertEqual(self.run_sql(fixture + FINALIZE + 'SELECT count(*) FROM attendance.final_decisions;'), '6')

    def test_failed_incomplete_and_no_face_result(self):
        # Add a new result because result references themselves are immutable.
        for outcome, count in (('failed', 0), ('incomplete', 4), ('completed', 0)):
            extra = f"""INSERT INTO attendance.recognition_results
              (result_id,session_id,job_id,schema_version,outcome,detection_count,received_at,correlation_id)
              VALUES ('new-result','synthetic-session','new-job','1.0.0','{outcome}',{count},'2026-01-01T09:55:00Z','synthetic-correlation');
              UPDATE attendance.sessions SET current_result_id='new-result', revision=3;
              INSERT INTO attendance.proposals SELECT session_id,'new-result',snapshot_id,student_id,proposed_status
              FROM attendance.proposals WHERE result_id='synthetic-result-1';
            """
            fixture = (FIXTURES / 'review.sql').read_text().split('INSERT INTO attendance.review_resolutions')[0]
            fixture = fixture.replace("SET revision = 3", "SET revision = 4").replace("'synthetic-roster', 3,", "'synthetic-roster', 4,").replace('synthetic-result-1', 'new-result')
            with self.subTest(outcome=outcome, count=count):
                self.rejected(extra + fixture)
            if outcome == 'completed':
                verified = fixture.replace('reason, correlation_id)', 'reason, no_faces_reason, correlation_id)').replace(
                    "'Explicit synthetic human review', 'synthetic-correlation'", "'Explicit synthetic human review', 'Manual synthetic verification', 'synthetic-correlation'")
                self.assertEqual(self.run_sql(extra + verified + "SELECT state FROM attendance.session_states;"), 'reviewed')

    def test_new_result_invalidates_old_review(self):
        self.rejected("""INSERT INTO attendance.recognition_results
            (result_id,session_id,job_id,schema_version,outcome,detection_count,correlation_id)
            VALUES ('late-result','synthetic-session','late-job','1.0.0','completed',0,'synthetic-correlation');
            UPDATE attendance.sessions SET current_result_id='late-result', revision=4;
            """ + FINALIZE, review=True)

    def test_finalized_evidence_and_session_are_immutable(self):
        for change in (
            'UPDATE attendance.review_decisions SET status=\'A\';',
            'DELETE FROM attendance.finalizations;',
            'UPDATE attendance.sessions SET revision=4;',
            "INSERT INTO attendance.recognition_results (result_id,session_id,job_id,schema_version,outcome,detection_count,correlation_id) VALUES ('late','synthetic-session','late-job','1.0.0','completed',0,'synthetic-correlation');",
        ):
            with self.subTest(change=change):
                self.rejected(FINALIZE + change, review=True)

    def test_audit_actor_time_reason_before_after_and_trace(self):
        self.assertEqual(self.run_sql("""SELECT count(*) FROM attendance.decision_audit
            WHERE actor_id='synthetic-reviewer' AND occurred_at='2026-01-01T10:00:00Z'
            AND correlation_id='synthetic-correlation' AND review_id='synthetic-review'
            AND snapshot_id='synthetic-roster' AND result_id='synthetic-result-1'
            AND reason IS NOT NULL AND decided_status IN ('P','A');""", review=True), '6')
        fixture = (FIXTURES / 'review.sql').read_text()
        self.rejected(fixture.replace("'synthetic-reviewer'", 'NULL'), '23502')
        self.rejected(fixture.replace("'2026-01-01T10:00:00Z'", "'2026-01-01T09:00:00Z'"))
        self.rejected(fixture.replace("'synthetic-correlation'", 'NULL'), '23502')
        self.rejected(FINALIZE.replace('10:01:00', '09:59:00'), review=True)

    def test_no_binary_embedding_or_generic_payload_columns(self):
        self.assertEqual(self.cluster.sql("""SELECT count(*) FROM information_schema.columns
            WHERE table_schema IN ('students','attendance') AND
            (udt_name IN ('bytea','oid','json','jsonb','vector','_float4','_float8')
             OR column_name ~ '(embedding|photo_bytes|image_bytes|payload)');""").strip(), '0')


class PostgreSQLConcurrencyCase(unittest.TestCase):
    """Committed synthetic fixtures in a new, exclusively owned cluster per test."""
    def setUp(self):
        self.cluster = postgresql.TemporaryPostgres()
        self.cluster.__enter__()
        self.addCleanup(self.cluster.__exit__, None, None, None)
        self.cluster.sql('BEGIN;\n' + self.fixture_sql() + '\nCOMMIT;')
        self.a = self.cluster.session()
        self.addCleanup(self.a.close)
        self.b = self.cluster.session()
        self.addCleanup(self.b.close)
        self._observer = None
        self.assertNotEqual(self.a.pid, self.b.pid)

    @property
    def observer(self):
        # In the late-result cases this connection is opened only AFTER A's COMMIT.
        if self._observer is None:
            self._observer = self.cluster.session()
            self.addCleanup(self._observer.close)
            self.assertEqual(len({self.a.pid, self.b.pid, self._observer.pid}), 3)
        return self._observer

    def assert_state(self, session, statement, expected):
        with self.assertRaises(postgresql.PostgresError) as caught:
            session.execute(statement)
        self.assertEqual(caught.exception.sqlstate, expected, str(caught.exception))

    def wait_for_session_lock(self, holder, waiter):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            blocked = self.observer.execute(
                f'SELECT {holder.pid} = ANY(pg_blocking_pids({waiter.pid}));')
            if blocked == 't':
                return
            time.sleep(0.01)
        self.fail('Expected parent-row lock contention was not observed')


@unittest.skipUnless(os.environ.get('CIRRUS_POSTGRES_TESTS') == '1',
                     'PostgreSQL integration opt-in: make test-postgresql (own temporary cluster)')
class PostgreSQLConcurrencyTests(PostgreSQLConcurrencyCase):
    def fixture_sql(self):
        return (FIXTURES / 'base.sql').read_text() + (FIXTURES / 'review.sql').read_text()

    def late_result_after_finalization(self, isolation, expected):
        self.a.execute(f'BEGIN ISOLATION LEVEL {isolation};')
        self.assertEqual(self.a.execute("SELECT state FROM attendance.session_states;"), 'reviewed')
        self.b.execute('BEGIN ISOLATION LEVEL READ COMMITTED;')
        self.b.execute(FINALIZE)
        self.b.execute('COMMIT;')
        state = None
        try:
            self.a.execute(VERSIONED_RESULT.format(version="'1.12345678.123456'"))
        except postgresql.PostgresError as error:
            state = error.sqlstate
            self.assert_state(self.a, 'SELECT 1;', '25P02')
        # An aborted transaction cannot turn COMMIT into a retry of the insertion.
        self.a.execute('COMMIT;')
        persisted = self.observer.execute("SELECT count(*) FROM attendance.recognition_results WHERE result_id='versioned-result';")
        self.assertEqual(self.observer.execute('SELECT count(*) FROM attendance.finalizations;'), '1')
        self.assertEqual((state, persisted), (expected, '0'),
                         f'{isolation}: late insert SQLSTATE={state}, fresh-connection count={persisted}')

    def test_repeatable_read_snapshot_cannot_commit_late_result(self):
        self.late_result_after_finalization('REPEATABLE READ', '40001')

    def test_read_committed_cannot_commit_late_result(self):
        self.late_result_after_finalization('READ COMMITTED', '23514')

    def test_recognition_before_finalization_remains_valid(self):
        self.a.execute('BEGIN ISOLATION LEVEL REPEATABLE READ;')
        self.a.execute(VERSIONED_RESULT.format(version="'1.12345678.123456'"))
        self.a.execute('COMMIT;')
        self.assertEqual(self.observer.execute("SELECT schema_version FROM attendance.recognition_results WHERE result_id='versioned-result';"), '1.12345678.123456')
        self.assertEqual(self.observer.execute('SELECT count(*) FROM attendance.finalizations;'), '0')

    def processing_before_finalization(self, isolation, expected):
        self.a.execute('BEGIN ISOLATION LEVEL READ COMMITTED;')
        self.a.execute(VERSIONED_RESULT.format(version="'1.0.0'"))
        # Accepting a new CURRENT result atomically advances the business revision.
        self.a.execute("UPDATE attendance.sessions SET current_result_id='versioned-result', revision=4;")
        self.b.execute(f'BEGIN ISOLATION LEVEL {isolation};')
        self.assertEqual(self.b.execute('SELECT state FROM attendance.session_states;'), 'reviewed')
        self.b.send(FINALIZE)
        self.wait_for_session_lock(self.a, self.b)
        self.a.execute('COMMIT;')
        with self.assertRaises(postgresql.PostgresError) as caught:
            self.b.receive()
        self.assertEqual(caught.exception.sqlstate, expected, str(caught.exception))
        self.b.execute('COMMIT;')
        self.assertEqual(self.observer.execute('SELECT count(*) FROM attendance.finalizations;'), '0')
        self.assertEqual(self.observer.execute('SELECT state FROM attendance.session_states;'), 'review_required')
        self.assertEqual(self.observer.execute('SELECT current_result_id FROM attendance.sessions;'), 'versioned-result')

    def test_processing_first_invalidates_waiting_read_committed_finalizer(self):
        self.processing_before_finalization('READ COMMITTED', '23514')

    def test_processing_first_invalidates_waiting_repeatable_read_finalizer(self):
        self.processing_before_finalization('REPEATABLE READ', '40001')

    def test_concurrent_finalizations_keep_exactly_one_human_review(self):
        self.a.execute('BEGIN ISOLATION LEVEL READ COMMITTED;')
        self.a.execute(FINALIZE)
        self.b.execute('BEGIN ISOLATION LEVEL READ COMMITTED;')
        self.b.send(FINALIZE.replace("'synthetic-final'", "'synthetic-final-2'"))
        self.wait_for_session_lock(self.a, self.b)
        self.a.execute('COMMIT;')
        with self.assertRaises(postgresql.PostgresError) as caught:
            self.b.receive()
        self.assertEqual(caught.exception.sqlstate, '23505', str(caught.exception))
        self.b.execute('COMMIT;')
        self.assertEqual(self.observer.execute('SELECT count(*) FROM attendance.finalizations;'), '1')
        self.assertEqual(self.observer.execute('SELECT count(*) FROM attendance.final_decisions;'), '6')

    def test_finalization_writes_parent_without_invalidating_review(self):
        before = self.observer.execute('SELECT xmin::text FROM attendance.sessions;')
        self.a.execute('BEGIN ISOLATION LEVEL READ COMMITTED;')
        self.a.execute(FINALIZE)
        self.a.execute('COMMIT;')
        self.assertNotEqual(self.observer.execute('SELECT xmin::text FROM attendance.sessions;'), before)
        self.assertEqual(self.observer.execute('SELECT revision FROM attendance.sessions;'), '3')
        self.assertEqual(self.observer.execute('SELECT session_revision FROM attendance.reviews;'), '3')
        self.assertEqual(self.observer.execute('SELECT state FROM attendance.session_states;'), 'finalized')
        self.assert_state(self.b, 'UPDATE attendance.sessions SET revision=revision;', '23514')

    def test_rolled_back_finalization_leaves_no_fence_or_final_state(self):
        before = self.observer.execute('SELECT xmin::text FROM attendance.sessions;')
        self.a.execute('BEGIN ISOLATION LEVEL READ COMMITTED;')
        self.a.execute(FINALIZE)
        self.a.execute('ROLLBACK;')
        self.assertEqual(self.observer.execute('SELECT xmin::text FROM attendance.sessions;'), before)
        self.assertEqual(self.observer.execute('SELECT state FROM attendance.session_states;'), 'reviewed')
        self.b.execute('BEGIN ISOLATION LEVEL REPEATABLE READ;')
        self.b.execute(VERSIONED_RESULT.format(version="'1.0.0'"))
        self.b.execute('COMMIT;')
        self.assertEqual(self.observer.execute("SELECT count(*) FROM attendance.recognition_results WHERE result_id='versioned-result';"), '1')


@unittest.skipUnless(os.environ.get('CIRRUS_POSTGRES_TESTS') == '1',
                     'PostgreSQL integration opt-in: make test-postgresql (own temporary cluster)')
class PostgreSQLFlagReviewTests(PostgreSQLConcurrencyCase):
    flag = """INSERT INTO attendance.review_flags (session_id, result_id, detection_id)
        VALUES ('synthetic-session', 'synthetic-result-1', 'face-fifth');"""
    fifth_resolution = """INSERT INTO attendance.review_resolutions
        (review_id, session_id, result_id, snapshot_id, detection_id, reason)
        VALUES ('synthetic-review', 'synthetic-session', 'synthetic-result-1',
        'synthetic-roster', 'face-fifth', 'Explicit synthetic exclusion');"""

    def fixture_sql(self):
        # Five detections are valid. Commit revision 3 before either connection
        # takes a snapshot so a revision bump cannot hide the missing row write.
        return ((FIXTURES / 'base.sql').read_text().replace("'completed', 4,", "'completed', 5,")
                + "\nUPDATE attendance.sessions SET revision = 3;")

    def setUp(self):
        super().setUp()
        # Omit the fixture's initial revision update. Split only at statement
        # ends so punctuation inside synthetic reasons is preserved.
        sql = (FIXTURES / 'review.sql').read_text()
        self.review = [statement + ';' for statement in sql.split(';\n')[1:] if statement.strip()]

    def begin_with_four_flags(self, isolation):
        self.a.execute(f'BEGIN ISOLATION LEVEL {isolation};')
        self.assertEqual(self.a.execute('SELECT count(*) FROM attendance.review_flags;'), '4')

    def assert_persisted(self, expected, attempt=None):
        # cluster.sql opens a fresh psql connection after both transactions end.
        actual = self.cluster.sql("""SELECT state, revision,
            ARRAY(SELECT session_revision FROM attendance.reviews ORDER BY session_revision),
            (SELECT count(*) FROM attendance.review_flags),
            (SELECT count(*) FROM attendance.review_resolutions),
            (SELECT count(*) FROM attendance.finalizations),
            (SELECT count(*) FROM attendance.review_flags rf
             JOIN attendance.finalizations f USING (session_id, result_id)
             LEFT JOIN attendance.review_resolutions rr
               USING (review_id, session_id, result_id, detection_id)
             WHERE rr.review_id IS NULL)
            FROM attendance.session_states;""").strip()
        self.assertEqual(actual, expected, f'{attempt=}')

    def finish_attempt(self, statements, *, pending=False):
        try:
            if pending:
                self.a.receive()
            for statement in statements:
                self.a.execute(statement)
        except postgresql.PostgresError as error:
            self.assert_state(self.a, 'SELECT 1;', '25P02')
            self.a.execute('ROLLBACK;')
            return error.sqlstate
        self.a.execute('COMMIT;')
        return '00000'

    def flag_before_review(self, isolation, expected, *, concurrent=False):
        self.begin_with_four_flags(isolation)
        self.b.execute('BEGIN;')
        self.b.execute(self.flag)
        statements = self.review + [FINALIZE]
        if concurrent:
            self.a.send(statements[0])
            self.wait_for_session_lock(self.b, self.a)
            statements = statements[1:]
        self.b.execute('COMMIT;')
        attempt = self.finish_attempt(statements, pending=concurrent)
        self.assert_persisted('review_required|3|{}|5|0|0|0', attempt)
        self.assertEqual(attempt, expected)

    def review_before_flag(self, isolation, expected, *, concurrent=False):
        self.begin_with_four_flags(isolation)
        self.b.execute('BEGIN;')
        for statement in self.review:
            self.b.execute(statement)
        statements = [self.flag]
        if concurrent:
            self.a.send(self.flag)
            self.wait_for_session_lock(self.b, self.a)
            statements = []
        self.b.execute('COMMIT;')
        attempt = self.finish_attempt(statements, pending=concurrent)
        self.assert_persisted('reviewed|3|{3}|4|4|0|0', attempt)
        self.assertEqual(attempt, expected)

    def test_repeatable_read_flag_before_review(self):
        self.flag_before_review('REPEATABLE READ', '40001')

    def test_repeatable_read_review_before_flag(self):
        self.review_before_flag('REPEATABLE READ', '40001')

    def test_read_committed_flag_before_review(self):
        self.flag_before_review('READ COMMITTED', '23514')

    def test_read_committed_review_before_flag(self):
        self.review_before_flag('READ COMMITTED', '23514')

    def test_concurrent_flag_blocks_repeatable_read_review(self):
        self.flag_before_review('REPEATABLE READ', '40001', concurrent=True)

    def test_concurrent_review_blocks_read_committed_flag(self):
        self.review_before_flag('READ COMMITTED', '23514', concurrent=True)

    def test_review_and_finalization_with_five_resolved_flags(self):
        self.b.execute(self.flag)
        self.a.execute('BEGIN ISOLATION LEVEL REPEATABLE READ;')
        self.assertEqual(self.finish_attempt(self.review + [self.fifth_resolution, FINALIZE]), '00000')
        self.assert_persisted('finalized|3|{3}|5|5|1|0')

    def test_rolled_back_flag_allows_review_and_finalization_in_existing_snapshot(self):
        self.begin_with_four_flags('REPEATABLE READ')
        self.b.execute('BEGIN;')
        self.b.execute(self.flag)
        self.b.execute('ROLLBACK;')
        self.assertEqual(self.finish_attempt(self.review + [FINALIZE]), '00000')
        self.assert_persisted('finalized|3|{3}|4|4|1|0')

    def test_rolled_back_review_allows_flag_in_existing_snapshot(self):
        self.begin_with_four_flags('REPEATABLE READ')
        self.b.execute('BEGIN;')
        for statement in self.review:
            self.b.execute(statement)
        self.b.execute('ROLLBACK;')
        self.assertEqual(self.finish_attempt([self.flag]), '00000')
        self.assert_persisted('review_required|3|{}|5|0|0|0')


if __name__ == '__main__':
    unittest.main()
