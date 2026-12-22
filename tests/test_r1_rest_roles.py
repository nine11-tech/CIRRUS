"""R1 synthetic stack database boundaries."""
import unittest

from tests.integration.r1_rest import r1_stack


class RuntimeAccessTests(unittest.TestCase):
    def test_connections_are_scoped_to_the_launched_process(self):
        roles = {name: object() for name in r1_stack.GRANTS}
        self.assertEqual(r1_stack.connections('students', roles), {'dsn': roles['students_api']})
        self.assertEqual(r1_stack.connections('attendance', roles), {'dsn': roles['attendance_api']})
        # The worker reaches Attendance data only through the #147 dispatcher hand-off.
        self.assertEqual(r1_stack.connections('worker', roles), {'worker_dsn': roles['recognition_worker']})
        for process in ('gateway', 'attendance-tls', 'auth', 'keystone-standin', 'recognition'):
            self.assertEqual(r1_stack.connections(process, roles), {})
        handed_out = [dsn for process in ('students', 'attendance', 'worker', 'recognition', 'gateway')
                      for dsn in r1_stack.connections(process, roles).values()]
        self.assertEqual(len(handed_out), len(set(map(id, handed_out))))

    def test_no_relay_login_and_attendance_updates_only_what_147_writes(self):
        grants = r1_stack.GRANTS
        self.assertEqual(set(grants), {'students_api', 'attendance_api', 'recognition_api', 'recognition_worker'})
        self.assertNotIn('relay', ' '.join(grants.values()))
        updates = {' '.join(line.split()) for line in grants['attendance_api'].splitlines() if 'UPDATE' in line}
        self.assertEqual(updates, {
            'GRANT UPDATE(revision, current_result_id) ON attendance.sessions TO attendance_api;',
            'GRANT UPDATE(row_count) ON attendance.roster_snapshots TO attendance_api;',
            'GRANT UPDATE(state, stored_at) ON attendance.photo_upload_requests TO attendance_api;',
            # New for #147 c851a41: photo selection and the dispatcher's published timestamp.
            'GRANT UPDATE(photo_id) ON attendance.selected_photos TO attendance_api;',
            'GRANT UPDATE(published_at) ON attendance.outbox TO attendance_api;',
        })
        for role, sql in grants.items():
            self.assertNotRegex(sql, r'DELETE|TRUNCATE|ALL PRIVILEGES|UPDATE ON', role)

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
