# Attendance service — S03-01

Runnable Python HTTP service and PostgreSQL outbox for issue
[#38](https://github.com/nine11-tech/CIRRUS/issues/38), owned by R3 (`mizolah123`).
Uses the [canonical Attendance OpenAPI](../../contracts/http/v1/attendance.openapi.json),
shared Auth policy and the five-service architecture. No writes to Students,
inference or identity store. Only synthetic development data is approved.

## Run and configure

From the repository root on Linux/WSL, Python 3.12+, with system libpq:

```sh
.venv/bin/python -m pip install --require-hashes \
  -r tests/contracts/requirements.lock -r services/attendance/requirements.lock \
  -r tests/kafka/requirements.lock
python3 -B database/migrate.py apply --database YOUR_EXPLICIT_ATTENDANCE_DATABASE
python3 -m services.attendance --factory your_integrations:attendance_config --port 8083
python3 -m services.attendance --factory your_integrations:attendance_config --mode outbox
```

The operator supplies a trusted local Python factory, never a request field. It
returns `connect` (new connection per call), `validator` (shared Auth
`TokenValidator`), `project_id`, `dependencies` and, for outbox mode, `publisher`.
`store.postgres_connector(dsn)` uses psycopg dict rows, READ COMMITTED, connection,
statement and lock timeouts. Obtain the Attendance-only DSN from a secret manager;
no automatic migration or implicit database target is supplied.

`validator.validate(credential)` must return a current verified
`services.auth.policy.Identity` or None, checking Keystone/Auth expiry,
revocation and scoped grants on every request. Exceptions fail closed with 503.
No JWT assumption, client role header or production fake validator is introduced.
Live Keystone integration is not implemented by this task.

Use `clients.Dependencies` with Students and Recognition `clients.RestClient`
instances. Origins include `/api/v1/students` and `/api/v1/recognition`; each takes
a trusted credential supplier. Supply scoped service credentials with
`students.roster.read` and `recognition.read` for the configured project/modules.
HTTPS verifies system trust roots; redirects and embedded origin credentials are
rejected. `synthetic_http=True` is only for explicit local synthetic adapters.
Origins are deployment configuration, never request input. See [.env.example](.env.example).

`outbox.KafkaPublisher(config)` uses the pinned Kafka client and secret-backed
broker/TLS/SASL configuration. It forces `acks=all`, producer idempotence and bounded
delivery waits. Deploy HTTP behind TLS ingress with private service networking,
resource limits and a supervisor for both processes. Default bind is loopback.
No image build, multi-CPU compatibility or DevStack deployment is claimed.

## REST endpoints

Paths start with `/api/v1/attendance`. All require a valid Bearer credential and
`X-Correlation-ID`; mutations also require `Idempotency-Key`. JSON correlations
must agree. Bodies are bounded to 2 MiB; duplicate JSON fields, invalid constants,
invalid Unicode/NUL and malformed framing fail closed.

| Method/path | Behavior / module permission |
| --- | --- |
| POST `/sessions` | Verify and freeze Students current official roster; `attendance.create` |
| GET `/sessions/{session_id}` | State and revision; `attendance.read` |
| POST `/sessions/{session_id}/reconciliations` | Fetch selected recorded Recognition result; `attendance.reconcile` |
| GET `/sessions/{session_id}/reconciliation` | Ordered P/null proposals and flag IDs, only in review_required; `attendance.read` |
| PUT `/sessions/{session_id}/review-draft` | Append partial draft, advance revision; human `attendance.review` |
| GET `/sessions/{session_id}/review` | Resume latest draft/complete review, including stale/current revision; `attendance.review` |
| POST `/sessions/{session_id}/reviews` | Complete reasoned P/A and flag resolutions; human `attendance.review` |
| POST `/sessions/{session_id}/finalizations` | Finalize current complete review atomically; human `attendance.finalize` |
| GET `/sessions/{session_id}/export` | Authorized and audited CSV; `attendance.export` |
| GET `/sessions/{session_id}/photos` | Stored photo metadata, original upload correlation; `attendance.read` |
| POST `/sessions/{session_id}/photos` | Authorized route returns 503: Swift upload integration unavailable here; `attendance.upload` |

403 denies scope/role/human access, 409 rejects invalid state/binding or replay
conflict, 412 rejects stale revision, 422 rejects invalid cross-row review data,
503 denotes unavailable/malformed dependencies. Errors disclose no raw exception.
CSV/error responses use `Cache-Control: no-store`; export authorization precedes
state inspection or content construction, including repeated downloads.

## Reconciliation and human review

Creation verifies Students official/current flags, requested module/snapshot/
version, unique IDs, provenance, names and original ordering. An existing copy
must match unchanged source, capture time and rows. Superseded rosters return
409; existing sessions keep their frozen copy. Verification occurs at Students
GET time, without a distributed lock against later Students publications.

Recognition must supply a full contract-valid result with the requested result
ID, session, snapshot and roster version. Failed/incomplete or invalid results
leave the current result/review untouched. Duplicate detection IDs are rejected.
Reliable official identities propose P; unknown, ambiguous, low-confidence,
duplicate and outside-roster detections require manual resolution. Missing
students stay undecided. No confidence threshold is invented. Persisted evidence
contains only result references/digest, proposals and flag IDs; candidates and
inference contents stay in Recognition. Digests are sorted JSON SHA-256, not JCS.

Every review binds the exact current result/snapshot/version/revision. Provided
decisions/resolutions must be unique, reasoned and reference official students
or this result's flagged detections; `student_id=null` explicitly excludes a
detection. Complete submission requires one explicit reasoned P/A for every
official student, all flags resolved, and `no_faces_reason` for zero faces.
Drafts may be partial and never make a session finalizable. Actor and time are
server-derived. New results/drafts invalidate older complete reviews. Previously
superseded result IDs cannot be reinstated. Multi-photo fusion and chronological
selection are pending R1/R4 policy; V1 explicitly selects one recorded result.

## PostgreSQL, finalization and audit

The outbox dispatcher exits on database errors and must run under a restarting
supervisor. A broker flush timeout has an ambiguous outcome and may result in
redelivery; consumers must deduplicate by event ID.

The reviewed Sprint 2 PR #160 already introduces attendance migration 002.
This branch and PR #149 also each introduce an attendance 002 migration. Keep
the published migrations unchanged until the team agrees the integration order:
after #160, assign unique successive numbers when integrating #147 and #149,
preserve both migrations and reconcile their shared PostgreSQL CI job. Verify
the combined migration history and upload/outbox behavior before merging.

Published `attendance/001_initial.sql` is unchanged. Additive
`attendance/002_service_runtime.sql` adds mutation/result receipts, append-only
draft revisions with typed decisions/resolutions, audit and outbox after the five existing migrations in the
runner. Reapplying is a no-op; original migration hashes and existing evidence
are preserved. No Students schema changes are introduced.
No generic JSON/binary storage is added. Receipts keep typed response references;
draft children preserve input ordering and are sealed with their creating
transaction. Audit before/after references resolve to immutable review rows.

Each request owns a fresh connection/transaction. Existing sessions lock their
parent row before checking scope, revision, state or child evidence. Advisory
locks serialize first-copy/idempotency races. Receipts are scoped by verified
subject, operation, resource and key; authorization is rechecked before replay.
Identical retries return the original response; different content returns 409.
New keys must satisfy current revision/state requirements.

Finalization rechecks PostgreSQL `assert_review`, then atomically writes the
unique finalization, separate finalizer/reason, audit, outbox and receipt. Nothing
is sent before commit/deferred constraints succeed. Errors roll back all changes
and close the connection. Finalized sessions reject ordinary edits/late results.
The immutable selected review supplies final P/A; CSV follows roster_position,
exact golden header, LF/final newline, standard quoting and UTF-8 without BOM.

Audit includes verified actor, server time, correlation, action, before/after and
reason for drafts, resolutions, decisions and finalization, plus authorized CSV
access. Protected human reasons must not contain biometrics/secrets. Triggers
reject evidence changes/deletion and TRUNCATE, including CASCADE. DB owners can
alter triggers: separate migrator and runtime roles in deployment. Grant the
HTTP role SELECT/INSERT on required Attendance tables and UPDATE on sessions.
The published roster-position trigger also needs UPDATE(row_count) on
roster_snapshots for its SELECT FOR UPDATE; immutable triggers still reject any
actual header change. Grant sequence usage for audit; the publisher needs SELECT and delivery-column
UPDATE on outbox. Neither needs Students SQL privileges. Retention and correction
workflow require separate approval; no automatic purge is provided.

## Kafka outbox and recovery

One immutable outbox event/event_id exists per finalized V1 session. The producer
validates `attendance.generated` v1 and keys by session_id; metadata only, no
roster names, photos, scores or embeddings. `dispatch_one` locks one due row with
`FOR UPDATE SKIP LOCKED`, reconstructs the envelope from immutable typed finalization,
snapshot and outbox metadata, then marks delivery only
after broker acknowledgement. Failure schedules exponential backoff capped below
five minutes. Pending evidence remains durable; monitor attempts/overdue rows and
worker restarts. Arbitrary broker errors are not stored. No producer DLQ/exhaustion
policy is invented.

A crash after broker ack before DB commit can redeliver the exact event/key;
consumers must deduplicate event_id. This is at-least-once network delivery.
Broker idempotence does not remove that restart window. DB outages stop the
worker; a supervisor must restart it after dependency recovery. Never replace
event identity, mark delivery manually without evidence, or delete project data.
The publisher role needs SELECT on finalizations, sessions and roster_snapshots
as well as outbox. Event ID/schema version are frozen in outbox; correlation,
occurred_at and payload derive exclusively from immutable finalized evidence.

## Verification and integration dependencies

```sh
python3 -B -m unittest tests.test_attendance_service -v
CIRRUS_POSTGRES_TESTS=1 python3 -B -m unittest tests.test_postgresql_attendance -v
make validate
make test
make test-postgresql
make ci
git diff --check
```

Tests use private temporary PostgreSQL clusters, shared Auth identities, synthetic
REST adapters and unchanged S01-02 golden fixtures. See
[actual evidence](../../docs/evidence/sprint-3/S03-01.md).
Live Keystone, Recognition detailed-result serving, Swift uploads, actual Kafka
delivery and designated-host qualification require integration. The current
Recognition worker emits completion metadata but does not serve the full result
REST resource; an event alone cannot substitute for its protected detections.
