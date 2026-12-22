"""R1 synthetic stack database boundaries."""
import unittest

from tests.integration.r1_rest import r1_stack


class RuntimeAccessTests(unittest.TestCase):
    def test_connections_are_scoped_to_the_launched_process(self):
        roles = {name: object() for name in r1_stack.GRANTS}
        self.assertEqual(r1_stack.connections('students', roles), {'dsn': roles['students_api']})
        self.assertEqual(r1_stack.connections('attendance', roles), {'dsn': roles['attendance_api']})
        self.assertEqual(r1_stack.connections('worker', roles),
                         {'dsn': roles['photo_relay'], 'worker_dsn': roles['recognition_worker']})
        for process in ('gateway', 'attendance-tls', 'auth', 'keystone-standin', 'recognition'):
            self.assertEqual(r1_stack.connections(process, roles), {})

    def test_relay_is_read_only_and_application_roles_do_not_cross_schemas(self):
        grants = r1_stack.GRANTS
        self.assertNotRegex(grants['photo_relay'], r'UPDATE|INSERT|DELETE')
        self.assertIn('attendance.outbox', grants['photo_relay'])
        self.assertNotIn('attendance.', grants['students_api'])
        self.assertNotIn('students.', grants['attendance_api'])
        self.assertIn('students.bind_verified_actor', grants['students_api'])
        self.assertNotIn('INSERT', grants['recognition_api'])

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
