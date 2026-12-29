"""Teacher rights from a verified Keystone group assignment, checked on every operation."""
from datetime import datetime, timedelta, timezone
import tempfile
import unittest

from services.auth import keystone as subject
from services.auth.http import verified_identity
from services.auth.policy import Scope, allows
from tests.keystone_fixtures import (GROUP, MODULE, OTHER_MODULE, PROJECT, TEACHER, FakeKeystone, Reply,
                                     allowed_operations, build, module_scopes, operations)

START = datetime(2026, 1, 1, tzinfo=timezone.utc)

# The reviewed table: what a teacher of the module may call, per service.
TEACHER_OPERATIONS = {
    'auth': {'getCurrentIdentity', 'checkModuleAccess'},
    'students': {'getStudent', 'listModules', 'getModule', 'getRosterSnapshot', 'getCurrentOfficialRoster'},
    'attendance': {'createAttendanceSession', 'getAttendanceSession', 'storeSessionPhoto', 'listSessionPhotos',
                   'reconcileAttendance', 'getAttendanceReconciliation', 'reviewAttendance',
                   'saveAttendanceReviewDraft', 'getCurrentAttendanceReview', 'finalizeAttendance',
                   'getAttendanceFinalization', 'exportAttendance'},
    'recognition': {'discoverPhotoRecognitionJob', 'getRecognitionJob', 'getRecognitionResult'},
}
REFUSED = {'createStudent', 'createModule', 'setEnrollment', 'createRosterSnapshot', 'createRecognitionJob',
           'requestNotification', 'getNotificationStatus'}


def factories():
    return {'auth': subject.auth_validator, 'students': subject.students_validator,
            'attendance': subject.live_attendance_validator, 'recognition': subject.recognition_validator}


class TeacherRightsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.keystone = FakeKeystone(start=START)

    def validator(self, service='auth', **settings):
        return build(factories()[service], self.folder, self.keystone, **settings)

    def assert_no_rights(self, credential, **settings):
        for service in factories():
            with self.subTest(service=service):
                identity = self.validator(service, **settings).validate(credential)
                self.assertFalse(identity.human)
                self.assertEqual((identity.self_permissions, identity.project_permissions,
                                  identity.module_permissions), (frozenset(), frozenset(), {}))
                self.assertEqual(allowed_operations(identity), set())

    def test_the_reviewed_table_covers_every_published_operation(self):
        reviewed = set().union(*TEACHER_OPERATIONS.values())
        self.assertEqual({name for _, name in operations()}, reviewed | REFUSED)
        self.assertFalse(reviewed & REFUSED)

    def test_each_service_allows_exactly_its_own_teacher_operations(self):
        for service, expected in TEACHER_OPERATIONS.items():
            with self.subTest(service=service):
                identity = verified_identity(self.validator(service).validate(self.keystone.login()))
                self.assertTrue(identity.human)
                self.assertEqual((identity.subject_id, identity.roles), (TEACHER, frozenset({'teacher'})))
                self.assertEqual(allowed_operations(identity, (service,)), expected)
                if service != 'auth':
                    # A service validator never carries another service's rights.
                    self.assertEqual(allowed_operations(identity), expected)
        # Auth reports the whole set, because /me and access checks answer for every service.
        self.assertEqual(allowed_operations(self.validator('auth').validate(self.keystone.login())),
                         set().union(*TEACHER_OPERATIONS.values()))

    def test_rights_stay_on_the_assigned_module_and_project(self):
        self.keystone.group_roles['other-project', GROUP] = ['teacher']
        scopes = module_scopes() | module_scopes(OTHER_MODULE, project='other-project')
        for service in factories():
            identity = self.validator(service, scopes=scopes).validate(self.keystone.login())
            self.assertEqual(set(identity.module_permissions), {MODULE})
            for module, project in ((OTHER_MODULE, PROJECT), ('unknown-module', PROJECT), (MODULE, 'other-project')):
                with self.subTest(service=service, module=module, project=project):
                    self.assertFalse(any(allows(identity, rule, Scope(project, module))
                                         for rule in operations().values() if rule.get('module_scope_required')))

    def test_missing_group_role_or_project_gives_nothing(self):
        credential = self.keystone.login()
        self.keystone.memberships[TEACHER] = {'unrelated-group'}
        self.assert_no_rights(credential)
        self.keystone.memberships[TEACHER] = {GROUP}
        self.keystone.group_roles[PROJECT, GROUP] = ['member']
        self.assert_no_rights(credential)
        self.keystone.group_roles[PROJECT, GROUP] = ['teacher']
        self.assert_no_rights(self.keystone.token(project='other-project'))
        self.assert_no_rights(credential, scopes=module_scopes(project='other-project'))

    def test_live_factories_refuse_an_empty_or_missing_module_map(self):
        for service, factory in factories().items():
            with self.subTest(service=service), self.assertRaises(ValueError):
                self.validator(service, scopes={})
        self.assertIsNone(build(subject.attendance_validator, self.folder, self.keystone).grant_resolver)

    def test_stale_evidence_and_revoked_token(self):
        credential = self.keystone.login()
        for service in factories():
            validator = self.validator(service)
            self.keystone.fault = lambda *_: self.keystone.advance(seconds=6)
            with self.subTest(service=service):
                self.assertEqual(allowed_operations(validator.validate(credential)), set())
            self.keystone.fault = None
        self.keystone.tokens[credential].revoked = True
        for service in factories():
            self.assertIsNone(self.validator(service).validate(credential))

    def test_a_token_with_another_known_role_gets_nothing(self):
        for extra in ('admin', 'worker', 'student'):
            self.keystone.group_roles[PROJECT, GROUP] = ['teacher', extra]
            before = len(self.keystone.calls)
            self.assert_no_rights(self.keystone.token(roles=('teacher', extra)))
            # Refused from the token alone: no group is read for it.
            self.assertFalse([path for _, path in self.keystone.calls[before:] if 'groups' in path])
        self.assert_no_rights(self.keystone.token(roles=('admin',)))

    def test_unrelated_keystone_roles_do_not_block_a_teacher(self):
        identity = self.validator('attendance').validate(self.keystone.token(roles=('teacher', 'member', 'reader')))
        self.assertEqual(allowed_operations(identity), TEACHER_OPERATIONS['attendance'])

    def test_only_a_pure_password_token_gets_teacher_rights(self):
        for methods in (('application_credential',), ('token',), ('password', 'token'), ('password', 'totp'),
                        ('password', 'application_credential')):
            with self.subTest(methods=methods):
                self.assert_no_rights(self.keystone.token(methods=methods))

    def test_a_trust_token_never_acts_as_the_teacher(self):
        # With impersonation, a colleague's own password login yields a token naming the teacher.
        for trust in ({'id': 'synthetic-trust', 'impersonation': True,
                       'trustor_user': {'id': TEACHER}, 'trustee_user': {'id': 'synthetic-colleague'}}, {}):
            with self.subTest(trust=trust):
                credential = self.keystone.token()
                self.keystone.tokens[credential].trust = trust
                self.assert_no_rights(credential)

    def test_validator_and_group_lookup_each_refuse_on_their_own(self):
        validator = self.validator('attendance')
        lookup = validator.grant_resolver
        validator.grant_resolver = lambda who, project, methods, roles: subject.TrustedGrants(
            who, project, methods, roles, frozenset({GROUP}), frozenset({(GROUP, project, 'teacher')}),
            START, START + timedelta(seconds=15), False)
        self.assertTrue(validator.validate(self.keystone.token()).module_permissions)
        self.assertIsNotNone(lookup(TEACHER, PROJECT, frozenset({'password'}), frozenset({'teacher'})))
        for methods, roles in ((('password',), ('teacher', 'admin')), (('password',), ('teacher', 'worker')),
                               (('password',), ('teacher', 'student')), (('password', 'token'), ('teacher',))):
            with self.subTest(methods=methods, roles=roles):
                identity = validator.validate(self.keystone.token(methods=methods, roles=roles))
                self.assertEqual((identity.human, identity.module_permissions), (False, {}))
                self.assertIsNone(lookup(TEACHER, PROJECT, frozenset(methods), frozenset(roles)))

    def test_a_removed_membership_is_refused_on_the_next_request(self):
        credential = self.keystone.login()
        for change in ('membership', 'group role'):
            for service in factories():
                self.keystone.memberships[TEACHER] = {GROUP}
                self.keystone.group_roles[PROJECT, GROUP] = ['teacher']
                validator = self.validator(service)
                with self.subTest(service=service, change=change):
                    self.assertTrue(allowed_operations(validator.validate(credential)))
                    if change == 'membership':
                        self.keystone.memberships[TEACHER] = set()
                    else:
                        self.keystone.group_roles[PROJECT, GROUP] = []
                    self.assertEqual(allowed_operations(validator.validate(credential)), set())

    def test_unavailable_group_lookup_is_an_error_not_a_grant(self):
        credential = self.keystone.login()
        for outcome in (Reply(403), Reply(500), Reply(200, b'{'), TimeoutError('synthetic detail')):
            validator = self.validator('attendance')
            self.keystone.fault = lambda _method, path, outcome=outcome: outcome if 'groups' in path else None
            with self.subTest(outcome=outcome), self.assertRaises(subject.IdentityUnavailable) as error:
                validator.validate(credential)
            self.assertNotIn('synthetic detail', str(error.exception))
            self.keystone.fault = None

    def test_a_refused_lookup_names_only_the_http_status(self):
        credential = self.keystone.login()
        lookups = {'user groups': f'/users/{TEACHER}/groups',
                   'group roles': f'/projects/{PROJECT}/groups/{GROUP}/roles'}
        for name, refused in lookups.items():
            for status in (302, 401, 403, 404, 500):
                self.keystone.fault = lambda _method, path, refused=refused, status=status: (
                    Reply(status, {'error': {'message': 'synthetic detail'}}) if path == refused else None)
                with self.subTest(lookup=name, status=status), \
                        self.assertRaises(subject.IdentityUnavailable) as error:
                    self.validator('attendance').validate(credential)
                # The whole message, so no ID, token, URL or response text can be in it.
                self.assertEqual(str(error.exception), f'Keystone grant lookup failed with HTTP {status}')
                self.assertIsNone(error.exception.__cause__)

    def test_the_evidence_window_is_short(self):
        for service in factories():
            self.assertLessEqual(self.validator(service).max_evidence_age, timedelta(seconds=15))


if __name__ == '__main__':
    unittest.main()
