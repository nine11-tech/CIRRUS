"""Synthetic Keystone API and real Attendance HTTP authorization boundary."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from services.auth.keystone import live_attendance_validator
from test_keystone_attendance import CREDENTIAL, NOW, Opener, Response
from test_keystone_phasec_boundary import request_upload


class Cloud(Opener):
    def __init__(self, fault=None):
        super().__init__()
        self.fault = fault
        self.group_reads = 0
        self.paths = []
        self.elapsed = None

    def open(self, request, timeout):
        path = request.full_url.split('/v3', 1)[1]
        self.paths.append(path)
        if path == '/auth/tokens':
            return super().open(request, timeout)
        if self.fault == 'unavailable':
            return Response(403, {})
        if self.fault == 'timeout':
            raise TimeoutError('synthetic-secret')
        if path.endswith('/groups'):
            self.group_reads += 1
            values = [] if self.fault == 'no-group' or (self.fault == 'removed' and self.group_reads > 1) else [{'id': 'group-1'}]
            key = 'groups'
        elif path == '/projects/synthetic-project/groups/group-1/roles':
            key = 'roles'
            values = [] if self.fault == 'no-role' else [{'id': 'role-1', 'name': 'teacher'}]
        else:
            raise AssertionError('unexpected API request')
        if self.fault == 'unrelated-role' and key == 'roles':
            values.append({'id': 'unrelated-role', 'name': 'Course Admin'})
        if self.elapsed:
            self.elapsed()
        if self.fault == 'duplicate':
            values = values * 2
        return Response(200, {key: values, 'links': {'next': 'https://untrusted/page' if self.fault == 'pagination' else None}})


class LiveResolverTests(unittest.TestCase):
    def factory(self, folder, cloud):
        credential = folder / 'credential.json'
        scopes = folder / 'scopes.json'
        for path, data in ((credential, CREDENTIAL), (scopes, {'synthetic-module': {'project_id': 'synthetic-project', 'required_role': 'teacher'}})):
            path.write_text(json.dumps(data))
            path.chmod(0o400)
        settings = {'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE': str(credential),
                    'CIRRUS_KEYSTONE_CA_FILE': 'synthetic-ca',
                    'CIRRUS_KEYSTONE_SERVICE_PROJECT_ID': 'service-project',
                    'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE': str(scopes)}
        with patch.dict(os.environ, settings, clear=True), patch('services.auth.keystone.ssl.create_default_context'), patch('services.auth.keystone.urllib.request.build_opener', return_value=cloud):
            validator = live_attendance_validator()
        validator.clock = lambda: NOW
        return validator

    def test_factory_http_upload_and_current_grant_revocation(self):
        with tempfile.TemporaryDirectory() as folder:
            cloud = Cloud()
            validator = self.factory(Path(folder), cloud)
            self.assertEqual(request_upload(validator)[0], 201)
            self.assertEqual(cloud.group_reads, 2)
            cloud.fault = 'no-role'
            self.assertEqual(request_upload(validator)[0], 403)
            self.assertEqual(cloud.group_reads, 4)

    def test_lookup_failures_never_upload_or_leak_secrets(self):
        for fault, expected in (('no-group', 403), ('no-role', 403), ('removed', 403),
                                ('unavailable', 503), ('timeout', 503), ('duplicate', 503), ('pagination', 503)):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as folder:
                validator = self.factory(Path(folder), Cloud(fault))
                status, body, calls = request_upload(validator)
                self.assertEqual(status, expected)
                self.assertFalse(calls)
                self.assertNotIn(b'synthetic-secret', body)

    def test_wrong_module_denied(self):
        with tempfile.TemporaryDirectory() as folder:
            cloud = Cloud()
            validator = self.factory(Path(folder), cloud)
            with patch('services.attendance.http.store.session_context', return_value={'module_id': 'other-module', 'finalized': False}):
                self.assertEqual(request_upload(validator)[0], 403)

    def test_slow_lookup_evidence_expires_before_upload(self):
        from datetime import timedelta
        with tempfile.TemporaryDirectory() as folder:
            cloud = Cloud()
            validator = self.factory(Path(folder), cloud)
            now = [NOW]
            validator.clock = lambda: now[0]
            cloud.elapsed = lambda: now.__setitem__(0, now[0] + timedelta(seconds=6))
            self.assertEqual(request_upload(validator)[0], 403)

    def test_service_or_wrong_project_token_cannot_query_grants(self):
        from test_keystone_attendance import document
        for claims in (document(methods=['application_credential']), document(project='other-project')):
            with self.subTest(claims=claims), tempfile.TemporaryDirectory() as folder:
                cloud = Cloud()
                cloud.subject = claims
                validator = self.factory(Path(folder), cloud)
                self.assertEqual(request_upload(validator)[0], 403)
                self.assertEqual(cloud.group_reads, 0)

    def test_unrelated_role_name_with_spaces_does_not_block_teacher(self):
        with tempfile.TemporaryDirectory() as folder:
            cloud = Cloud('unrelated-role')
            from test_keystone_attendance import document
            cloud.subject = document()
            cloud.subject['token']['roles'].append({'name': 'Course Admin'})
            validator = self.factory(Path(folder), cloud)
            self.assertEqual(request_upload(validator)[0], 201)
