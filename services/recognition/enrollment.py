"""S02-10 synthetic enrollment lifecycle with already-authorized scoped claims.

Local dictionaries stand in for private object and embedding adapters. Callers
must obtain verified action grants from the Keystone authorization boundary.
"""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from threading import RLock


class EnrollmentError(ValueError):
    pass


@dataclass(frozen=True)
class Grant:
    project: str
    module: str
    actions: frozenset[str]
    verified: bool = False


@dataclass(frozen=True)
class Consent:
    record_id: str
    project: str
    module: str
    subject: str
    recorded_at: datetime
    permitted: bool


@dataclass(frozen=True)
class Reference:
    reference_id: str
    project: str
    module: str
    subject: str
    consent_id: str
    recorded_at: datetime
    state: str


class SyntheticEnrollment:
    """Retryable lifecycle rehearsal using synthetic descriptors only.

Metadata is retained during cleanup, preventing reads and retaining ownership
when either adapter fails. Successful deletion retains a scoped tombstone so a
retry cannot recreate an erased reference under the same identifier.
"""

    def __init__(self):
        self.references = {}
        self.photos = {}
        self.embeddings = {}
        self._lock = RLock()

    @staticmethod
    def _authorize(grant, project, module, action):
        if (not isinstance(grant, Grant) or grant.verified is not True
                or not isinstance(grant.actions, frozenset)
                or grant.project != project or grant.module != module
                or action not in grant.actions):
            raise EnrollmentError('access_denied')

    def enroll(self, grant, reference_id, consent):
        """Record explicit consent before creating synthetic reference material."""
        if not isinstance(consent, Consent):
            raise EnrollmentError('consent_required')
        self._authorize(grant, consent.project, consent.module, 'reference.enroll')
        if (consent.permitted is not True
                or not isinstance(consent.recorded_at, datetime)
                or consent.recorded_at.tzinfo is None
                or consent.recorded_at.utcoffset() is None):
            raise EnrollmentError('consent_required')
        if any(not isinstance(value, str) or not value.strip() for value in
               (reference_id, consent.record_id, consent.project, consent.module, consent.subject)):
            raise EnrollmentError('missing_identifier')
        record = Reference(reference_id, consent.project, consent.module, consent.subject,
                           consent.record_id, consent.recorded_at.astimezone(timezone.utc), 'pending')
        with self._lock:
            if reference_id in self.references:
                raise EnrollmentError('reference_conflict')
            self.references[reference_id] = record
            # A partial enrollment remains pending and unreadable until deletion.
            self.photos[reference_id] = 'synthetic-reference-photo'
            self.embeddings[reference_id] = 'synthetic-reference-embedding'
            self.references[reference_id] = replace(record, state='active')
            return self.references[reference_id]

    def read(self, grant, reference_id):
        """Return metadata for a reference available to the scoped caller."""
        with self._lock:
            record = self.references.get(reference_id)
            if record is None:
                raise EnrollmentError('reference_missing')
            self._authorize(grant, record.project, record.module, 'reference.read')
            if record.state != 'active':
                raise EnrollmentError('reference_unavailable')
            return record

    def delete(self, grant, reference_id):
        """Erase both adapters, then mark the scoped reference deleted."""
        with self._lock:
            record = self.references.get(reference_id)
            if record is None:
                raise EnrollmentError('reference_missing')
            self._authorize(grant, record.project, record.module, 'reference.delete')
            self.references[reference_id] = replace(record, state='deleting')
            self.embeddings.pop(reference_id, None)
            self.photos.pop(reference_id, None)
            self.references[reference_id] = replace(record, state='deleted')
