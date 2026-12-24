# S03-07 internal retention contract v1

This is an injected Python maintenance boundary, not a new service, public REST
endpoint or Kafka topic. Existing HTTP and versioned Kafka wire schemas are
unchanged. No photos, embeddings, tokens or object bodies cross this boundary.

Owner entry points: services.students.retention.worker and
services.attendance.retention.worker. Each instance receives only its owner's
connection factory and private fixture Swift container. Auth supplies a fresh,
verified Identity through TokenValidator.validate on every operation. Require the
configured Keystone project and exact worker subject, human=false, role worker,
and project permission students.manage or attendance.upload respectively. These
are explicit maintenance grants for dedicated service credentials; module grants,
human admin credentials and caller role/project assertions do not qualify.
Deployment must not grant these credentials to web users.

| Operation | Inputs | Result / invariant |
| --- | --- | --- |
| plan | Existing owner-local resource_id, transient credential, correlation_id | Durable job_id; no Swift effect. Repeat returns original immutable policy. Missing metadata or wrong scope fails closed. |
| run | job_id, transient credential, correlation_id, attempt_id | One recorded scheduling/reconciliation outcome. Reuse the same attempt and correlation to recover its receipt; use a new attempt ID for a new try. intent/absence are reserved IDs. |
| run_batch | Transient credential, correlation_id, limit 1..1000 (default 100) | Bounded job_id-to-outcome map. Pending or due jobs rotate by last attempt; completed and confirmed active jobs are excluded. Invoke on later ticks to retry failures. |

Identifiers use the existing 1..64 ASCII alphanumeric/underscore/hyphen profile.
Swift object names must start synthetic- and belong to the configured private
container. An intent binds the object ETag and student/session identifier obtained
from PostgreSQL, not from a request. One resource and object key have one lifetime;
new objects require new keys after completion. No legacy row is opted in implicitly.

Policy comes from explicit synthetic configuration. At mode sends X-Delete-At;
after mode sends a positive X-Delete-After with a five-second skew guard. A HEAD
readback must verify the actual X-Delete-At. Recovered existing headers do not
renew retention. Unconfirmed overdue intents may schedule a future expiry and
record schedule_verified_late. A pre-existing unexpected header is quarantined
as expiry_mismatch; operators must investigate rather than silently replace it.

The owner's retention_jobs joins retention_audit by job_id. Together they contain
service/resource and object identity, synthetic-v1 policy, configured seconds,
header mode, planned/verified expiry, completion time, attempt/correlation IDs,
actor, database role, transaction ID, observation time and fixed event code.
No arbitrary payload or exception text is accepted in audit columns.

Success events distinguish intent_created, schedule_verified (or
schedule_verified_late), api_absence_observed and metadata_deleted (or
metadata_already_missing). Other terminal events include not_due, object_present,
already_completed, metadata_missing, metadata_mismatch, swift_unavailable,
object_mismatch, object_absent, expiry_mismatch, clock_skew and invalid_expiry.
An attempt_started with no result is **unconfirmed**, including after a crash or
database failure. It is not deletion or rollback evidence. A correlation change
for an existing attempt returns attempt_conflict. Auth/scope/validation failures
raise fixed RetentionError codes before effects; raw dependency details are never
returned. A database_unconfirmed response can represent a lost commit response:
replay before drawing conclusions.

Cleanup requires the expiry boundary and a successful owner-scoped object HEAD
returning 404. A 401/403/redirect/timeout/5xx is not absence. A 200 preserves
metadata, even after expiry. Object HEAD includes X-Newest: true. The absence
observation and metadata cleanup commit atomically; retries cannot add duplicate
success receipts. Swift API absence does not establish physical or backup erasure.
