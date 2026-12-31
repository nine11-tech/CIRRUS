"""The roster administrator: Keystone role cirrus-admin through a group, for Students only."""
from datetime import datetime, timedelta, timezone
import tempfile
import unittest

from services.auth import keystone as subject
from services.auth.http import verified_identity
from services.auth.policy import Identity, Scope, allows
from tests.keystone_fixtures import (ADMIN_GROUP, ADMINISTRATOR, GROUP, MODULE, OTHER_MODULE, PROJECT, TEACHER,
                                     FakeKeystone, Reply, allowed_operations, build, module_scopes, operations,
                                     private_json, service_map)

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
OTHERS = {'auth': subject.auth_validator, 'attendance': subject.live_attendance_validator,
          'recognition': subject.recognition_validator, 'attendance (no resolver)': subject.attendance_validator}
FACTORIES = {'students': subject.students_validator, **OTHERS}
ROLE = ('cirrus-admin',)
# The reviewed table: everything a roster administrator may call, in any service.
ADMIN_OPERATIONS = {'createStudent', 'createModule', 'setEnrollment', 'createRosterSnapshot',
                    'getCurrentOfficialRoster', 'getRosterSnapshot'}


class RosterAdministratorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.keystone = FakeKeystone(start=START)
        self.keystone.add_administrator()

    def validator(self, service='students', **settings):
        return build(FACTORIES[service], self.folder, self.keystone, **settings)

    def token(self, **changes):
        return self.keystone.token(ADMINISTRATOR, **{'roles': ROLE, **changes})

    def assert_no_rights(self, credential, services=tuple(FACTORIES), **settings):
        for service in services:
            with self.subTest(service=service):
                # verified_identity: a refusal must be a well-formed identity (403), not an error (503).
                identity = verified_identity(self.validator(service, **settings).validate(credential))
                self.assertFalse(identity.human)
                self.assertEqual((identity.self_permissions, identity.project_permissions,
                                  identity.module_permissions), (frozenset(), frozenset(), {}))
                self.assertEqual(allowed_operations(identity), set())

    # Allowed ---------------------------------------------------------------------------
    def test_a_verified_administrator_gets_exactly_the_reviewed_rights(self):
        scopes = {**module_scopes(), OTHER_MODULE: {'project_id': PROJECT, 'required_role': 'other-teachers'}}
        identity = verified_identity(self.validator(scopes=scopes).validate(self.keystone.login(ADMINISTRATOR)))
        rights = frozenset({'students.manage', 'students.roster.read'})
        # Every reviewed module of the project, whatever role its teachers need.
        self.assertEqual(identity, Identity(
            ADMINISTRATOR, PROJECT, frozenset({'admin'}), True, frozenset(), frozenset({'students.manage'}),
            {MODULE: rights, OTHER_MODULE: rights}))
        for module in (MODULE, OTHER_MODULE):
            self.assertEqual(allowed_operations(identity, module=module), ADMIN_OPERATIONS)

    def test_unrelated_keystone_roles_do_not_block_an_administrator(self):
        identity = self.validator().validate(self.token(roles=(*ROLE, 'member', 'reader')))
        self.assertEqual(allowed_operations(identity), ADMIN_OPERATIONS)

    # Scope -----------------------------------------------------------------------------
    def test_rights_stay_on_the_project_and_its_reviewed_modules(self):
        self.keystone.group_roles['other-project', ADMIN_GROUP] = ['cirrus-admin']
        scopes = module_scopes() | module_scopes(OTHER_MODULE, project='other-project')
        identity = self.validator(scopes=scopes).validate(self.token())
        self.assertEqual(set(identity.module_permissions), {MODULE})
        for module, project in ((OTHER_MODULE, PROJECT), ('unknown-module', PROJECT), (MODULE, 'other-project')):
            with self.subTest(module=module, project=project):
                self.assertFalse(any(allows(identity, rule, Scope(project, module)) for rule in operations().values()
                                     if rule.get('module_scope_required')))
        self.assertFalse(any(allows(identity, rule, Scope('other-project')) for rule in operations().values()
                             if rule.get('project_scope_required')))

    def test_a_project_without_a_reviewed_module_or_a_group_role_gives_nothing(self):
        # Another project has no reviewed module, even if the group holds the role there.
        self.keystone.group_roles['other-project', ADMIN_GROUP] = ['cirrus-admin']
        self.assert_no_rights(self.token(project='other-project'))
        self.assertFalse([path for _, path in self.keystone.calls if 'groups' in path])     # not even looked up
        # The project is reviewed, but the group holds the role on another project only.
        del self.keystone.group_roles[PROJECT, ADMIN_GROUP]
        self.assert_no_rights(self.token())

    # Refused tokens --------------------------------------------------------------------
    def test_the_openstack_role_admin_has_no_rights(self):
        for groups, group_roles in (((), ()), ((ADMIN_GROUP,), ('admin',)), ((ADMIN_GROUP,), ROLE)):
            self.keystone.memberships[ADMINISTRATOR] = set(groups)
            self.keystone.group_roles[PROJECT, ADMIN_GROUP] = list(group_roles)
            with self.subTest(groups=groups, group_roles=group_roles):
                self.assert_no_rights(self.token(roles=('admin',)))
        # Not even if a module asks its teachers for it.
        self.assert_no_rights(self.token(roles=('admin',)), scopes={
            MODULE: {'project_id': PROJECT, 'required_role': 'admin'}})

    def test_a_second_cirrus_role_gives_no_rights_in_any_service(self):
        for subject_id, group in ((ADMINISTRATOR, ADMIN_GROUP), (TEACHER, GROUP)):
            for extra in ('teacher', 'admin', 'student', 'worker'):
                roles = (*ROLE, extra)
                self.keystone.group_roles[PROJECT, group] = list(roles)
                before = len(self.keystone.calls)
                with self.subTest(subject=subject_id, extra=extra):
                    self.assert_no_rights(self.keystone.token(subject_id, roles=roles))
                    self.assert_no_rights(self.keystone.token(subject_id, roles=(*roles, 'reader')))
                # Refused from the token alone: no group is read for it.
                self.assertFalse([path for _, path in self.keystone.calls[before:] if 'groups' in path])

    def test_only_a_pure_password_token_counts(self):
        for methods in (('application_credential',), ('token',), ('password', 'token'), ('password', 'totp'),
                        ('password', 'application_credential')):
            with self.subTest(methods=methods):
                self.assert_no_rights(self.token(methods=methods))

    def test_an_application_credential_gets_nothing_even_from_the_service_map(self):
        services = service_map() | {ADMINISTRATOR: {
            'project_id': PROJECT, 'modules': [MODULE], 'permissions': ['students.roster.read']}}
        path = private_json(self.folder, 'services.json', services)
        for roles in (ROLE, (*ROLE, 'worker')):
            with self.subTest(roles=roles):
                self.assert_no_rights(self.token(roles=roles, methods=('application_credential',)),
                                      CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE=path)

    def test_a_trust_token_gets_nothing(self):
        for trust in ({'id': 'synthetic-trust', 'impersonation': True, 'trustor_user': {'id': ADMINISTRATOR},
                       'trustee_user': {'id': 'synthetic-colleague'}}, {}):
            credential = self.token()
            self.keystone.tokens[credential].trust = trust
            with self.subTest(trust=trust):
                self.assert_no_rights(credential)

    # Group assignment ------------------------------------------------------------------
    def test_a_role_assigned_directly_without_a_group_gives_nothing(self):
        for groups in (set(), {'unrelated-group'}, {GROUP}):
            self.keystone.memberships[ADMINISTRATOR] = groups
            with self.subTest(groups=groups):
                self.assert_no_rights(self.token())

    def test_a_change_in_keystone_counts_on_the_next_request(self):
        validator, credential = self.validator(), self.token()

        def rights():
            identity = validator.validate(credential)
            return identity and allowed_operations(identity)

        for undo, change in (
                (lambda: self.keystone.memberships.update({ADMINISTRATOR: {ADMIN_GROUP}}),
                 lambda: self.keystone.memberships.update({ADMINISTRATOR: set()})),
                (lambda: self.keystone.group_roles.update({(PROJECT, ADMIN_GROUP): ['cirrus-admin']}),
                 lambda: self.keystone.group_roles.update({(PROJECT, ADMIN_GROUP): []}))):
            self.assertEqual(rights(), ADMIN_OPERATIONS)
            change()
            self.assertEqual(rights(), set())
            undo()
        self.assertEqual(rights(), ADMIN_OPERATIONS)
        self.keystone.tokens[credential].revoked = True
        self.assertIsNone(rights())

    def test_a_membership_removed_during_the_check_gives_nothing(self):
        def remove(_method, path):
            if path.endswith('/roles'):
                self.keystone.memberships[ADMINISTRATOR] = set()

        self.keystone.fault = remove
        self.assertEqual(allowed_operations(self.validator().validate(self.token())), set())

    def test_slow_evidence_gives_nothing(self):
        self.keystone.fault = lambda *_: self.keystone.advance(seconds=6)
        self.assertEqual(allowed_operations(self.validator().validate(self.token())), set())
        self.assertLessEqual(self.validator().max_evidence_age, timedelta(seconds=15))

    # Failures --------------------------------------------------------------------------
    def test_a_keystone_failure_is_an_error_not_a_grant(self):
        credential = self.token()
        for part in ('/auth/tokens', f'/users/{ADMINISTRATOR}/groups',
                     f'/projects/{PROJECT}/groups/{ADMIN_GROUP}/roles'):
            for outcome in (Reply(403), Reply(500), Reply(200, b'{'), TimeoutError('synthetic detail')):
                validator = self.validator()
                self.keystone.fault = lambda _method, path, part=part, outcome=outcome: (
                    outcome if path == part else None)
                with self.subTest(part=part, outcome=outcome), \
                        self.assertRaises(subject.IdentityUnavailable) as error:
                    validator.validate(credential)
                self.assertNotIn('synthetic detail', str(error.exception))
                self.keystone.fault = None

    # Other services --------------------------------------------------------------------
    def test_every_other_service_gives_this_user_nothing(self):
        before = len(self.keystone.calls)
        self.assert_no_rights(self.token(), services=tuple(OTHERS))
        # They refuse from the token alone.
        self.assertFalse([path for _, path in self.keystone.calls[before:] if 'groups' in path])
        # The Students identity itself also opens nothing under the other services' contract rules.
        identity = self.validator().validate(self.token())
        for service in ('auth', 'attendance', 'recognition', 'notifications'):
            self.assertEqual(allowed_operations(identity, (service,)), set())
        granted = identity.self_permissions.union(identity.project_permissions, *identity.module_permissions.values())
        self.assertEqual(granted, {'students.manage', 'students.roster.read'})

    def test_teachers_and_services_never_receive_students_manage(self):
        path = private_json(self.folder, 'services.json', service_map())
        for service in FACTORIES:
            validator = self.validator(service, CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE=path)
            for credential in (self.keystone.login(), self.keystone.service_token('synthetic-attendance-service')):
                identity = validator.validate(credential)
                with self.subTest(service=service, identity=identity.subject_id):
                    self.assertEqual(identity.project_permissions, frozenset())
                    self.assertFalse(any('students.manage' in rights
                                         for rights in identity.module_permissions.values()))


if __name__ == '__main__':
    unittest.main()
