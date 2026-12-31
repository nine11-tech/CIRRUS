"""S03-24: the R1 harness grants, applied to a private PostgreSQL and read back as effective rights."""
import os
import unittest

from scripts.checks.postgresql import PostgresError, TemporaryPostgres
from tests.integration.r1_rest import r1_stack

ENABLED = os.environ.get('CIRRUS_POSTGRES_TESTS') == '1'


@unittest.skipUnless(ENABLED, 'Set CIRRUS_POSTGRES_TESTS=1 for isolated PostgreSQL integration tests')
class RetentionRightsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cluster = TemporaryPostgres().__enter__()
        cls.addClassCleanup(cls.cluster.__exit__, None, None, None)
        for role, grants in r1_stack.GRANTS.items():
            cls.cluster.sql(f'CREATE ROLE {role} LOGIN;' + grants)
        cls.cluster.sql('CREATE ROLE synthetic_ledger_owner; '
                        'GRANT INSERT ON attendance.retention_jobs TO synthetic_ledger_owner;')

    def setUp(self):
        self.db = self.cluster.session()
        self.addCleanup(self.db.close)
        self.db.execute('BEGIN;')

    def rights(self):
        return r1_stack.check_retention_rights(self.db.execute)

    def test_attendance_reads_retention_jobs_and_nothing_else(self):
        self.assertEqual(self.rights(), ['retention_jobs SELECT'])

    def test_any_returned_right_is_reported(self):
        for grant, reported in (
                ('INSERT ON attendance.retention_jobs TO attendance_api', 'retention_jobs INSERT'),
                ('INSERT (job_id) ON attendance.retention_jobs TO attendance_api', 'retention_jobs INSERT'),
                ('UPDATE (completed_at) ON attendance.retention_jobs TO attendance_api', 'retention_jobs UPDATE'),
                ('DELETE ON attendance.retention_jobs TO attendance_api', 'retention_jobs DELETE'),
                ('INSERT ON attendance.retention_jobs TO PUBLIC', 'retention_jobs INSERT'),
                ('SELECT, INSERT ON attendance.retention_audit TO attendance_api', 'retention_audit INSERT'),
                ('INSERT ON ALL TABLES IN SCHEMA attendance TO attendance_api', 'retention_audit INSERT'),
                ('USAGE ON ALL SEQUENCES IN SCHEMA attendance TO attendance_api', 'retention_audit_audit_id_seq USAGE'),
                ('synthetic_ledger_owner TO attendance_api WITH INHERIT FALSE', 'member of synthetic_ledger_owner')):
            with self.subTest(grant):
                self.db.execute('SAVEPOINT before_grant;')
                self.db.execute(f'GRANT {grant};')
                with self.assertRaisesRegex(r1_stack.GrantSetupError, reported):
                    self.rights()
                self.db.execute('ROLLBACK TO before_grant;')
        self.assertEqual(self.rights(), ['retention_jobs SELECT'])

    def test_maintain_is_reported_where_the_server_has_it(self):
        if int(self.db.execute('SHOW server_version_num;')) < 170000:
            with self.assertRaises(PostgresError) as unknown:
                self.db.execute('GRANT MAINTAIN ON attendance.retention_jobs TO attendance_api;')
            self.assertEqual(unknown.exception.sqlstate, '42601')
            return
        self.db.execute('GRANT MAINTAIN ON attendance.retention_jobs TO attendance_api;')
        with self.assertRaisesRegex(r1_stack.GrantSetupError, 'retention_jobs MAINTAIN'):
            self.rights()

    def test_a_missing_read_right_is_reported(self):
        self.db.execute('REVOKE SELECT ON attendance.retention_jobs FROM attendance_api;')
        with self.assertRaises(r1_stack.GrantSetupError):
            self.rights()

    def test_postgresql_refuses_the_write_itself(self):
        self.db.execute('SET ROLE attendance_api;')
        self.assertEqual(self.db.execute('SELECT count(*) FROM attendance.retention_jobs;'), '0')
        for statement in ('INSERT INTO attendance.retention_jobs DEFAULT VALUES;',
                          'INSERT INTO attendance.retention_audit DEFAULT VALUES;',
                          'SELECT count(*) FROM attendance.retention_audit;'):
            with self.subTest(statement):
                self.db.execute('SAVEPOINT before_write;')
                with self.assertRaises(PostgresError) as denied:
                    self.db.execute(statement)
                self.assertEqual(denied.exception.sqlstate, '42501')
                self.db.execute('ROLLBACK TO before_write;')


if __name__ == '__main__':
    unittest.main()
