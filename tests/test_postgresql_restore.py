"""S04-05 failure handling and comparison regression tests."""
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from scripts.checks import postgresql_restore as restore
from database.migrate import MIGRATIONS, file_sql


def evidence():
    counts = {'students.students': 6, 'students.roster_rows': 6,
              'attendance.roster_rows': 6, 'attendance.sessions': 1,
              'attendance.review_decisions': 6, 'attendance.finalizations': 1,
              'attendance.result_receipts': 1, 'attendance.mutation_receipts': 1,
              'attendance.audit_log': 1, 'attendance.finalization_outbox': 1,
              'notifications.requests': 1, 'notifications.receipts': 1}
    rows = {key: [{'item': index} for index in range(count)] for key, count in counts.items()}
    rows['cirrus_migrations.history'] = [dict(event_id=index, migration=name,
        checksum=file_sql(name)[1], operation='apply') for index, name in enumerate(MIGRATIONS, 1)]
    return rows, 'synthetic-constraints', 'synthetic-catalog'


class RestoreTests(unittest.TestCase):
    def test_comparison_accepts_intact_evidence(self):
        restore.verify(evidence(), evidence())

    def test_missing_and_modified_evidence_rejected(self):
        for table in ('students.students', 'attendance.review_decisions', 'attendance.finalizations',
                      'attendance.audit_log', 'attendance.finalization_outbox'):
            with self.subTest(table=table):
                before, after = evidence(), evidence()
                after[0][table].pop()
                with self.assertRaises(AssertionError):
                    restore.verify(before, after)
        before, after = evidence(), evidence()
        after[0]['attendance.sessions'][0]['item'] = 'modified'
        with self.assertRaises(AssertionError):
            restore.verify(before, after)

    def test_migration_mismatch_even_if_both_sides_match(self):
        before, after = evidence(), evidence()
        for state in (before, after):
            state[0]['cirrus_migrations.history'][0]['checksum'] = 'invalid'
        with self.assertRaisesRegex(AssertionError, 'Migration history'):
            restore.verify(before, after)

    def test_constraints_mismatch(self):
        with self.assertRaises(AssertionError):
            restore.verify(evidence(), (evidence()[0], 'missing constraint', evidence()[2]))

    def test_required_evidence_missing_from_both_sides_is_rejected(self):
        state = evidence()
        state[0]['attendance.finalizations'].clear()
        with self.assertRaisesRegex(AssertionError, 'attendance.finalizations'):
            restore.verify(state, state)

    def test_unvalidated_constraints_are_rejected(self):
        cluster = MagicMock()
        cluster.sql.side_effect = ['', '', '1']
        with self.assertRaisesRegex(AssertionError, 'Unvalidated'):
            restore.snapshot(cluster)

    def test_missing_corrupt_or_failed_restore_is_redacted(self):
        for error in (FileNotFoundError('sensitive-marker'),
                      subprocess.CalledProcessError(1, ['pg_restore', 'sensitive-marker'],
                                                    stderr='sensitive-marker')):
            with self.subTest(error=type(error).__name__), patch.object(restore.subprocess, 'run', side_effect=error):
                with self.assertRaises(RuntimeError) as caught:
                    restore.command(['pg_restore', 'synthetic.dump'], {'PGPASSWORD': 'sensitive-marker'})
                self.assertNotIn('sensitive-marker', str(caught.exception))

    def test_cluster_cleanup_runs_after_backup_failure(self):
        cluster = MagicMock()
        manager = MagicMock()
        manager.__enter__.return_value = cluster
        cluster.sql.side_effect = RuntimeError('synthetic failure')
        with patch.object(restore, 'TemporaryPostgres', return_value=manager):
            with self.assertRaises(RuntimeError):
                restore.rehearse()
        manager.__exit__.assert_called_once()

    def test_default_target_rejects_an_unpinned_version(self):
        cluster = MagicMock()
        cluster.sql.return_value = '16.1\n'
        manager = MagicMock()
        manager.__enter__.return_value = cluster
        with patch.object(restore, 'TemporaryPostgres', return_value=manager) as factory, \
                patch.object(restore, 'system_tempdir', return_value='/tmp'):
            with self.assertRaisesRegex(RuntimeError, '18.7'):
                restore.rehearse()
        factory.assert_called_once_with(tempdir='/tmp')
        manager.__exit__.assert_called_once()

    def test_backup_location_without_git_metadata(self):
        with patch.object(Path, 'exists', return_value=False):
            restore.check_backup_location(Path('/tmp/synthetic.dump'))
            with self.assertRaises(RuntimeError):
                restore.check_backup_location(restore.ROOT / 'synthetic.dump')

    def test_command_does_not_print_exception_details(self):
        with patch.object(restore.subprocess, 'run', side_effect=OSError('secret-marker')) as run:
            with self.assertRaises(RuntimeError) as caught:
                restore.command(['pg_dump'], {})
        self.assertNotIn('secret-marker', str(caught.exception))
        self.assertIs(run.call_args.kwargs['stdout'], subprocess.DEVNULL)
        self.assertIs(run.call_args.kwargs['stderr'], subprocess.DEVNULL)

    def test_export_child_refuses_extra_libpq_settings(self):
        env = {'PGHOST': '/synthetic-socket', 'PGPORT': '5432', 'PGUSER': 'cirrus_test',
               'PGPASSFILE': '/synthetic-passfile', 'PGCONNECT_TIMEOUT': '5', 'PGTZ': 'UTC',
               'PGSERVICEFILE': os.devnull, 'PGHOSTADDR': '127.0.0.1'}
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(RuntimeError, 'Unsafe export environment'):
                restore.export_child('cirrus_schema_test')


@unittest.skipUnless(os.getenv('CIRRUS_POSTGRES_TESTS') == '1', 'PostgreSQL opt-in')
class RestorePostgresTests(unittest.TestCase):
    def test_sigterm_cleans_owned_server_and_backup(self):
        root = Path(tempfile.mkdtemp(prefix='cirrus-s04-05-signal-', dir=restore.system_tempdir()))
        program = '''import pathlib,sys,time
from scripts.checks import postgresql_restore as r
root = pathlib.Path(sys.argv[1])
r.system_tempdir = lambda: str(root)
real = r.command
def pause(args, env):
    if pathlib.Path(args[0]).name == 'pg_dump':
        (root / 'ready').write_text('ready')
        time.sleep(60)
    return real(args, env)
r.command = pause
# The shared PostgreSQL CI suite may use an unpinned minor version.
# Keep the production CLI pinned; relax only this test child.
from functools import partial
r.rehearse = partial(r.rehearse, require_pinned=False)
sys.argv = ['rehearsal']
r.main()
'''
        proc = subprocess.Popen([sys.executable, '-B', '-c', program, str(root)],
                                cwd=restore.ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 40
            while not (root / 'ready').exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue((root / 'ready').exists(), 'rehearsal did not reach backup')
            self.assertTrue(list(root.glob('cirrus-s01-09-*/synthetic.dump')))
            proc.send_signal(signal.SIGTERM)
            self.assertEqual(proc.wait(timeout=30), 128 + signal.SIGTERM)
            self.assertFalse(list(root.glob('cirrus-s01-09-*')), 'owned cluster was not removed')
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=30)
            # Never remove an owned directory if PostgreSQL may still be alive.
            if not list(root.glob('cirrus-s01-09-*/data/postmaster.pid')):
                shutil.rmtree(root)

    def test_full_rehearsal(self):
        # The normal make target remains pinned; the shared CI suite may use a
        # different PostgreSQL release, so exercise the mechanics separately.
        with patch.dict(os.environ, {'TMPDIR': str(restore.ROOT)}):
            result = restore.rehearse(require_pinned=False)
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(result['authorized_csv'], 'matched golden fixture')
        self.assertGreater(result['backup_bytes'], 0)

    def test_missing_and_corrupt_archives_fail_and_cluster_is_removed(self):
        from scripts.checks.postgresql import TemporaryPostgres
        path = None
        with TemporaryPostgres(tempdir=restore.system_tempdir()) as cluster:
            path = cluster.path
            cluster.sql('CREATE DATABASE restore_failure_test;')
            tool = str(Path(cluster.bins['psql']).parent / 'pg_restore')
            archive = path / 'archive.dump'
            args = [tool, '--exit-on-error', '--dbname', 'restore_failure_test', str(archive)]
            with self.assertRaises(RuntimeError):
                restore.command(args, cluster.env)
            archive.write_bytes(b'not a postgres archive')
            with self.assertRaises(RuntimeError):
                restore.command(args, cluster.env)
        self.assertFalse(path.exists())

    def test_hostile_libpq_environment_cannot_redirect_either_export(self):
        # An invalid numeric address fails inside libpq before any TCP connect,
        # including when the isolation guard is accidentally removed.
        hostile = {'PGHOSTADDR': 'not-a-numeric-ip-address', 'PGSERVICE': 'synthetic-missing-service',
                   'PGSERVICEFILE': '/nonexistent/synthetic-service', 'PGDATABASE': 'wrong',
                   'PGUSER': 'wrong', 'PGPASSWORD': 'synthetic-marker', 'PGOPTIONS': '-c statement_timeout=1'}
        with patch.dict(os.environ, hostile), patch.object(restore, 'export', wraps=restore.export) as exported:
            self.assertEqual(restore.rehearse(require_pinned=False)['status'], 'PASS')
            self.assertEqual([call.args[1] for call in exported.call_args_list],
                             ['cirrus_schema_test', 'cirrus_restore_test'])
            for key, value in hostile.items():
                self.assertEqual(os.environ[key], value)

    def tamper_after_restore(self, sql):
        real = restore.command
        def inject(args, env):
            real(args, env)
            if Path(args[0]).name == 'pg_restore':
                psql = str(Path(args[0]).parent / 'psql')
                result = subprocess.run([psql, '-X', '-qAt', '-v', 'ON_ERROR_STOP=1',
                                         '--dbname', 'cirrus_restore_test'], input=sql,
                                        env=env, text=True, capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 0, 'synthetic tamper setup failed')
        return patch.object(restore, 'command', side_effect=inject)

    def test_tampered_restored_rows_are_rejected(self):
        for mutation in ("UPDATE students.students SET student_name='Synthetic changed' WHERE student_id='SYN-001';",
                         "DELETE FROM students.students WHERE student_id='SYN-001';",
                         "INSERT INTO students.students (student_id,student_name) VALUES ('SYN-007','Synthetic added');"):
            with self.subTest(mutation=mutation), self.tamper_after_restore(
                    'SET session_replication_role=replica; ' + mutation + ' SET session_replication_role=origin;'):
                with self.assertRaisesRegex(AssertionError, 'students.students'):
                    restore.rehearse(require_pinned=False)

    def test_missing_or_disabled_evidence_triggers_are_rejected(self):
        for statement in ('DROP TRIGGER reviewed_finalization ON attendance.finalizations;',
                          'DROP TRIGGER immutable_audit ON attendance.audit_log;',
                          'ALTER TABLE attendance.audit_log DISABLE TRIGGER immutable_audit;',
                          'DROP INDEX notifications.inbox_recipient;',
                          'ALTER TABLE students.enrollments DROP CONSTRAINT enrollments_student_id_fkey; '
                          'ALTER TABLE students.enrollments ADD CONSTRAINT enrollments_student_id_fkey '
                          'FOREIGN KEY (student_id) REFERENCES students.students(student_id) ON DELETE CASCADE;',
                          "CREATE OR REPLACE FUNCTION attendance.reject_change() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$;"):
            with self.subTest(statement=statement), self.tamper_after_restore(statement):
                with self.assertRaisesRegex(AssertionError, 'triggers/indexes/functions/views'):
                    restore.rehearse(require_pinned=False)

    def test_broken_identifier_domain_is_rejected_by_integrity_probe(self):
        # Domain checks are not in pg_constraint's table-constraint snapshot.
        tamper = ('ALTER DOMAIN students.identifier DROP CONSTRAINT identifier_check; '
                  'ALTER DOMAIN students.identifier ADD CONSTRAINT identifier_check CHECK (true);')
        with self.tamper_after_restore(tamper):
            with self.assertRaisesRegex(restore.VerificationError, 'integrity probe'):
                restore.rehearse(require_pinned=False)

    def test_csv_mismatch_rejected(self):
        original = restore.export
        def changed(cluster, database):
            result = original(cluster, database)
            return result + 'synthetic-tamper\n' if database == 'cirrus_restore_test' else result
        with patch.object(restore, 'export', side_effect=changed):
            with self.assertRaisesRegex(AssertionError, 'CSV export mismatch'):
                restore.rehearse(require_pinned=False)

    def test_source_csv_mismatch_rejected(self):
        original = restore.export
        def changed(cluster, database):
            result = original(cluster, database)
            return result + 'synthetic-tamper\n' if database == 'cirrus_schema_test' else result
        with patch.object(restore, 'export', side_effect=changed):
            with self.assertRaisesRegex(AssertionError, 'CSV export mismatch'):
                restore.rehearse(require_pinned=False)

    def test_identically_wrong_csv_still_rejects_golden_mismatch(self):
        with patch.object(restore, 'export', return_value='synthetic-wrong\n'):
            with self.assertRaisesRegex(AssertionError, 'CSV export mismatch'):
                restore.rehearse(require_pinned=False)
