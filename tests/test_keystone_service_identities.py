"""Service identities: exact rights from the reviewed private map, and nothing else."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest

from services.auth import keystone as subject
from services.auth.http import verified_identity
from services.auth.policy import Scope, allows
from tests.keystone_fixtures import (ATTENDANCE_SERVICE, MODULE, OTHER_MODULE, PROJECT, RECOGNITION_SERVICE,
                                     SERVICE_PROJECT, VALIDATION, FakeKeystone, Reply, allowed_operations, build,
                                     module_scopes, operations, private_json, service_map)

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
FACTORIES = {'auth': subject.auth_validator, 'students': subject.students_validator,
             'attendance': subject.live_attendance_validator, 'recognition': subject.recognition_validator}
MAP = 'CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE'
# What the contracts allow with the reviewed permissions. A contract permission is the
# smallest unit: roster.read also covers a roster by ID, recognition.read also covers jobs,
# and attendance.read also covers finalization metadata.
EXPECTED = {
    ATTENDANCE_SERVICE: {
        'auth': set(), 'attendance': set(),
        'students': {'getCurrentOfficialRoster', 'getRosterSnapshot'},
        'recognition': {'getRecognitionResult', 'getRecognitionJob', 'discoverPhotoRecognitionJob'}},
    RECOGNITION_SERVICE: {
        'auth': set(), 'students': set(), 'recognition': set(),
        'attendance': {'getAttendanceSession', 'listSessionPhotos', 'getAttendanceFinalization'}},
}


class ServiceIdentityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.keystone = FakeKeystone(start=START)

    def validator(self, service, document=None, **settings):
        path = private_json(self.folder, 'services.json', service_map() if document is None else document)
        return build(FACTORIES[service], self.folder, self.keystone, **{MAP: path, **settings})

    def assert_no_rights(self, credential, **settings):
        for service in FACTORIES:
            with self.subTest(service=service):
                identity = self.validator(service, **settings).validate(credential)
                self.assertFalse(identity.human)
                self.assertEqual((identity.self_permissions, identity.project_permissions,
                                  identity.module_permissions), (frozenset(), frozenset(), {}))

    def test_each_identity_gets_exactly_its_calls_in_every_service(self):
        for name, expected in EXPECTED.items():
            for service in FACTORIES:
                with self.subTest(identity=name, service=service):
                    identity = verified_identity(self.validator(service).validate(self.keystone.service_token(name)))
                    self.assertFalse(identity.human)
                    self.assertEqual(allowed_operations(identity), expected[service])

    def test_a_service_can_never_review_draft_finalize_or_write(self):
        # Even a hand-made identity that holds every permission stays below the human-only rules.
        human_only = {name for (_, name), rule in operations().items() if rule.get('human_only')}
        self.assertLessEqual({'reviewAttendance', 'saveAttendanceReviewDraft', 'finalizeAttendance'}, human_only)
        for name in EXPECTED:
            for service in FACTORIES:
                identity = self.validator(service).validate(self.keystone.service_token(name))
                self.assertFalse(allowed_operations(identity) & (human_only | {
                    'storeSessionPhoto', 'createAttendanceSession', 'reconcileAttendance', 'exportAttendance',
                    'createRecognitionJob', 'requestNotification'}))

    def test_rights_stay_on_the_mapped_modules_and_project(self):
        scopes = module_scopes(MODULE, OTHER_MODULE)
        identity = self.validator('attendance', scopes=scopes).validate(self.keystone.service_token(RECOGNITION_SERVICE))
        rule = operations()['attendance', 'getAttendanceSession']
        self.assertTrue(allows(identity, rule, Scope(PROJECT, MODULE)))
        self.assertFalse(allows(identity, rule, Scope(PROJECT, OTHER_MODULE)))
        self.assertFalse(allows(identity, rule, Scope('other-project', MODULE)))

    def test_unknown_subject_wrong_project_role_or_method_gets_nothing(self):
        issue = self.keystone.service_token
        for label, credential in {
            'unknown subject': issue('synthetic-stranger'),
            'wrong project': issue(RECOGNITION_SERVICE, project='other-project'),
            'no worker role': issue(RECOGNITION_SERVICE, roles=('member',)),
            'admin': issue(RECOGNITION_SERVICE, roles=('worker', 'admin')),
            'teacher': issue(RECOGNITION_SERVICE, roles=('worker', 'teacher')),
            'student': issue(RECOGNITION_SERVICE, roles=('worker', 'student')),
            'validation role': issue(RECOGNITION_SERVICE, roles=('worker', 'service')),
            'human login method': issue(RECOGNITION_SERVICE, methods=('password',)),
            'mixed methods': issue(RECOGNITION_SERVICE, methods=('application_credential', 'password')),
            'rescoped login': issue(RECOGNITION_SERVICE, methods=('token',)),
        }.items():
            with self.subTest(label=label):
                self.assert_no_rights(credential)

    def test_only_the_single_role_worker_keeps_the_mapped_rights(self):
        mapped = {ATTENDANCE_SERVICE: {'students': {'students.roster.read'}, 'recognition': {'recognition.read'}},
                  RECOGNITION_SERVICE: {'attendance': {'attendance.read'}}}
        for name, expected in mapped.items():
            for service in FACTORIES:
                with self.subTest(identity=name, service=service, roles=('worker',)):
                    identity = self.validator(service).validate(self.keystone.service_token(name))
                    self.assertEqual(identity.module_permissions,
                                     {MODULE: expected[service]} if service in expected else {})
            for extra in ('reader', 'member', 'synthetic-unknown-role'):
                for roles in (('worker', extra), (extra, 'worker')):
                    with self.subTest(identity=name, roles=roles):
                        self.assert_no_rights(self.keystone.service_token(name, roles=roles))

    def test_the_validation_credential_has_no_application_rights(self):
        issued = self.keystone.service_token(VALIDATION, project=SERVICE_PROJECT, roles=('service',))
        self.assert_no_rights(issued)
        # Not even if somebody lists it in the map and scopes it to the application project.
        document = {VALIDATION: {'project_id': PROJECT, 'modules': [MODULE], 'permissions': ['attendance.read']}}
        self.assert_no_rights(self.keystone.service_token(VALIDATION, roles=('service',)), document=document)

    def test_without_a_map_no_service_has_rights(self):
        for service, factory in FACTORIES.items():
            validator = build(factory, self.folder, self.keystone)
            for name in EXPECTED:
                with self.subTest(service=service, identity=name):
                    self.assertEqual(validator.validate(self.keystone.service_token(name)).module_permissions, {})

    def test_a_revoked_or_expired_service_token_is_refused(self):
        validator = self.validator('attendance')
        credential = self.keystone.service_token(RECOGNITION_SERVICE)
        self.assertTrue(validator.validate(credential).module_permissions)
        self.keystone.tokens[credential].revoked = True
        self.assertIsNone(validator.validate(credential))
        short = self.keystone.service_token(RECOGNITION_SERVICE, lifetime=timedelta(minutes=1))
        self.keystone.advance(minutes=2)
        self.assertIsNone(validator.validate(short))

    def test_an_invalid_map_stops_the_process(self):
        entry = service_map()[RECOGNITION_SERVICE]
        name = RECOGNITION_SERVICE
        for label, document in {
            'json': '{', 'list': [], 'empty': {},
            'duplicate subject': '{"a":%s,"a":%s}' % ((json.dumps(entry),) * 2),
            'subject': {'bad subject': entry},
            'missing field': {name: {key: entry[key] for key in ('project_id', 'modules')}},
            'extra field': {name: entry | {'human': True}},
            'no permission': {name: entry | {'permissions': []}},
            'repeated permission': {name: entry | {'permissions': ['attendance.read'] * 2}},
            'permission text': {name: entry | {'permissions': 'attendance.read'}},
            'no module': {name: entry | {'modules': []}},
            'repeated module': {name: entry | {'modules': [MODULE] * 2}},
            'unreviewed module': {name: entry | {'modules': [OTHER_MODULE]}},
            'module of another project': {name: entry | {'project_id': 'other-project'}},
            **{permission: {name: entry | {'permissions': ['attendance.read', permission]}} for permission in (
                'attendance.review', 'attendance.finalize', 'attendance.upload', 'attendance.reconcile',
                'students.read', 'students.manage', 'recognition.process', 'notifications.deliver', 'unknown')},
        }.items():
            for service in ('students', 'attendance', 'recognition'):
                with self.subTest(label=label, service=service), self.assertRaises(ValueError) as error:
                    self.validator(service, document)
                self.assertNotIn(RECOGNITION_SERVICE, str(error.exception))

    def test_the_loader_and_the_validator_each_refuse_a_write_permission(self):
        entry = service_map()[RECOGNITION_SERVICE] | {'permissions': ['attendance.finalize']}
        path = private_json(self.folder, 'services.json', {RECOGNITION_SERVICE: entry})
        modules = {MODULE: subject.ModuleMapping(PROJECT, 'teacher')}
        with self.assertRaises(ValueError):
            subject._service_identities(path, modules)
        with self.assertRaises(ValueError):
            subject.KeystoneValidator(
                self.keystone.validation, cafile='synthetic-ca', service_project=SERVICE_PROJECT, module_map=modules,
                service_map={RECOGNITION_SERVICE: subject.ServiceGrant(
                    PROJECT, frozenset({MODULE}), frozenset({'attendance.finalize'}))}, opener=self.keystone)

    def test_an_unsafe_map_file_stops_the_process(self):
        path = Path(private_json(self.folder, 'services.json', service_map()))
        link, hard = Path(self.folder, 'link.json'), Path(self.folder, 'hard.json')
        link.symlink_to(path)
        parent = Path(self.folder, 'parent')
        parent.symlink_to(self.folder)

        def start(value):
            return build(subject.live_attendance_validator, self.folder, self.keystone, **{MAP: str(value)})

        start(path)
        for unsafe in (link, parent / 'services.json', Path(self.folder), Path(self.folder, 'missing'), 'services.json', ''):
            with self.subTest(path=unsafe), self.assertRaises(ValueError):
                start(unsafe)
        for mode in (0o444, 0o640, 0o700):
            path.chmod(mode)
            with self.subTest(mode=oct(mode)), self.assertRaises(ValueError):
                start(path)
        path.chmod(0o400)
        os.link(path, hard)
        with self.assertRaises(ValueError):
            start(path)


class ValidatorTokenReuseTests(unittest.TestCase):
    """The validator's own token is reused. Nothing about the caller is."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.keystone = FakeKeystone(start=START)
        path = private_json(folder.name, 'services.json', service_map())
        self.validator = build(subject.live_attendance_validator, folder.name, self.keystone, **{MAP: path})

    def calls(self, credential):
        before = len(self.keystone.calls)
        self.validator.validate(credential)
        return self.keystone.calls[before:]

    def test_every_request_checks_the_caller_again(self):
        teacher, service = self.keystone.login(), self.keystone.service_token(RECOGNITION_SERVICE)
        groups = ('GET', '/users/synthetic-teacher/groups')
        roles = ('GET', f'/projects/{PROJECT}/groups/synthetic-teachers/roles')
        checks = [('GET', '/auth/tokens'), groups, roles, groups]
        self.assertEqual(self.calls(teacher), [('POST', '/auth/tokens'), *checks])
        for _ in range(3):
            self.assertEqual(self.calls(teacher), checks)
            self.assertEqual(self.calls(service), [('GET', '/auth/tokens')])

    def test_renewed_before_expiry_and_after_keystone_refuses_it(self):
        teacher = self.keystone.token(lifetime=timedelta(days=1))
        self.calls(teacher)
        self.keystone.advance(minutes=58)
        self.assertNotIn(('POST', '/auth/tokens'), self.calls(teacher))
        self.keystone.advance(minutes=1, seconds=30)
        self.assertIn(('POST', '/auth/tokens'), self.calls(teacher))
        # Revoked early: one renewal, and the caller is still checked properly.
        for value, token in self.keystone.tokens.items():
            token.revoked = token.subject == VALIDATION
        self.assertTrue(self.validator.validate(teacher).module_permissions)

    def test_a_validation_credential_that_stays_refused_is_an_error(self):
        teacher = self.keystone.login()
        self.keystone.fault = lambda method, _path: Reply(401) if method == 'GET' else None
        with self.assertRaises(subject.IdentityUnavailable):
            self.validator.validate(teacher)
        self.assertLessEqual(len(self.keystone.calls), 5)

    def test_parallel_requests_share_one_token_request(self):
        teacher = self.keystone.login()
        self.keystone.calls.clear()
        start, results = threading.Barrier(8), []

        def check():
            start.wait()
            results.append(bool(self.validator.validate(teacher).module_permissions))

        threads = [threading.Thread(target=check) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results, [True] * 8)
        self.assertEqual(self.keystone.calls.count(('POST', '/auth/tokens')), 1)


if __name__ == '__main__':
    unittest.main()
