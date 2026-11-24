"""SQLSTATE-based positive/failure tests against an exclusively owned cluster."""
import importlib.util
import os
from pathlib import Path
import re
import subprocess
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
            WHERE table_schema IN ('students', 'attendance') AND table_type = 'BASE TABLE';""").strip(), '17')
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
        result = self.run_sql("""UPDATE students.students SET student_name='Synthetic renamed' WHERE student_id='SYN-003';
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


if __name__ == '__main__':
    unittest.main()
