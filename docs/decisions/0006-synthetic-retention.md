# ADR 0006 — S03-07 synthetic expiry and owner-local reconciliation

Status: implemented library and synthetic tests; live Swift/Keystone deployment
and institutional production retention approval remain unverified/pending.
Owner: R3, mizolah123. Related to #44.

The current dev baseline has Students reference metadata and Attendance photo
metadata, but no Attendance application runtime. S03-07 adds callable maintenance
entry points to both owners without importing S03-01, creating another service,
adding an identity store, or writing another service's database.

Persist a synthetic retention intent before issuing a Swift POST. Store the exact
object identity, owner-local resource binding, test policy and planned deadline.
Verify the server's X-Delete-At using HEAD before recording successful scheduling.
X-Delete-After includes a small clock guard; its confirmed absolute deadline is
authoritative. Reject unsafe configuration, past dates, unexpected expiry, wrong
ETag, wrong container and excessive clock skew. Use fresh owner-scoped Keystone
claims through the existing Auth Identity validator, plus a dedicated worker
subject allowlist and owner-specific project permission. No human maintenance
endpoint is exposed.

Swift owns expiry and physical reaping. The worker never issues DELETE. At or
after the confirmed expiry (planned expiry if scheduling was never confirmed),
HEAD with X-Newest must observe 404 before metadata cleanup. A successful header
write or a local clock tick alone cannot authorize cleanup. A still-visible object
keeps metadata and is retried. A missed scheduling deadline is recovered using a
future deadline and a separate schedule_verified_late event. This extends the
fixture's lifetime explicitly rather than sending a past timestamp.

Each owner has an immutable retention_jobs intent/tombstone and append-only
retention_audit. An attempt start commits before remote work. Row locks serialize
each object; the absence observation, metadata deletion and terminal receipt
commit together. A DB error leaves an unconfirmed start; a lost commit response
is resolved by replaying the same attempt, without claiming rollback or appending
a contradictory failure. Different retry attempts retain their own history.
Object/resource keys cannot be reused or retargeted through the owned metadata
tables after registration.

Published migrations are unchanged. Add students/005 and attendance/002 to the
explicit migration runner. Existing metadata is not enrolled automatically.
Attendance's original photo insert/update guard remains in force; a new delete
guard requires an expired registered fixture with the same object/session identity
and an API-absence observation in the current SQL transaction and database role.
Human reviews, finalizations, roster evidence and P/A decisions are untouched.
Students deletion continues through bind_verified_actor and sensitive_audit.
Existing audit_context lifecycle decisions in ADR 0005 remain pending; this task
does not introduce a general context purge.

Tradeoffs: SQL transactions hold the object lock across bounded HTTP requests;
separate objects use separate transactions. X-Newest reduces stale observations,
but API absence is not proof of replica/disk/backup erasure. Dedicated private
fixture containers and immutable object names are deployment requirements; this
library cannot fence an operator rewriting Swift objects out of band. Audit and
tombstone retention still needs institutional approval before real ingestion.
No automatic deletion of audit history or backups is introduced.

See the [runbook](../operations/privacy-retention.md),
[internal contract](../../contracts/privacy-retention-v1.md) and
[execution evidence](../evidence/sprint-3/S03-07.md).
