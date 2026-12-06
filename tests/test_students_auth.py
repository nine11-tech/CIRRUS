"""Trusted shared Auth identity adaptation, without a database or real credentials."""
from dataclasses import replace
from email.message import Message
import unittest
from unittest.mock import Mock

from services.auth.policy import Identity
from services.students.http import Principal, authenticate, principal_from_identity
from services.students.store import ServiceError

PROJECT = 'synthetic-project'
MODULE = 'synthetic-module'


def identity(**changes):
    values = dict(
        subject_id='synthetic-subject', project_id=PROJECT, human=True,
        roles=frozenset({'teacher'}),
        self_permissions=frozenset({'auth.self.read'}),
        project_permissions=frozenset(),
        module_permissions={MODULE: frozenset({'students.read', 'students.roster.read'})},
    )
    return Identity(**dict(values, **changes))


class StudentsAuthTests(unittest.TestCase):
    def test_shared_identity_filters_actions_without_promoting_scope(self):
        current = identity(
            self_permissions=frozenset({'auth.self.read', 'students.manage'}),
            project_permissions=frozenset({'students.manage', 'attendance.read'}),
            module_permissions={
                MODULE: frozenset({'students.read', 'students.roster.read', 'recognition.process'}),
                'synthetic-other': frozenset({'attendance.export'}),
            },
        )
        mapped = principal_from_identity(current)
        self.assertEqual(mapped, Principal(
            'synthetic-subject', PROJECT, True, frozenset({'teacher'}),
            frozenset({'students.manage'}),
            frozenset({(MODULE, 'students.read'), (MODULE, 'students.roster.read')}),
        ))
        self.assertIn('recognition.process', current.module_permissions[MODULE])

    def test_unrelated_grants_never_become_students_grants(self):
        mapped = principal_from_identity(identity(
            self_permissions=frozenset({'students.manage'}),
            project_permissions=frozenset({'attendance.export'}),
            module_permissions={MODULE: frozenset({'attendance.read', 'recognition.process'})},
        ))
        self.assertEqual(mapped.project_permissions, frozenset())
        self.assertEqual(mapped.module_grants, frozenset())

    def test_subject_project_human_and_roles_are_preserved(self):
        current = identity(subject_id='synthetic-service', project_id='synthetic-other-project',
                           human=False, roles=frozenset({'admin', 'worker'}))
        mapped = principal_from_identity(current)
        self.assertEqual((mapped.subject_id, mapped.project_id, mapped.human, mapped.roles),
                         (current.subject_id, current.project_id, False, current.roles))

    def test_permission_snapshot_cannot_be_changed_by_validator_after_adaptation(self):
        current = identity()
        mapped = principal_from_identity(current)
        current.module_permissions[MODULE] = frozenset({'students.manage'})
        current.module_permissions['synthetic-new'] = frozenset({'students.manage'})
        self.assertEqual(mapped.module_grants,
                         frozenset({(MODULE, 'students.read'), (MODULE, 'students.roster.read')}))

    def test_invalid_shared_output_is_rejected_before_filtering(self):
        current = identity()
        for invalid in (
            replace(current, subject_id='invalid subject'),
            replace(current, project_id=None),
            replace(current, human='false'),
            replace(current, roles={'teacher'}),
            replace(current, self_permissions=frozenset({'not.a.permission'})),
            replace(current, project_permissions=frozenset({'not.a.permission'})),
            replace(current, module_permissions={'bad module': frozenset({'attendance.read'})}),
            replace(current, module_permissions={MODULE: {'students.read'}}),
            replace(current, module_permissions={MODULE: frozenset({'not.a.permission'})}),
            {'subject_id': 'synthetic-subject'},
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ServiceError) as caught:
                    principal_from_identity(invalid)
                self.assertEqual(caught.exception.status, 503)

    def test_authenticate_accepts_shared_and_legacy_verified_types(self):
        legacy = Principal('synthetic-subject', PROJECT, True, frozenset({'teacher'}),
                           module_grants=frozenset({(MODULE, 'students.read')}))
        headers = Message()
        headers['Authorization'] = 'Bearer synthetic-test-handle'
        for current in (identity(), legacy):
            validator = Mock()
            validator.validate.return_value = current
            self.assertEqual(authenticate(headers, validator).subject_id, current.subject_id)
            validator.validate.assert_called_once_with('synthetic-test-handle')

    def test_invalid_credentials_are_401_and_invalid_output_is_503(self):
        headers = Message()
        headers['Authorization'] = 'Bearer synthetic-test-handle'
        for output, status in ((None, 401), ({'roles': ['admin']}, 503)):
            validator = Mock()
            validator.validate.return_value = output
            with self.assertRaises(ServiceError) as caught:
                authenticate(headers, validator)
            self.assertEqual(caught.exception.status, status)

    def test_invalid_authorization_never_calls_validator(self):
        for values in ([], ['Basic synthetic'], ['Bearer invalid handle'],
                       ['Bearer first', 'Bearer second'], ['Bearer ' + 'x' * 8192]):
            headers = Message()
            for value in values:
                headers['Authorization'] = value
            validator = Mock()
            with self.subTest(values=values):
                with self.assertRaises(ServiceError) as caught:
                    authenticate(headers, validator)
                self.assertEqual(caught.exception.status, 401)
                validator.validate.assert_not_called()
