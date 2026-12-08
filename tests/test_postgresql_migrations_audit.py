"""S02-06 acceptance against a private disposable PostgreSQL cluster."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('postgresql_check', ROOT / 'scripts/checks/postgresql.py')
postgresql = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(postgresql)
SPEC2 = importlib.util.spec_from_file_location('migrate', ROOT / 'database/migrate.py')
migrate = importlib.util.module_from_spec(SPEC2)
SPEC2.loader.exec_module(migrate)
SEED = ROOT / 'tests/fixtures/postgresql/s02_seed.sql'


@unittest.skipUnless(os.environ.get('CIRRUS_POSTGRES_TESTS') == '1', 'PostgreSQL opt-in')
class PostgreSQLMigrationsAuditTests(unittest.TestCase):
    @staticmethod
    def audit_only_database(cluster):
        cluster.env['PGDATABASE'] = 'postgres'
        cluster.sql('CREATE DATABASE cirrus_audit_test;')
        cluster.env['PGDATABASE'] = 'cirrus_audit_test'
        with patch.dict(os.environ, cluster.env, clear=True):
            migrate.apply('cirrus_audit_test', cluster.bins['psql'], migrate.MIGRATIONS[:4])

    @classmethod
    def setUpClass(cls):
        cls.cluster = postgresql.TemporaryPostgres()
        cls.cluster.__enter__()
        cls.addClassCleanup(cls.cluster.__exit__, None, None, None)

    def test_second_run_and_checksum(self):
        before = self.cluster.sql("SELECT count(*) FROM cirrus_migrations.history;").strip()
        self.cluster.migrate()
        self.assertEqual(self.cluster.sql("SELECT count(*) FROM cirrus_migrations.history;").strip(), before)
        self.assertEqual(before, str(len(migrate.MIGRATIONS)))
        self.assertEqual(self.cluster.sql("SELECT count(*) FROM students.sensitive_audit;").strip(), '0')
        with patch.dict(os.environ, self.cluster.env, clear=True):
            with patch.object(migrate, 'file_sql', return_value=('SELECT 1;', '0' * 64)):
                with self.assertRaisesRegex(RuntimeError, 'Checksum drift'):
                    migrate.apply('cirrus_schema_test', self.cluster.bins['psql'])

    def test_seed_and_audit_atomicity(self):
        for _ in range(2):
            sql = "BEGIN;\n\\ir '" + str(SEED) + "'\n"
            sql += "SELECT actor_id, database_role, action, resource_id, correlation_id, before_state, after_state, occurred_at IS NOT NULL, module_id FROM students.sensitive_audit;\n"
            sql += "SELECT (SELECT count(*) FROM students.students), (SELECT count(*) FROM students.enrollments), (SELECT count(*) FROM students.roster_rows);\nROLLBACK;"
            try:
                out = self.cluster.sql(sql)
            except subprocess.CalledProcessError as error:
                self.fail(error.stderr)
            self.assertIn('synthetic-admin|cirrus_test|enrollment_update|SYN-006|synthetic-audit-request|enrolled|withdrawn|t|synthetic-module', out)
            self.assertIn('6|6|6', out)
        self.assertEqual(self.cluster.sql('SELECT count(*) FROM students.students;').strip(), '0')
        self.assertEqual(self.cluster.sql('SELECT count(*) FROM students.sensitive_audit;').strip(), '0')

    def test_rejected_and_failed_edit_no_audit(self):
        sql = "BEGIN;\n\\ir '" + str(SEED) + "'\n"
        sql += "DELETE FROM students.audit_context;\n"
        sql += "SET LOCAL cirrus.actor_id = 'spoofed-actor';\n"
        sql += "SET LOCAL cirrus.correlation_id = 'spoofed-request';\n"
        sql += "UPDATE students.enrollments SET state='enrolled' WHERE student_id='SYN-006';\n"
        with self.assertRaises(subprocess.CalledProcessError):
            self.cluster.sql(sql)
        self.assertEqual(self.cluster.sql('SELECT count(*) FROM students.sensitive_audit;').strip(), '0')

    def test_audit_write_failure_aborts_business_edit(self):
        sql = "BEGIN;\n\\ir '" + str(SEED) + "'\n"
        # A check constraint failure in the audit row aborts the business transaction.
        sql += "ALTER TABLE students.sensitive_audit ADD CONSTRAINT reject_audit_test CHECK (false);\n"
        sql += "UPDATE students.enrollments SET state='enrolled' WHERE student_id='SYN-006';\n"
        with self.assertRaises(subprocess.CalledProcessError):
            self.cluster.sql(sql)
        self.assertEqual(self.cluster.sql('SELECT count(*) FROM students.enrollments;').strip(), '0')

    def test_atomic_broken_migration(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.cluster.command('psql', '-X', '-1', '-v', 'ON_ERROR_STOP=1',
                                 input='CREATE TABLE students.broken_probe(id integer); SELECT missing_column;')
        self.assertEqual(self.cluster.sql("SELECT to_regclass('students.broken_probe') IS NULL;").strip(), 't')

    def test_unauthorized_role_cannot_edit_or_audit(self):
        sql = "BEGIN;\n\\ir '" + str(SEED) + "'\n"
        sql += "CREATE ROLE cirrus_denied; GRANT USAGE ON SCHEMA students TO cirrus_denied; "
        sql += "GRANT SELECT ON students.enrollments TO cirrus_denied; SET ROLE cirrus_denied; "
        sql += "DO $$ BEGIN BEGIN PERFORM students.bind_verified_actor('spoofed-actor','spoofed-request'); "
        sql += "RAISE EXCEPTION 'unexpected bind'; EXCEPTION WHEN insufficient_privilege THEN NULL; END; END $$; "
        sql += "DO $$ BEGIN BEGIN UPDATE students.enrollments SET state='enrolled' "
        sql += "WHERE student_id='SYN-006'; RAISE EXCEPTION 'unexpected permission'; "
        sql += "EXCEPTION WHEN insufficient_privilege THEN NULL; END; END $$; "
        sql += "RESET ROLE; SELECT state FROM students.enrollments WHERE student_id='SYN-006'; "
        sql += "SELECT count(*) FROM students.sensitive_audit; ROLLBACK;"
        self.assertTrue(self.cluster.sql(sql).strip().endswith('withdrawn\n1'))

    def test_repeated_edit_has_two_minimal_audit_rows(self):
        sql = "BEGIN;\n\\ir '" + str(SEED) + "'\n"
        sql += "UPDATE students.enrollments SET state='enrolled' WHERE student_id='SYN-006'; "
        sql += "SELECT count(*), string_agg(before_state || '>' || after_state, ',' ORDER BY audit_id), "
        sql += "bool_and(actor_id='synthetic-admin' AND database_role='cirrus_test' AND occurred_at IS NOT NULL) "
        sql += "FROM students.sensitive_audit; ROLLBACK;"
        self.assertIn('2|enrolled>withdrawn,withdrawn>enrolled|t', self.cluster.sql(sql))

    def test_two_module_identity_and_repeated_changes(self):
        sql = "BEGIN; INSERT INTO students.students VALUES ('SYN-TWO', 'Synthetic Two'); "
        sql += "INSERT INTO students.modules(module_id,module_name) VALUES ('module-a','Synthetic A'),('module-b','Synthetic B'); "
        sql += "INSERT INTO students.enrollments(module_id,student_id,state) VALUES "
        sql += "('module-a','SYN-TWO','enrolled'),('module-b','SYN-TWO','enrolled'); "
        sql += "SELECT students.bind_verified_actor('verified-actor','request-two'); "
        sql += "UPDATE students.enrollments SET state='withdrawn' WHERE student_id='SYN-TWO'; "
        sql += "UPDATE students.enrollments SET state='enrolled' WHERE module_id='module-a' AND student_id='SYN-TWO'; "
        sql += "SELECT module_id, actor_id, database_role, action, resource_id, correlation_id, "
        sql += "before_state, after_state, occurred_at IS NOT NULL FROM students.sensitive_audit ORDER BY audit_id; ROLLBACK;"
        rows = self.cluster.sql(sql).strip().splitlines()
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows, [
            'module-a|verified-actor|cirrus_test|enrollment_update|SYN-TWO|request-two|enrolled|withdrawn|t',
            'module-b|verified-actor|cirrus_test|enrollment_update|SYN-TWO|request-two|enrolled|withdrawn|t',
            'module-a|verified-actor|cirrus_test|enrollment_update|SYN-TWO|request-two|withdrawn|enrolled|t',
        ])

    def test_non_enrollment_audit_has_null_module(self):
        sql = "BEGIN; INSERT INTO students.students VALUES ('SYN-NON', 'Synthetic Non'); "
        sql += "SELECT students.bind_verified_actor('verified-actor','request-non'); "
        sql += "UPDATE students.students SET student_name='Synthetic Updated' WHERE student_id='SYN-NON'; "
        sql += "SELECT action, resource_id, module_id IS NULL FROM students.sensitive_audit; ROLLBACK;"
        self.assertEqual(self.cluster.sql(sql).strip(), 'student_update|SYN-NON|t')

    def test_truncate_direct_and_cascade_preserve_rows(self):
        with postgresql.TemporaryPostgres() as cluster:
            self.audit_only_database(cluster)
            cluster.sql("BEGIN;\\ir '" + str(SEED) + "'\nCOMMIT;")
            sql = "BEGIN; "
            for table in ('students', 'modules', 'enrollments', 'reference_objects', 'sensitive_audit'):
                cascade = ' CASCADE' if table in ('students', 'modules') else ''
                sql += f"DO $test$ BEGIN BEGIN TRUNCATE students.{table}{cascade}; "
                sql += "RAISE EXCEPTION 'Unexpected truncate'; EXCEPTION WHEN SQLSTATE '23514' THEN NULL; END; END $test$; "
            sql += "DO $test$ BEGIN BEGIN TRUNCATE students.enrollments CASCADE; "
            sql += "RAISE EXCEPTION 'Unexpected cascade'; EXCEPTION WHEN SQLSTATE '23514' THEN NULL; END; END $test$; "
            sql += "SELECT (SELECT count(*) FROM students.sensitive_audit), (SELECT count(*) FROM students.enrollments); ROLLBACK;"
            try:
                result = cluster.sql(sql).strip()
            except subprocess.CalledProcessError as error:
                self.fail(error.stderr)
            self.assertEqual(result, '1|6')
            with patch.dict(os.environ, cluster.env, clear=True):
                with self.assertRaisesRegex(RuntimeError, 'Historical audit rows'):
                    migrate.rollback_audit('cirrus_audit_test', cluster.bins['psql'])

    def test_service_role_with_truncate_grant_still_cannot_truncate(self):
        sql = "BEGIN;\\ir '" + str(SEED) + "'\n"
        sql += "CREATE ROLE cirrus_bulk; GRANT USAGE ON SCHEMA students TO cirrus_bulk; "
        sql += "GRANT TRUNCATE ON students.enrollments, students.sensitive_audit TO cirrus_bulk; "
        sql += "SET ROLE cirrus_bulk; DO $test$ BEGIN BEGIN TRUNCATE students.sensitive_audit; "
        sql += "RAISE EXCEPTION 'Unexpected audit truncate'; EXCEPTION WHEN SQLSTATE '23514' THEN NULL; END; "
        sql += "BEGIN TRUNCATE students.enrollments; RAISE EXCEPTION 'Unexpected enrollment truncate'; "
        sql += "EXCEPTION WHEN SQLSTATE '23514' THEN NULL; END; END $test$; RESET ROLE; "
        sql += "SELECT (SELECT count(*) FROM students.sensitive_audit), (SELECT count(*) FROM students.enrollments); ROLLBACK;"
        self.assertEqual(self.cluster.sql(sql).strip(), '1|6')

    def test_forward_migration_preserves_002_history_and_rows(self):
        with postgresql.TemporaryPostgres() as cluster:
            cluster.env['PGDATABASE'] = 'postgres'
            cluster.sql('CREATE DATABASE cirrus_002_test;')
            cluster.env['PGDATABASE'] = 'cirrus_002_test'
            with patch.dict(os.environ, cluster.env, clear=True):
                migrate.apply('cirrus_002_test', cluster.bins['psql'], migrate.MIGRATIONS[:3])
            cluster.sql("BEGIN;\\ir '" + str(SEED) + "'\nCOMMIT;")
            prior = cluster.sql("SELECT checksum FROM cirrus_migrations.history WHERE migration='students/002_sensitive_audit.sql';").strip()
            with patch.dict(os.environ, cluster.env, clear=True):
                migrate.apply('cirrus_002_test', cluster.bins['psql'])
            self.assertEqual(cluster.sql("SELECT checksum FROM cirrus_migrations.history WHERE migration='students/002_sensitive_audit.sql';").strip(), prior)
            self.assertEqual(cluster.sql('SELECT module_id IS NULL FROM students.sensitive_audit;').strip(), 't')
            cluster.sql("BEGIN; SELECT students.bind_verified_actor('verified-actor','forward-request'); "
                        "UPDATE students.enrollments SET state='enrolled' WHERE module_id='synthetic-module' "
                        "AND student_id='SYN-006'; COMMIT;")
            self.assertEqual(cluster.sql('SELECT module_id FROM students.sensitive_audit ORDER BY audit_id DESC LIMIT 1;').strip(),
                             'synthetic-module')
            self.assertEqual(cluster.sql('SELECT count(*) FROM cirrus_migrations.history;').strip(), str(len(migrate.MIGRATIONS)))

    def test_concurrent_apply_fails_safe_and_history_is_complete(self):
        with postgresql.TemporaryPostgres() as cluster:
            cluster.env['PGDATABASE'] = 'postgres'
            cluster.sql('CREATE DATABASE cirrus_concurrent_test;')
            cluster.env['PGDATABASE'] = 'cirrus_concurrent_test'
            command = [sys.executable, '-B', str(ROOT / 'database/migrate.py'),
                       'apply', '--database', 'cirrus_concurrent_test']
            processes = [subprocess.Popen(command, env=cluster.env, text=True,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                         for _ in range(2)]
            results = [process.communicate(timeout=120) for process in processes]
            self.assertTrue(any(process.returncode == 0 for process in processes), results)
            self.assertEqual(cluster.sql('SELECT count(*) FROM cirrus_migrations.history;').strip(), str(len(migrate.MIGRATIONS)))
            self.assertEqual(cluster.sql('SELECT count(DISTINCT migration) FROM cirrus_migrations.history;').strip(), str(len(migrate.MIGRATIONS)))
            with patch.dict(os.environ, cluster.env, clear=True):
                migrate.apply('cirrus_concurrent_test', cluster.bins['psql'])
            self.assertEqual(cluster.sql('SELECT count(*) FROM cirrus_migrations.history;').strip(), str(len(migrate.MIGRATIONS)))

    def test_malformed_actor_is_rejected(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.cluster.sql("BEGIN; SELECT students.bind_verified_actor('spoofed actor', 'synthetic-request'); COMMIT;")
        self.assertEqual(self.cluster.sql('SELECT count(*) FROM students.audit_context;').strip(), '0')

    def test_actor_binding_is_scoped_and_cannot_be_rebound(self):
        sql = "BEGIN; SELECT students.bind_verified_actor('first-actor','first-request'); "
        sql += "DO $test$ BEGIN BEGIN PERFORM students.bind_verified_actor('second-actor','second-request'); "
        sql += "RAISE EXCEPTION 'Unexpected second bind'; EXCEPTION WHEN unique_violation THEN NULL; END; END $test$; "
        sql += "SELECT actor_id, correlation_id, backend_pid=pg_backend_pid(), "
        sql += "transaction_id=txid_current() FROM students.audit_context "
        sql += "WHERE backend_pid=pg_backend_pid() AND transaction_id=txid_current(); ROLLBACK;"
        self.assertEqual(self.cluster.sql(sql).strip(), 'first-actor|first-request|t|t')

    def test_unbound_backend_cannot_use_other_transaction_context(self):
        with postgresql.TemporaryPostgres() as cluster:
            cluster.sql("INSERT INTO students.students(student_id,student_name) VALUES ('SYN-SCOPE','Synthetic Scope');")
            bound = cluster.session()
            unbound = cluster.session()
            try:
                bound.execute('BEGIN;')
                bound.execute("SELECT students.bind_verified_actor('verified-actor','scope-request');")
                unbound.execute('BEGIN;')
                unbound.execute("SET LOCAL cirrus.actor_id = 'verified-actor';")
                with self.assertRaises(postgresql.PostgresError) as caught:
                    unbound.execute("UPDATE students.students SET student_name='Forged' WHERE student_id='SYN-SCOPE';")
                self.assertEqual(caught.exception.sqlstate, '23514')
                self.assertEqual(cluster.sql("SELECT student_name FROM students.students WHERE student_id='SYN-SCOPE';").strip(),
                                 'Synthetic Scope')
            finally:
                unbound.execute('ROLLBACK;')
                bound.execute('ROLLBACK;')
                unbound.close()
                bound.close()

    def test_trusted_service_role_attribution(self):
        with postgresql.TemporaryPostgres() as cluster:
            cluster.sql("BEGIN;\n\\ir '" + str(SEED) + "'\nCOMMIT;")
            cluster.sql("CREATE ROLE cirrus_service LOGIN; "
                        "GRANT USAGE ON SCHEMA students TO cirrus_service; "
                        "GRANT SELECT, UPDATE ON students.enrollments TO cirrus_service; "
                        "GRANT EXECUTE ON FUNCTION students.bind_verified_actor(students.identifier, students.identifier) TO cirrus_service;")
            service_env = dict(cluster.env, PGUSER='cirrus_service')
            edit = ("BEGIN; SELECT students.bind_verified_actor('synthetic-keystone-subject', 'synthetic-request'); "
                    "UPDATE students.enrollments SET state='enrolled' WHERE student_id='SYN-006'; COMMIT;")
            result = subprocess.run([cluster.bins['psql'], '-X', '-qAt', '-v', 'ON_ERROR_STOP=1'],
                                    env=service_env, input=edit, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(cluster.sql("SELECT actor_id, database_role, action FROM students.sensitive_audit ORDER BY audit_id DESC LIMIT 1;").strip(),
                             'synthetic-keystone-subject|cirrus_service|enrollment_update')
            self.assertEqual(cluster.sql("SELECT state FROM students.enrollments WHERE student_id='SYN-006';").strip(), 'enrolled')

    def test_rollback_reapply_without_history_loss(self):
        with postgresql.TemporaryPostgres() as cluster:
            self.audit_only_database(cluster)
            with patch.dict(os.environ, cluster.env, clear=True):
                migrate.rollback_audit('cirrus_audit_test', cluster.bins['psql'])
            self.assertEqual(cluster.sql("SELECT to_regclass('students.sensitive_audit') IS NULL;").strip(), 't')
            original = migrate.file_sql
            def broken(name):
                if name == migrate.AUDIT:
                    return 'CREATE TABLE students.partial_probe (id integer); SELECT missing_column;', original(name)[1]
                return original(name)
            with patch.dict(os.environ, cluster.env, clear=True):
                with patch.object(migrate, 'file_sql', side_effect=broken):
                    with self.assertRaisesRegex(RuntimeError, '002_sensitive_audit'):
                        migrate.apply('cirrus_audit_test', cluster.bins['psql'])
            self.assertEqual(cluster.sql("SELECT to_regclass('students.partial_probe') IS NULL;").strip(), 't')
            self.assertEqual(cluster.sql('SELECT count(*) FROM cirrus_migrations.history;').strip(), '6')
            with patch.dict(os.environ, cluster.env, clear=True):
                migrate.apply('cirrus_audit_test', cluster.bins['psql'])
            self.assertEqual(cluster.sql("SELECT to_regclass('students.sensitive_audit') IS NOT NULL;").strip(), 't')
            self.assertEqual(cluster.sql('SELECT count(*) FROM cirrus_migrations.history;').strip(), str(len(migrate.MIGRATIONS) + 4))

    def test_later_receipts_migration_blocks_audit_rollback(self):
        with postgresql.TemporaryPostgres() as cluster:
            before = cluster.sql('SELECT count(*) FROM cirrus_migrations.history;').strip()
            with patch.dict(os.environ, cluster.env, clear=True):
                with self.assertRaisesRegex(RuntimeError, 'Only the latest applied audit migrations'):
                    migrate.rollback_audit('cirrus_schema_test', cluster.bins['psql'])
            self.assertEqual(cluster.sql('SELECT count(*) FROM cirrus_migrations.history;').strip(), before)
            self.assertEqual(cluster.sql("SELECT to_regclass('students.mutation_receipts') IS NOT NULL;").strip(), 't')
            self.assertEqual(cluster.sql("SELECT to_regclass('students.sensitive_audit') IS NOT NULL;").strip(), 't')

    def test_historical_audit_blocks_rollback(self):
        with postgresql.TemporaryPostgres() as cluster:
            self.audit_only_database(cluster)
            cluster.sql("BEGIN;\n\\ir '" + str(SEED) + "'\nCOMMIT;")
            with patch.dict(os.environ, cluster.env, clear=True):
                with self.assertRaisesRegex(RuntimeError, 'Historical audit rows'):
                    migrate.rollback_audit('cirrus_audit_test', cluster.bins['psql'])
            self.assertEqual(cluster.sql('SELECT count(*) FROM students.sensitive_audit;').strip(), '1')
            self.assertEqual(cluster.sql('SELECT count(*) FROM cirrus_migrations.history;').strip(), '4')

    def test_existing_s01_09_schema_without_history_is_rejected_and_preserved(self):
        with postgresql.TemporaryPostgres() as cluster:
            # The second database is created only inside this private cluster.
            old_database = cluster.env['PGDATABASE']
            cluster.env['PGDATABASE'] = 'postgres'
            cluster.sql('CREATE DATABASE cirrus_legacy_test;')
            cluster.sql('CREATE DATABASE cirrus_reference_test;')
            cluster.sql('CREATE DATABASE cirrus_mismatch_test;')
            cluster.env['PGDATABASE'] = 'cirrus_legacy_test'
            try:
                cluster.command('psql', '-X', '-v', 'ON_ERROR_STOP=1', '-f',
                                str(ROOT / 'database/apply.sql'))
                cluster.env['PGDATABASE'] = 'cirrus_reference_test'
                cluster.command('psql', '-X', '-v', 'ON_ERROR_STOP=1', '-f',
                                str(ROOT / 'database/apply.sql'))
                cluster.env['PGDATABASE'] = 'cirrus_mismatch_test'
                cluster.command('psql', '-X', '-v', 'ON_ERROR_STOP=1', '-f',
                                str(ROOT / 'database/apply.sql'))
                cluster.sql('ALTER TABLE students.students ADD COLUMN unexpected text;')
                cluster.env['PGDATABASE'] = 'cirrus_legacy_test'
                cluster.sql("INSERT INTO students.students(student_id,student_name) VALUES ('SYN-LEGACY','Synthetic Legacy');")
                with patch.dict(os.environ, cluster.env, clear=True):
                    with self.assertRaisesRegex(RuntimeError, 'no migration history'):
                        migrate.apply('cirrus_legacy_test', cluster.bins['psql'])
                self.assertEqual(cluster.sql("SELECT student_name FROM students.students WHERE student_id='SYN-LEGACY';").strip(),
                                 'Synthetic Legacy')
                self.assertEqual(cluster.sql("SELECT to_regclass('cirrus_migrations.history') IS NULL;").strip(), 't')
                with patch.dict(os.environ, cluster.env, clear=True):
                    with self.assertRaisesRegex(RuntimeError, 'schema differs'):
                        migrate.baseline_s01_09('cirrus_legacy_test', 'cirrus_mismatch_test', cluster.bins['psql'])
                self.assertEqual(cluster.sql("SELECT to_regclass('cirrus_migrations.history') IS NULL;").strip(), 't')
                with patch.dict(os.environ, cluster.env, clear=True):
                    migrate.baseline_s01_09('cirrus_legacy_test', 'cirrus_reference_test', cluster.bins['psql'])
                    migrate.apply('cirrus_legacy_test', cluster.bins['psql'])
                self.assertEqual(cluster.sql("SELECT student_name FROM students.students WHERE student_id='SYN-LEGACY';").strip(),
                                 'Synthetic Legacy')
                self.assertEqual(cluster.sql('SELECT count(*) FROM cirrus_migrations.history;').strip(), str(len(migrate.MIGRATIONS)))
            finally:
                cluster.env['PGDATABASE'] = old_database

    def test_receipts_checksum_and_atomic_retry(self):
        with postgresql.TemporaryPostgres() as cluster:
            self.audit_only_database(cluster)
            cluster.sql("BEGIN;\n\\ir '" + str(SEED) + "'\nCOMMIT;")
            history = cluster.sql('SELECT * FROM cirrus_migrations.history ORDER BY event_id;')
            audit = cluster.sql('SELECT * FROM students.sensitive_audit ORDER BY audit_id;')
            receipts = migrate.MIGRATIONS[4]
            self.assertEqual(receipts, 'students/004_mutation_receipts.sql')
            original = migrate.file_sql

            def broken(name):
                sql, checksum = original(name)
                return (sql + '\nSELECT missing_column;', checksum) if name == receipts else (sql, checksum)

            with patch.dict(os.environ, cluster.env, clear=True):
                with patch.object(migrate, 'file_sql', side_effect=broken):
                    with self.assertRaisesRegex(RuntimeError, '004_mutation_receipts'):
                        migrate.apply('cirrus_audit_test', cluster.bins['psql'])
            self.assertEqual(cluster.sql("SELECT to_regclass('students.mutation_receipts') IS NULL;").strip(), 't')
            self.assertEqual(cluster.sql('SELECT * FROM cirrus_migrations.history ORDER BY event_id;'), history)
            self.assertEqual(cluster.sql('SELECT * FROM students.sensitive_audit ORDER BY audit_id;'), audit)
            with patch.dict(os.environ, cluster.env, clear=True):
                migrate.apply('cirrus_audit_test', cluster.bins['psql'])
            self.assertEqual(cluster.sql('SELECT count(*) FROM cirrus_migrations.history;').strip(), str(len(migrate.MIGRATIONS)))
            self.assertEqual(cluster.sql('SELECT * FROM students.sensitive_audit ORDER BY audit_id;'), audit)
            applied = cluster.sql('SELECT * FROM cirrus_migrations.history ORDER BY event_id;')

            def drift(name):
                sql, checksum = original(name)
                return (sql, '0' * 64) if name == receipts else (sql, checksum)

            with patch.dict(os.environ, cluster.env, clear=True):
                with patch.object(migrate, 'file_sql', side_effect=drift):
                    with self.assertRaisesRegex(RuntimeError, 'Checksum drift: students/004'):
                        migrate.apply('cirrus_audit_test', cluster.bins['psql'])
            self.assertEqual(cluster.sql('SELECT * FROM cirrus_migrations.history ORDER BY event_id;'), applied)

    def test_receipts_preserve_audit_on_refused_rollback(self):
        with postgresql.TemporaryPostgres() as cluster:
            cluster.sql("BEGIN;\n\\ir '" + str(SEED) + "'\nCOMMIT;")
            cluster.sql("""
                INSERT INTO students.mutation_receipts
                    (subject_id, operation, resource, idempotency_key, request_digest, result_value)
                VALUES ('synthetic-admin', 'setEnrollment', 'synthetic-module/SYN-006',
                        'synthetic-retained-receipt', repeat('a', 64), 'withdrawn');
            """)
            queries = (
                'SELECT * FROM cirrus_migrations.history ORDER BY event_id;',
                'SELECT * FROM students.sensitive_audit ORDER BY audit_id;',
                'SELECT * FROM students.mutation_receipts;',
                'SELECT * FROM students.enrollments ORDER BY module_id, student_id;',
            )
            before = [cluster.sql(sql) for sql in queries]
            with patch.dict(os.environ, cluster.env, clear=True):
                with self.assertRaisesRegex(RuntimeError, 'Only the latest applied audit migrations'):
                    migrate.rollback_audit('cirrus_schema_test', cluster.bins['psql'])
                migrate.apply('cirrus_schema_test', cluster.bins['psql'])
            self.assertEqual([cluster.sql(sql) for sql in queries], before)
            with self.assertRaises(subprocess.CalledProcessError):
                cluster.sql('DELETE FROM students.sensitive_audit;')
            self.assertEqual(cluster.sql(queries[1]), before[1])
