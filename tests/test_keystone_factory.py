"""Offline Phase C factory contract; all identities and evidence are synthetic."""
import json
import os
import ssl
import tempfile
import unittest
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from services.attendance.__main__ import _factory
from services.auth.keystone import KeystoneValidator, ModuleMapping
from test_keystone_attendance import CREDENTIAL, FRESH, NOW, TEST_MAX_AGE, Opener, document, grants
from test_keystone_phasec_boundary import request_upload


@unittest.skipUnless(hasattr(os, 'O_NOFOLLOW') and hasattr(os, 'geteuid'), 'POSIX file policy')
class KeystoneFactoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.credential = self.folder / 'credential.json'
        self.scopes = self.folder / 'scopes.json'
        self.write_private(self.credential, json.dumps(CREDENTIAL))
        self.write_scopes({'synthetic-module': {'project_id': 'synthetic-project', 'required_role': 'teacher'}})
        self.settings = {'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE': str(self.credential),
                         'CIRRUS_KEYSTONE_CA_FILE': 'synthetic-ca',
                         'CIRRUS_KEYSTONE_SERVICE_PROJECT_ID': 'service-project',
                         'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE': str(self.scopes)}

    def write_private(self, path, value):
        path.write_text(value, encoding='utf-8')
        path.chmod(0o600)

    def write_scopes(self, value):
        self.write_private(self.scopes, json.dumps(value))

    def make_factory(self, opener=None):
        with patch.dict(os.environ, self.settings, clear=True), \
                patch('services.auth.keystone.ssl.create_default_context'), \
                patch('services.auth.keystone.urllib.request.build_opener', return_value=opener or Opener()):
            validator = _factory('services.auth.keystone:attendance_validator')
        validator.clock = lambda: NOW
        return validator

    def test_private_file_loads_exact_mapping_but_never_grants_alone(self):
        for mode in (0o400, 0o600):
            with self.subTest(mode=mode):
                self.scopes.chmod(mode)
                validator = self.make_factory()
                self.assertEqual(dict(validator.module_map),
                                 {'synthetic-module': ModuleMapping('synthetic-project', 'teacher')})
                with self.assertRaises(TypeError):
                    validator.module_map['other'] = ModuleMapping('synthetic-project', 'teacher')
                self.assertIsNone(validator.grant_resolver)
                self.assertIsNone(validator.max_evidence_age)
                self.assertEqual(request_upload(validator)[0], 403)

    def test_invalid_json_and_mapping_shapes_are_rejected(self):
        invalid = ['{', '{"synthetic-module":{},"synthetic-module":{}}',
                   '{"synthetic-module":{"project_id":"synthetic-project",'
                   '"required_role":"teacher","required_role":"teacher"}}',
                   json.dumps({'synthetic-module': {'project_id': 'synthetic-project', 'role': 'teacher'}}),
                   json.dumps({'synthetic-module': {'project_id': 'synthetic-project',
                                                     'required_role': 'teacher', 'extra': True}}),
                   json.dumps({'bad module': {'project_id': 'synthetic-project', 'required_role': 'teacher'}}),
                   json.dumps({'synthetic-module': {'project_id': '', 'required_role': 'teacher'}}),
                   json.dumps({'synthetic-module': {'project_id': 'synthetic-project', 'required_role': []}}),
                   '[]', 'null']
        for raw in invalid:
            with self.subTest(raw=raw):
                self.write_private(self.scopes, raw)
                with self.assertRaisesRegex(ValueError, 'invalid Attendance module scopes file'):
                    self.make_factory()

    def test_unsafe_paths_symlinks_modes_owner_and_hardlinks_rejected(self):
        os.symlink(self.scopes, self.folder / 'link')
        os.symlink(self.folder, self.folder / 'parent-link')
        for path in (self.folder / 'link', self.folder / 'parent-link' / 'scopes.json',
                     Path('relative.json'), self.folder / 'missing'):
            with self.subTest(path=path):
                self.settings['CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE'] = str(path)
                with self.assertRaises(ValueError):
                    self.make_factory()
        self.settings['CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE'] = str(self.scopes)
        self.scopes.chmod(0o644)
        with self.assertRaises(ValueError):
            self.make_factory()
        self.scopes.chmod(0o600)
        with patch('services.auth.keystone._credential', return_value=CREDENTIAL), \
                patch('services.auth.keystone.os.geteuid', return_value=os.geteuid() + 1):
            with self.assertRaises(ValueError):
                self.make_factory()
        os.link(self.scopes, self.folder / 'hardlink')
        with self.assertRaises(ValueError):
            self.make_factory()

    def test_oversized_file_and_empty_supplied_path_rejected(self):
        self.write_private(self.scopes, ' ' * 16385)
        with self.assertRaises(ValueError):
            self.make_factory()
        self.settings['CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE'] = ''
        with self.assertRaises(ValueError):
            self.make_factory()

    def test_maximum_age_required_and_positive_even_after_test_injection(self):
        for age in (None, timedelta(0), timedelta(seconds=-1), 5, True):
            with self.subTest(age=age), self.assertRaises(ValueError):
                KeystoneValidator(CREDENTIAL, cafile='synthetic-ca', service_project='service-project',
                                  grant_resolver=grants, max_evidence_age=age, opener=Opener())
            validator = self.make_factory()
            validator.grant_resolver = grants
            validator.max_evidence_age = age
            self.assertEqual(request_upload(validator)[0], 403)

    def test_http_factory_path_scoped_evidence_and_failures(self):
        valid = grants('synthetic-teacher', 'synthetic-project')
        unscoped = document()
        del unscoped['token']['project']
        domain = document()
        del domain['token']['project']
        domain['token']['domain'] = {'id': 'synthetic-domain'}
        cases = (
            ('valid', Opener(), valid, 201),
            ('project', Opener(subject=document(project='other-project')), valid, 403),
            ('membership', Opener(), replace(valid, group_ids=frozenset()), 403),
            ('assignment', Opener(), replace(valid, assignments=frozenset()), 403),
            ('expired', Opener(), replace(valid, valid_until=NOW), 403),
            ('revoked', Opener(), replace(valid, revoked=True), 403),
            ('old', Opener(), replace(valid, observed_at=NOW - timedelta(days=200),
                                      valid_until=NOW + timedelta(days=200)), 403),
            ('long-window', Opener(), replace(valid, valid_until=FRESH + timedelta(seconds=1)), 403),
            ('service', Opener(subject=document(methods=['application_credential'])), valid, 403),
            ('unscoped', Opener(subject=unscoped), valid, 401),
            ('domain', Opener(subject=domain), valid, 401),
            ('unavailable', Opener(failure=TimeoutError('synthetic-secret')), valid, 503),
            ('tls', Opener(failure=ssl.SSLError('synthetic-secret')), valid, 503),
        )
        for name, opener, evidence, expected in cases:
            with self.subTest(name=name), patch('services.attendance.http.LOGGER.error') as logged:
                validator = self.make_factory(opener)
                validator.max_evidence_age = TEST_MAX_AGE
                validator.grant_resolver = lambda *_: evidence
                status, body, calls = request_upload(validator)
                self.assertEqual(status, expected)
                self.assertEqual(len(calls), int(expected == 201))
                self.assertNotIn(b'synthetic-secret', body)
                self.assertNotIn('synthetic-secret', str(logged.call_args_list))
        validator = self.make_factory()
        validator.max_evidence_age = TEST_MAX_AGE
        validator.grant_resolver = lambda *_: valid
        context = {'module_id': 'other-module', 'finalized': False}
        with patch('services.attendance.http.store.session_context', return_value=context):
            self.assertEqual(request_upload(validator)[0], 403)
