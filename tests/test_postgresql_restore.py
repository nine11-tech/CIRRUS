"""S04-05 failure handling and comparison regression tests."""
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from scripts.checks import postgresql_restore as restore
from database.migrate import MIGRATIONS, file_sql


def evidence():
    counts = {'students.students': 6, 'students.roster_rows': 6,
              'attendance.roster_rows': 6, 'attendance.sessions': 1,
              'attendance.review_decisions': 6, 'attendance.finalizations': 1,
              'attendance.result_receipts': 1, 'attendance.mutation_receipts': 1,
              'attendance.audit_log': 1, 'attendance.finalization_outbox': 1}
    rows = {key: [{'item': index} for index in range(count)] for key, count in counts.items()}
    rows['cirrus_migrations.history'] = [dict(event_id=index, migration=name,
        checksum=file_sql(name)[1], operation='apply') for index, name in enumerate(MIGRATIONS, 1)]
    return rows, 'synthetic-constraints'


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
            restore.verify(evidence(), (evidence()[0], 'missing constraint'))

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
        with patch.object(restore, 'TemporaryPostgres', return_value=manager) as factory:
            with self.assertRaisesRegex(RuntimeError, '18.7'):
                restore.rehearse()
        factory.assert_called_once_with(tempdir='/tmp')
        manager.__exit__.assert_called_once()

    def test_backup_location_without_git_metadata(self):
        with patch.object(Path, 'exists', return_value=False):
            restore.check_backup_location(Path('/tmp/synthetic.dump'))
            with self.assertRaises(RuntimeError):
                restore.check_backup_location(restore.ROOT / 'synthetic.dump')

    def test_main_does_not_print_exception_details(self):
        with patch.object(restore.subprocess, 'run', side_effect=OSError('secret-marker')) as run:
            with self.assertRaises(RuntimeError) as caught:
                restore.command(['pg_dump'], {})
        self.assertNotIn('secret-marker', str(caught.exception))
        self.assertIs(run.call_args.kwargs['stdout'], subprocess.DEVNULL)
        self.assertIs(run.call_args.kwargs['stderr'], subprocess.DEVNULL)


@unittest.skipUnless(os.getenv('CIRRUS_POSTGRES_TESTS') == '1', 'PostgreSQL opt-in')
class RestorePostgresTests(unittest.TestCase):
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
        with TemporaryPostgres() as cluster:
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
