"""R1 synthetic stack database boundaries."""
from pathlib import Path
import tempfile
import unittest

from tests.integration.r1_rest import r1_stack


class RuntimeAccessTests(unittest.TestCase):
    def test_connections_are_scoped_to_the_launched_process(self):
        roles = {name: object() for name in r1_stack.GRANTS}
        self.assertEqual(r1_stack.connections('students', roles), {'dsn': roles['students_api']})
        self.assertEqual(r1_stack.connections('attendance', roles), {'dsn': roles['attendance_api']})
        # The worker reaches Attendance data only through the Attendance dispatcher hand-off.
        self.assertEqual(r1_stack.connections('worker', roles), {'worker_dsn': roles['recognition_worker']})
        for process in ('gateway', 'attendance-tls', 'auth', 'keystone-standin', 'recognition'):
            self.assertEqual(r1_stack.connections(process, roles), {})
        handed_out = [dsn for process in ('students', 'attendance', 'worker', 'recognition', 'gateway')
                      for dsn in r1_stack.connections(process, roles).values()]
        self.assertEqual(len(handed_out), len(set(map(id, handed_out))))

    def test_no_relay_login_and_attendance_updates_only_what_it_writes(self):
        grants = r1_stack.GRANTS
        self.assertEqual(set(grants), {'students_api', 'attendance_api', 'recognition_api', 'recognition_worker'})
        self.assertNotIn('relay', ' '.join(grants.values()))
        updates = {' '.join(line.split()) for line in grants['attendance_api'].splitlines() if 'UPDATE' in line}
        self.assertEqual(updates, {
            'GRANT UPDATE(revision, current_result_id) ON attendance.sessions TO attendance_api;',
            'GRANT UPDATE(row_count) ON attendance.roster_snapshots TO attendance_api;',
            'GRANT UPDATE(state, stored_at) ON attendance.photo_upload_requests TO attendance_api;',
            # Photo selection and the dispatcher's published timestamp.
            'GRANT UPDATE(photo_id) ON attendance.selected_photos TO attendance_api;',
            'GRANT UPDATE(published_at) ON attendance.outbox TO attendance_api;',
        })
        for role, sql in grants.items():
            self.assertNotRegex(sql, r'DELETE|TRUNCATE|ALL PRIVILEGES|UPDATE ON', role)

    def test_the_runner_stops_unless_attendance_only_reads_retention_jobs(self):
        # tests/test_postgresql_r1_rest_roles.py checks the query itself against PostgreSQL.
        self.assertEqual(r1_stack.check_retention_rights(lambda sql: 'retention_jobs SELECT'), ['retention_jobs SELECT'])
        for held in ('', 'retention_jobs INSERT\nretention_jobs SELECT', 'retention_audit SELECT\nretention_jobs SELECT'):
            with self.subTest(held), self.assertRaises(r1_stack.GrantSetupError):
                r1_stack.check_retention_rights(lambda sql: held)

    def test_application_roles_do_not_cross_schemas(self):
        own = {'students_api': 'students', 'attendance_api': 'attendance',
               'recognition_api': 'recognition', 'recognition_worker': 'recognition'}
        for role, schema in own.items():
            sql = r1_stack.GRANTS[role]
            for other in {'students', 'attendance', 'recognition'} - {schema}:
                self.assertNotIn(other + '.', sql, role)
                self.assertNotIn('SCHEMA ' + other, sql, role)
        self.assertIn('students.bind_verified_actor', r1_stack.GRANTS['students_api'])
        self.assertNotIn('INSERT', r1_stack.GRANTS['recognition_api'])
        self.assertNotIn('UPDATE', r1_stack.GRANTS['recognition_worker'])

    def test_failed_seed_does_not_report_resource_ids_or_bodies(self):
        from unittest.mock import patch
        with patch.object(r1_stack.urllib.request, 'urlopen') as send:
            response = send.return_value.__enter__.return_value
            response.status = 403
            response.read.return_value = b'{"detail":"private-body"}'
            with self.assertRaises(RuntimeError) as error:
                r1_stack.api('http://127.0.0.1', 'GET', '/modules/private-id', 'synthetic')
        self.assertIn('403', str(error.exception))
        self.assertNotIn('private-', str(error.exception))


STUB = """import hashlib
from pathlib import Path
MIGRATIONS = {names!r}
def file_sql(name):
    data = (Path(__file__).resolve().parent / 'migrations' / name).read_bytes()
    return data.decode(), hashlib.sha256(data).hexdigest()
"""
BASE = ('students/001_initial.sql', 'recognition/001_results.sql')
RUNTIME = r1_stack.ATTENDANCE_RUNTIME


class MigrationChainTests(unittest.TestCase):
    def checkout(self, *names, changed=None):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        database = Path(folder.name) / 'database'
        for name in names:
            path = database / 'migrations' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('-- changed' if name == changed else f'-- {name}')
        (database / 'migrate.py').write_text(STUB.format(names=names))
        return Path(folder.name)

    def test_a_longer_attendance_checkout_supplies_the_whole_chain(self):
        runner = r1_stack.migration_runner(self.checkout(*BASE), self.checkout(*BASE, RUNTIME))
        self.assertEqual(runner.MIGRATIONS, (*BASE, RUNTIME))

    def test_the_runtime_migration_is_not_added_again(self):
        merged = self.checkout(*BASE, RUNTIME)
        for tree in (merged, self.checkout(*BASE, RUNTIME)):
            self.assertEqual(r1_stack.migration_runner(merged, tree).MIGRATIONS, (*BASE, RUNTIME))

    def test_later_migrations_in_this_checkout_are_kept(self):
        later = (*BASE, RUNTIME, 'attendance/004_retention.sql')
        runner = r1_stack.migration_runner(self.checkout(*later), self.checkout(*BASE, RUNTIME))
        self.assertEqual(runner.MIGRATIONS, later)

    def test_diverging_changed_or_missing_migrations_are_refused(self):
        cases = {
            'diverge': (self.checkout(*BASE, 'students/005_other.sql'),
                        self.checkout(*BASE, RUNTIME, 'attendance/004_retention.sql')),
            'differs': (self.checkout(*BASE), self.checkout(*BASE, RUNTIME, changed=BASE[1])),
            'in neither checkout': (self.checkout(*BASE), self.checkout(*BASE)),
        }
        for message, (root, tree) in cases.items():
            with self.subTest(message), self.assertRaisesRegex(r1_stack.MigrationSetupError, message):
                r1_stack.migration_runner(root, tree)

    def test_history_must_list_each_migration_exactly_once(self):
        class Runner:
            MIGRATIONS = (*BASE, RUNTIME)

            def __init__(self, applied):
                self.applied, self.calls = applied, 0

            def apply(self, database, psql):
                self.calls += 1

            def history(self, database, psql):
                return [[name, 'checksum', 'apply'] for name in self.applied]

        good = Runner((*BASE, RUNTIME))
        self.assertEqual(r1_stack.apply_migrations(good, 'synthetic', 'psql'), [*BASE, RUNTIME])
        self.assertEqual(good.calls, 1)
        for applied in (BASE, (*BASE, RUNTIME, RUNTIME), (RUNTIME, *BASE)):
            with self.subTest(applied), self.assertRaisesRegex(r1_stack.MigrationSetupError, 'exactly once'):
                r1_stack.apply_migrations(Runner(applied), 'synthetic', 'psql')
