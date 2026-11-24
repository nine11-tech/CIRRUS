"""S01-03 synthetic, in-memory test adapter. Never authenticates real users.

Context stands in for claims already verified by the Keystone auth boundary.
No network, database, photos, embeddings, tokens or identity store are used.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


class Denied(ValueError):
    """A scenario fails closed without changing synthetic storage."""


@dataclass(frozen=True)
class Context:
    project: str
    roles: frozenset[str]
    modules: frozenset[str]
    verified: bool = False


@dataclass(frozen=True)
class Request:
    project: str
    module: str
    subject: str
    correlation: str
    source: str = 'synthetic'
    consent_recorded: bool = False


@dataclass(frozen=True)
class Record:
    project: str
    module: str
    subject: str
    expires_at: datetime


class PrivacyAdapter:
    """A disposable policy rehearsal, separate from future service contracts."""

    def __init__(self):
        self.objects = {}
        self.references = {}
        self.derived = {}
        self.audit = []

    def _authorize(self, context, request):
        if not context.verified:
            raise Denied('unverified_context')
        if not context.project or context.project != request.project:
            raise Denied('project_scope')
        if not context.roles.intersection({'teacher', 'privacy_admin'}):
            raise Denied('role_scope')
        if 'privacy_admin' not in context.roles and request.module not in context.modules:
            raise Denied('module_scope')
        if not all((request.project, request.module, request.subject, request.correlation)):
            raise Denied('missing_scope')
        if request.source != 'synthetic':
            if request.source == 'real' and not request.consent_recorded:
                raise Denied('consent_missing')
            # Retention/legal basis/institutional approval are still unresolved.
            raise Denied('real_data_disabled')

    def _log(self, action, request, outcome):
        # Caller-controlled identifiers and sensitive data never enter this audit.
        self.audit.append({'action': action, 'outcome': outcome})

    def upload(self, context, request, now):
        """Store only a synthetic descriptor, with a 24-hour TEST-ONLY TTL."""
        try:
            self._authorize(context, request)
            if now.tzinfo is None or now.utcoffset() is None:
                raise Denied('timezone_required')
            key = f'synthetic-{len(self.audit) + 1}'
            record = Record(request.project, request.module, request.subject,
                            now.astimezone(timezone.utc) + timedelta(hours=24))
            self.objects[key] = record
            self.references[key] = 'synthetic-reference'
            self.derived[key] = 'synthetic-derived-descriptor'
        except Denied as error:
            self._log('upload', request, str(error))
            raise
        self._log('upload', request, 'accepted')
        return key

    def delete(self, context, request, key):
        """Rehearse deletion across the three in-memory stores, idempotently."""
        try:
            self._authorize(context, request)
            record = self.objects.get(key)
            if record is None and (key in self.references or key in self.derived):
                raise Denied('ownership_missing')
            if record is not None and (record.project, record.module, record.subject) != (
                    request.project, request.module, request.subject):
                raise Denied('object_scope')
            # Retain trusted scope until every dependent descriptor is removed.
            self.references.pop(key, None)
            self.derived.pop(key, None)
            self.objects.pop(key, None)
        except Denied as error:
            self._log('delete', request, str(error))
            raise
        except OSError:
            self._log('delete', request, 'storage_failure')
            raise
        self._log('delete', request, 'accepted')
