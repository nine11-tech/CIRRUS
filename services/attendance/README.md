# services/attendance
SCAFFOLDED — Human-reviewed attendance and P/A exports.
No Attendance HTTP runtime or passing deployment is implied.

S03-07 adds the independent `retention.worker` maintenance library for private
synthetic photo metadata. It does not depend on S03-01 or implement attendance
decisions. See the [runbook](../../docs/operations/privacy-retention.md) and
[evidence](../../docs/evidence/sprint-3/S03-07.md).

S01-08 [OpenAPI v1](../../contracts/http/v1/attendance.openapi.json) describes session
snapshots, photo coordination, reconciliation, explicit human review, finalization
and P/A export. See [business constraints and pending team decisions](../../contracts/README.md).
Unreviewed recognition never finalizes an absence.

S01-02 V1 business rules and local synthetic acceptance examples are documented in
[attendance rules](../../docs/domain/attendance-rules.md). R3 accepted the initial
specification; R1/R4 validation remains pending. The test-only adapter is not a
service implementation, REST/Kafka contract or database schema.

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
