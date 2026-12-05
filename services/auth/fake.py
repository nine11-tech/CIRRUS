"""Synthetic Keystone adapter. Use only in development with synthetic data."""
from dataclasses import dataclass
from hashlib import sha256

from .policy import Identity

PROJECT = 'synthetic-project'
MODULE = 'synthetic-module'


@dataclass(frozen=True)
class TokenRecord:
    identity: Identity
    expires_at: int
    revoked: bool = False


class FakeKeystone:
    def __init__(self, records, *, clock):
        self._records = dict(records)
        self._clock = clock

    def validate(self, credential):
        entry = self._records.get(credential)
        if entry is None or entry.revoked or entry.expires_at <= self._clock():
            return None
        return entry.identity


def demo_credential(profile):
    """Derive a public, deterministic development-only credential."""
    return sha256(f'cirrus-synthetic-auth/{profile}'.encode()).hexdigest() + '~'


def demo_validator():
    self_permissions = frozenset({'auth.self.read', 'auth.access-check'})
    teacher = Identity('synthetic-teacher', PROJECT, frozenset({'teacher'}), True, self_permissions,
                       module_permissions={MODULE: frozenset({
                           'students.read', 'attendance.read', 'students.roster.read',
                       })})
    admin = Identity('synthetic-admin', PROJECT, frozenset({'admin'}), True, self_permissions,
                     project_permissions=frozenset({'students.manage'}),
                     module_permissions={MODULE: frozenset({'students.read'})})
    student = Identity('synthetic-student-subject', PROJECT, frozenset({'student'}), True)
    return FakeKeystone({
        demo_credential('teacher'): TokenRecord(teacher, 2),
        demo_credential('admin'): TokenRecord(admin, 2),
        demo_credential('student'): TokenRecord(student, 2),
        demo_credential('expired'): TokenRecord(teacher, 1),
        demo_credential('revoked'): TokenRecord(teacher, 2, revoked=True),
    }, clock=lambda: 1)
