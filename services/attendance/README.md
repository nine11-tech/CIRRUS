# services/attendance
Human-reviewed attendance and P/A exports.

S02-19 implements the authorized photo upload path and durable
photo.stored outbox in [http.py](http.py), [photos.py](photos.py),
[store.py](store.py) and [outbox.py](outbox.py). It writes photo bytes only
to private Swift and keeps the object reference, idempotency digest and event
record in attendance-owned PostgreSQL. A Swift or database acknowledgement
failure leaves the stable reservation for same-key recovery; no automatic object
delete follows an ambiguous database acknowledgement.

The server uses the repository's Keystone Identity/TokenValidator interface;
it does not create local users or credentials. Runtime configuration loads
protected database and Swift credentials from owner-only files.

Run `python -m services.attendance` after applying the attendance migrations and
installing `tests/contracts/requirements.lock`,
`services/attendance/requirements.lock` and `tests/kafka/requirements.lock`.
Required settings are `CIRRUS_DATABASE_DSN_FILE`, `CIRRUS_ATTENDANCE_PROJECT_ID`,
`CIRRUS_SWIFT_CONTAINER`, `CIRRUS_SWIFT_PROJECT_ID`,
`CIRRUS_SWIFT_CREDENTIAL_FILE`, `CIRRUS_SWIFT_STORAGE_URL`,
`CIRRUS_SWIFT_CA_FILE`, `CIRRUS_SWIFT_RETENTION_SECONDS`,
`CIRRUS_UPLOAD_CONCURRENCY` (1–4), `CIRRUS_ATTENDANCE_AUTH_FACTORY`,
`CIRRUS_ATTENDANCE_BIND_HOST`, `CIRRUS_ATTENDANCE_PORT`, and
`KAFKA_BOOTSTRAP_SERVERS`. `CIRRUS_MAX_PHOTO_BYTES` must be exactly
`10485760`. The factory must return the trusted Keystone `TokenValidator`; the
service has no local-user fallback. `/healthz` checks database connectivity.

The writer uses create-only Swift PUT and reconciles an ambiguous response with
a metadata-only HEAD. A retry with the same key/body keeps its PostgreSQL
reservation and object ID; a different body gets 409. Expired reservations stop
blocking finalization once their configured Swift retention has elapsed.

Other attendance operations remain scaffolded. This does not claim a live
DevStack deployment or a passing #37 real-component checkpoint.

S01-08 [OpenAPI v1](../../contracts/http/v1/attendance.openapi.json) describes session
snapshots, photo coordination, reconciliation, explicit human review, finalization
and P/A export. See [business constraints and pending team decisions](../../contracts/README.md).
Unreviewed recognition never finalizes an absence.

S01-02 V1 business rules and local synthetic acceptance examples are documented in
[attendance rules](../../docs/domain/attendance-rules.md). The original test-only
adapter remains a stand-in and is not the REST/Kafka contract or PostgreSQL schema.

R1 contract corrections add GET `/sessions/{session_id}/photos`, GET
`/sessions/{session_id}/review` and PUT `/sessions/{session_id}/review-draft` for
refresh recovery. Partial drafts never count as complete reviewed evidence.
CSV requires current module-scoped `attendance.export` on every download.
See the [workflow and revision rules](../../contracts/README.md#frontend-workflow-and-refresh-recovery).

S01-09 adds [attendance-owned SQL migrations](../../database/migrations/attendance/001_initial.sql)
and documents the [ERD and review design](../../docs/architecture/postgresql-schema.md).
The schema ties the session to a local copy of the official roster snapshot.
Finalization requires a complete review of the current recognition evidence,
including resolution of its review flags.
