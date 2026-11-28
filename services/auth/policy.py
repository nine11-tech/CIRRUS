"""Trusted Keystone context and contract-driven authorization for application APIs."""
from dataclasses import dataclass, field
import re
from typing import Mapping, Protocol

BEARER = re.compile(r'Bearer +([A-Za-z0-9._~+/\-]+=*)', re.ASCII | re.IGNORECASE)
MAX_AUTHORIZATION = 8192


@dataclass(frozen=True)
class Identity:
    """Current grants for one verified subject and one scoped project."""

    subject_id: str
    project_id: str
    roles: frozenset[str]
    human: bool
    self_permissions: frozenset[str] = frozenset()
    project_permissions: frozenset[str] = frozenset()
    module_permissions: Mapping[str, frozenset[str]] = field(default_factory=dict)

    @property
    def effective_roles(self) -> frozenset[str]:
        return self.roles - {'worker'} if self.human else self.roles


class TokenValidator(Protocol):
    def validate(self, credential: str) -> Identity | None:
        """Return current scoped grants, or None for invalid, expired or revoked credentials."""


@dataclass(frozen=True)
class Scope:
    """Resource metadata resolved by the owning service, or its configured admin project."""

    project_id: str
    module_id: str | None = None
    recipient_id: str | None = None
    delegated_subjects: frozenset[str] = frozenset()


def authenticate(headers, validator: TokenValidator) -> Identity | None:
    if len(headers) != 1 or len(headers[0]) > MAX_AUTHORIZATION:
        return None
    match = BEARER.fullmatch(headers[0])
    return validator.validate(match[1]) if match else None


def allows(identity: Identity, rule, scope: Scope | None = None, *, teacher_recipient=False):
    roles = identity.effective_roles.intersection(rule['allowed_roles'])
    if not roles or (rule.get('human_only') and not identity.human):
        return False
    if rule.get('service_only') and identity.human:
        return False
    permission = rule['required_permission']
    if rule.get('project_scope_required'):
        return (scope is not None and scope.project_id == identity.project_id
                and permission in identity.project_permissions)
    if rule.get('module_scope_required'):
        if scope is None or scope.project_id != identity.project_id or scope.module_id is None:
            return False
        if teacher_recipient and roles == {'teacher'}:
            if identity.subject_id != scope.recipient_id and identity.subject_id not in scope.delegated_subjects:
                return False
        return permission in identity.module_permissions.get(scope.module_id, ())
    return permission in identity.self_permissions
