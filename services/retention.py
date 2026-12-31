"""Shared library for owner-local synthetic retention; this is not a sixth service.

The Students/Attendance entry points fix the SQL owner. Every supplied connection
must target that owner's database, with grants limited to that schema.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import time
from uuid import uuid4

from infrastructure.swift.retention import Policy, Ref, RetentionError, epoch, identifier
from services.auth.http import verified_identity


@dataclass(frozen=True)
class Owner:
    schema: str
    table: str
    key: str
    resource_scope: str
    permission: str


STUDENTS = Owner('students', 'reference_objects', 'reference_id', 'student_id', 'students.manage')
ATTENDANCE = Owner('attendance', 'photo_objects', 'photo_id', 'session_id', 'attendance.upload')


def timestamp(value):
    return datetime.fromtimestamp(value, timezone.utc)


class RetentionWorker:
    def __init__(self, owner, connect, swift, validator, *, project_id, worker_id,
                 policy, data_mode, clock=time.time):
        if owner not in (STUDENTS, ATTENDANCE):
            raise RetentionError('invalid_owner')
        if data_mode != 'synthetic' or type(policy) is not Policy:
            raise RetentionError('synthetic_only')
        self.owner, self.connect, self.swift, self.validator = owner, connect, swift, validator
        self.project_id, self.worker_id = identifier(project_id), identifier(worker_id)
        self.policy, self.clock = policy, clock

    def _authorize(self, credential):
        try:
            identity = verified_identity(self.validator.validate(credential))
        except Exception:
            raise RetentionError('unauthorized') from None
        if (identity.project_id != self.project_id or identity.subject_id != self.worker_id
                or identity.human or 'worker' not in identity.roles
                or self.owner.permission not in identity.project_permissions):
            raise RetentionError('unauthorized')
        return identity.subject_id

    def _metadata(self, db, resource_id):
        owner = self.owner
        # All SQL identifiers are fixed code constants, never API input.
        return db.execute(
            f'SELECT {owner.resource_scope} AS resource_scope, container, object_id, etag '
            f'FROM {owner.schema}.{owner.table} WHERE {owner.key} = %s FOR UPDATE',
            (resource_id,),
        ).fetchone()

    def _audit(self, db, job_id, attempt_id, event, actor, correlation, *, at=None):
        db.execute(
            f'INSERT INTO {self.owner.schema}.retention_audit '
            '(job_id, attempt_id, event, actor_id, correlation_id, occurred_at) '
            'VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (job_id, attempt_id, event) DO NOTHING',
            (job_id, attempt_id, event, actor, correlation, timestamp(epoch(self.clock) if at is None else at)),
        )

    def plan(self, resource_id, *, credential, correlation_id):
        """Persist intent before touching Swift. Existing legacy metadata is opt-in.

        Repeated registration returns the same immutable policy, never renews it.
        Only dedicated synthetic object names in the configured container qualify.
        """
        actor = self._authorize(credential)
        identifier(resource_id)
        identifier(correlation_id)
        now = epoch(self.clock)
        deadline = self.policy.deadline(self.clock)
        owner = self.owner.schema
        try:
            with self.connect() as db:
                # Serialize first registration, even if a metadata row is missing.
                db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))',
                           (owner + ':retention:' + resource_id,))
                existing = db.execute(f'SELECT job_id, project_id, container FROM {owner}.retention_jobs WHERE resource_id = %s',
                                      (resource_id,)).fetchone()
                if existing:
                    if existing['project_id'] != self.project_id or existing['container'] != self.swift.container:
                        raise RetentionError('job_scope')
                    return existing['job_id']
                metadata = self._metadata(db, resource_id)
                if metadata is None:
                    raise RetentionError('metadata_missing')
                ref = Ref(metadata['container'], metadata['object_id'], metadata['etag'])
                if ref.container != self.swift.container:
                    raise RetentionError('swift_scope')
                job_id = uuid4().hex
                db.execute(
                    f'INSERT INTO {owner}.retention_jobs '
                    '(job_id, resource_id, resource_scope, project_id, container, object_id, etag, '
                    'retention_seconds, expiry_mode, planned_expiry, created_at) '
                    'VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)',
                    (job_id, resource_id, metadata['resource_scope'], self.project_id, ref.container,
                     ref.object_id, ref.etag, self.policy.seconds, self.policy.mode, timestamp(deadline), timestamp(now)),
                )
                self._audit(db, job_id, 'intent', 'intent_created', actor, correlation_id, at=now)
            return job_id
        except RetentionError:
            raise
        except Exception:
            raise RetentionError('database_unconfirmed') from None

    def _same_metadata(self, metadata, job):
        return metadata is None or all(metadata[key] == job[key]
                                       for key in ('resource_scope', 'container', 'object_id', 'etag'))

    def run(self, job_id, *, credential, correlation_id, attempt_id):
        """One retryable schedule/reconcile operation. Fresh attempt ID for a new try.

        Starts survive rollback; terminal observations and metadata deletion commit
        together. A replay of the same attempt ID returns its recorded outcome.
        A transport timeout or ambiguous DB commit is never deletion evidence.
        """
        actor = self._authorize(credential)
        for value in (job_id, correlation_id, attempt_id):
            identifier(value)
        if attempt_id in ('intent', 'absence'):
            raise RetentionError('invalid_attempt')
        schema = self.owner.schema
        try:
            with self.connect() as db:
                job = db.execute(f'SELECT * FROM {schema}.retention_jobs WHERE job_id = %s', (job_id,)).fetchone()
                if job is None or job['project_id'] != self.project_id or job['container'] != self.swift.container:
                    raise RetentionError('job_scope')
                self._audit(db, job_id, attempt_id, 'attempt_started', actor, correlation_id)
            with self.connect() as db:
                db.execute("SET LOCAL lock_timeout = '5s'")
                job = db.execute(f'SELECT * FROM {schema}.retention_jobs WHERE job_id = %s FOR UPDATE',
                                 (job_id,)).fetchone()
                started = db.execute(
                    f'SELECT actor_id, correlation_id FROM {schema}.retention_audit '
                    "WHERE job_id = %s AND attempt_id = %s AND event = 'attempt_started'",
                    (job_id, attempt_id),
                ).fetchone()
                if started != {'actor_id': actor, 'correlation_id': correlation_id}:
                    raise RetentionError('attempt_conflict')
                receipt = db.execute(
                    f'SELECT event FROM {schema}.retention_audit '
                    "WHERE job_id = %s AND attempt_id = %s AND event <> 'attempt_started'",
                    (job_id, attempt_id),
                ).fetchone()
                if receipt:
                    return receipt['event']
                db.execute(f'UPDATE {schema}.retention_jobs SET last_attempt_at = %s WHERE job_id = %s',
                           (timestamp(epoch(self.clock)), job_id))
                result = self._run_locked(db, job, actor, correlation_id)
                self._audit(db, job_id, attempt_id, result, actor, correlation_id)
            return result
        except RetentionError:
            raise
        except Exception:
            # A commit can succeed even if its acknowledgement is lost. Do not
            # append a contradictory terminal failure; the durable start is proof
            # of an unconfirmed attempt. Replaying resolves any committed receipt.
            raise RetentionError('database_unconfirmed') from None

    def _run_locked(self, db, job, actor, correlation):
        schema = self.owner.schema
        if job['completed_at'] is not None:
            return 'already_completed'
        metadata = self._metadata(db, job['resource_id'])
        if not self._same_metadata(metadata, job):
            return 'metadata_mismatch'
        now = epoch(self.clock)
        deadline = (job['verified_expiry'] or job['planned_expiry']).timestamp()
        ref = Ref(job['container'], job['object_id'], job['etag'])
        try:
            if now < deadline:
                if job['verified_expiry'] is not None:
                    return 'not_due'
                if metadata is None:
                    return 'metadata_missing'
                actual = self.swift.schedule(ref, target=int(job['planned_expiry'].timestamp()), mode=job['expiry_mode'])
                db.execute(f'UPDATE {schema}.retention_jobs SET verified_expiry = %s WHERE job_id = %s',
                           (timestamp(actual), job['job_id']))
                return 'schedule_verified'
            headers = self.swift.head(ref)
            if headers is not None:
                if job['verified_expiry'] is None and 'x-delete-at' not in headers and metadata is not None:
                    # An intent can outlive a failed initial POST. Schedule the
                    # overdue object in the future instead of sending a past date.
                    actual = self.swift.schedule(ref, target=self.policy_recovery_deadline(), mode=job['expiry_mode'])
                    db.execute(f'UPDATE {schema}.retention_jobs SET verified_expiry = %s WHERE job_id = %s',
                               (timestamp(actual), job['job_id']))
                    return 'schedule_verified_late'
                return 'object_present'
        except RetentionError as error:
            # Only adapter-owned reason enums enter the audit, never exception text.
            return error.code if error.code in {
                'swift_unavailable', 'object_mismatch', 'object_absent', 'expiry_mismatch',
                'clock_skew', 'invalid_expiry',
            } else 'swift_unavailable'
        # This transaction-local observation also authorizes the Attendance
        # schema's narrowly guarded expiry deletion. Rollback removes the proof.
        self._audit(db, job['job_id'], 'absence', 'api_absence_observed', actor, correlation, at=now)
        if metadata is not None:
            if self.owner == STUDENTS:
                db.execute('SELECT students.bind_verified_actor(%s, %s)', (actor, correlation))
            db.execute(f'DELETE FROM {schema}.{self.owner.table} WHERE {self.owner.key} = %s', (job['resource_id'],))
        # Observed API absence and completed local cleanup are separate records.
        # Both roll back if deletion, audit insertion or commit fails.
        db.execute(f'UPDATE {schema}.retention_jobs SET completed_at = %s WHERE job_id = %s',
                   (timestamp(now), job['job_id']))
        return 'metadata_deleted' if metadata is not None else 'metadata_already_missing'

    def policy_recovery_deadline(self):
        from infrastructure.swift.retention import CLOCK_GUARD
        import math

        return math.ceil(epoch(self.clock)) + CLOCK_GUARD + 1

    def run_batch(self, *, credential, correlation_id, limit=100):
        """Bounded periodic hook for the owning service, including pending intents.

        Call again on later ticks after failures. No credential is persisted.
        Each transaction is per object; a failed object cannot delete another's data.
        """
        self._authorize(credential)
        identifier(correlation_id)
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise RetentionError('invalid_limit')
        try:
            with self.connect() as db:
                jobs = db.execute(
                    f'SELECT job_id FROM {self.owner.schema}.retention_jobs '
                    'WHERE project_id = %s AND container = %s AND completed_at IS NULL '
                    'AND (verified_expiry IS NULL OR verified_expiry <= %s) '
                    'ORDER BY last_attempt_at NULLS FIRST, planned_expiry, job_id LIMIT %s',
                    (self.project_id, self.swift.container, timestamp(epoch(self.clock)), limit),
                ).fetchall()
        except Exception:
            raise RetentionError('database_unconfirmed') from None
        results = {}
        for job in jobs:
            try:
                results[job['job_id']] = self.run(job['job_id'], credential=credential,
                                                correlation_id=correlation_id, attempt_id=uuid4().hex)
            except RetentionError as error:
                results[job['job_id']] = error.code
        return results
