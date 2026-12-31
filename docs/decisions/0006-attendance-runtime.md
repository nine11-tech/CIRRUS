# ADR 0006 — Attendance runtime evidence and transactional outbox

Status: implemented locally for S03-01; integration and peer review pending.
Owner: R3. Issue: [#38](https://github.com/nine11-tech/CIRRUS/issues/38).

The S01-09 schema guards complete immutable reviews and unique finalization.
Partial drafts cannot use its complete reviews table without weakening deferred
constraints. S03-01 therefore adds separate append-only drafts, mutation/result
receipts, audit and outbox through a new Attendance migration. Published
migrations and contracts remain unchanged.
All storage is normalized into typed columns, preserving the existing ban on
generic JSON/binary fields. Draft child rows are sealed by their creating
transaction. Receipts reference immutable response evidence; audit references
old/new review revisions. Outbox holds the event identity/version and a finalization
reference, with its envelope derived solely from immutable finalized metadata.

Session operations serialize on the parent row at READ COMMITTED. Finalization
persists final evidence, exact versioned event, audit and receipt atomically.
The publisher locks pending outbox rows and records delivery after broker ack.
Identity survives retries/restarts; a crash between ack and commit can duplicate
network delivery, requiring consumer deduplication.

Students official provenance is verified over authenticated REST then frozen.
Recognition is fetched over authenticated REST on explicit reconciliation:
events deliberately contain no detections. No cross-service SQL, distributed
transaction, automatic absence or competing identity store is introduced.
Shared Auth supplies verified Keystone context and scoped authorization.

Consequences: standalone execution requires a trusted integration factory; live
Keystone/Recognition/Swift adapters and deployment settings remain integration
dependencies. Drafts never count as complete evidence. See the
[service runbook](../../services/attendance/README.md).
