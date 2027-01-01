"""Offline Phase C factory contract; all identities and evidence are synthetic."""
import json
import os
import ssl
import subprocess
import sys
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


@unittest.skipUnless(hasattr(os, 'O_PATH') and hasattr(os, 'geteuid'), 'Linux O_PATH file policy')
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

    def test_symlinks_at_each_parent_and_final_component_are_rejected(self):
        first = self.folder / 'first'
        second = first / 'second'
        second.mkdir(parents=True)
        target = second / 'scopes.json'
        self.write_private(target, self.scopes.read_text(encoding='utf-8'))
        (self.folder / 'first-link').symlink_to(first, target_is_directory=True)
        (first / 'second-link').symlink_to(second, target_is_directory=True)
        (second / 'file-link').symlink_to(target)
        for path in (self.folder / 'first-link' / 'second' / 'scopes.json',
                     first / 'second-link' / 'scopes.json', second / 'file-link'):
            with self.subTest(path=path):
                self.settings['CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE'] = str(path)
                with self.assertRaises(ValueError):
                    self.make_factory()

    @unittest.skipUnless(hasattr(os, 'geteuid') and os.geteuid() == 0,
                         'requires root to create a root-owned 0711 layout and drop UID')
    def test_factory_as_unprivileged_uid_in_runner_traverse_only_layout(self):
        uid = 65534
        self.folder.chmod(0o711)
        run_dir = self.folder / 'run'
        services = run_dir / 'services'
        uploader = services / 'uploader'
        uploader.mkdir(parents=True)
        run_dir.chmod(0o711)
        services.chmod(0o711)
        uploader.chmod(0o700)
        os.chown(uploader, uid, uid)
        scope_file = uploader / 'module-scopes.json'
        credential_file = uploader / 'credential.json'
        self.write_private(scope_file, self.scopes.read_text(encoding='utf-8'))
        self.write_private(credential_file, json.dumps(CREDENTIAL))
        for path in (scope_file, credential_file):
            os.chown(path, uid, uid)
            path.chmod(0o400)
        for path in (run_dir, services):
            self.assertEqual(path.stat().st_uid, 0)
            self.assertEqual(path.stat().st_mode & 0o777, 0o711)
        self.assertEqual(uploader.stat().st_uid, uid)
        self.assertEqual(uploader.stat().st_mode & 0o777, 0o700)
        self.assertEqual(scope_file.stat().st_uid, uid)
        self.assertEqual(scope_file.stat().st_mode & 0o777, 0o400)
        script = r'''
import json, os, sys
from unittest.mock import patch
from services.attendance.__main__ import _factory
from services.auth.keystone import ModuleMapping
from services.auth.policy import Scope, allows

run_dir, scope_file, credential_file, uid = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
os.setgroups([])
os.setgid(uid)
os.setuid(uid)
assert os.geteuid() == uid
try:
    fd = os.open(run_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
except PermissionError:
    pass
else:
    os.close(fd)
    raise AssertionError('O_RDONLY unexpectedly opened the 0711 root-owned directory')
os.environ.update({'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE': scope_file,
                   'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE': credential_file,
                   'CIRRUS_KEYSTONE_CA_FILE': 'synthetic-ca',
                   'CIRRUS_KEYSTONE_SERVICE_PROJECT_ID': 'service-project'})
with patch('services.auth.keystone.ssl.create_default_context'), \
        patch('services.auth.keystone.urllib.request.build_opener'):
    validator = _factory('services.auth.keystone:attendance_validator')
assert dict(validator.module_map) == {'synthetic-module': ModuleMapping('synthetic-project', 'teacher')}
assert validator.grant_resolver is None
body = json.dumps({'token': {'user': {'id': 'synthetic-teacher'},
                           'project': {'id': 'synthetic-project'}, 'roles': [{'name': 'teacher'}],
                           'methods': ['password'], 'expires_at': '2099-01-01T00:00:00Z'}}).encode()
with patch.object(validator, '_service_token', return_value='synthetic-service'), \
        patch.object(validator, '_request', return_value=(200, {}, body)):
    identity = validator.validate('synthetic-bearer')
assert not identity.human and identity.module_permissions == {}
rule = {'allowed_roles': ['teacher'], 'required_permission': 'attendance.upload', 'module_scope_required': True}
assert not allows(identity, rule, Scope('synthetic-project', 'synthetic-module'))
print('UID', os.geteuid(), 'O_RDONLY denied; factory loaded map; no resolver denied upload')
'''
        result = subprocess.run([sys.executable, '-c', script, str(run_dir), str(scope_file),
                                 str(credential_file), str(uid)], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('O_RDONLY denied; factory loaded map; no resolver denied upload', result.stdout)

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
