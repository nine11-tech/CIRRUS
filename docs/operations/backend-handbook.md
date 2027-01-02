# CIRRUS backend and operations handbook

This handbook describes the `dev` baseline and its synthetic local checks. The
authoritative specifications are the [HTTP contracts](../../contracts/http/v1/),
[event contracts](../../contracts/kafka/v1/) and service source. A contract
does not by itself prove that a deployment or an endpoint is operational. The
independent walkthrough and the one clean deployment run in S04-18 / [#79](https://github.com/nine11-tech/CIRRUS/issues/79) remain pending.

## Architecture and trust

The five boundaries are Auth, Students, Recognition, Attendance and
Notifications. Keystone owns identity. The Students schema owns enrollment and
immutable official rosters; Attendance owns its separately captured roster,
sessions, review, finalization and audit. Recognition reads private Swift objects
and provides results; notifications consume approved terminal events. REST
provides synchronous calls, with Kafka envelopes carrying references and
correlation IDs, not photos or embeddings. No service writes another service's
database. See [architecture](../architecture/overview.md),
[database schema](../architecture/postgresql-schema.md) and
[contract boundaries](../../contracts/README.md).

The intended teacher journey is: administrator prepares students, enrollment
and an ordered official roster; a teacher binds a session to its current roster,
uploads a photo to private Swift, reconciles a selected Recognition result over
HTTP, reviews every P/A decision and resolves flagged detections, finalizes, and
downloads CSV. Recognition suggestions are not final attendance. The teacher's
explicit review is required before finalization.

Authentication uses Keystone-scoped identities and current grants; role names
alone do not authorize an operation. The service validates project, module,
permission and, for a teacher, ownership of the session. Authentication and
service credential wiring are described in the [Auth README](../../services/auth/README.md)
and [Attendance README](../../services/attendance/README.md). Never place a real
token in commands, logs, fixtures or this repository. The local tests below use
injected synthetic validators, not live Keystone.

## API reference

Paths below are relative to `/api/v1/students` and `/api/v1/attendance`.
Each operation requires `Authorization: Bearer <scoped Keystone token>` and
`X-Correlation-ID`. Mutations use
`Idempotency-Key`. Required JSON fields are summarized below; optional fields,
types, bounds, nested objects, examples, headers, and complete response schemas
are authoritative in [Students OpenAPI](../../contracts/http/v1/students.openapi.json)
and [Attendance OpenAPI](../../contracts/http/v1/attendance.openapi.json).
For a successful response the listed fields are required; CSV has its own media
type. The scope of `students.manage` for creation is project; roster and
enrollment operations use the module. Other permissions are checked against the
trusted resource scope in the contract. `teacher`, `admin` and `worker` labels
do not confer permission without the corresponding grant.

| Students method and path | Success | Required request fields | Required response fields | Permission / contract roles |
| --- | --- | --- | --- | --- |
| POST `/students` | 201 | student_id, student_name | student_id, student_name | students.manage / admin |
| GET `/students/{student_id}` | 200 | — | student_id, student_name | students.read / teacher, admin, worker |
| GET `/modules` | 200 | — | items | students.read / teacher, admin |
| POST `/modules` | 201 | module_id, module_name | module_id, module_name | students.manage / admin |
| GET `/modules/{module_id}` | 200 | — | module_id, module_name | students.read / teacher, admin, worker |
| PUT `/modules/{module_id}/enrollments/{student_id}` | 200 | state | state | students.manage / admin |
| POST `/modules/{module_id}/rosters` | 201 | source_id, expected_roster_version, students | module_id, snapshot_id, roster_version, source_id, captured_at, students | students.manage / admin |
| GET `/rosters/{snapshot_id}` | 200 | — | module_id, snapshot_id, roster_version, source_id, captured_at, students | students.roster.read / teacher, admin, worker |
| GET `/modules/{module_id}/rosters/current` | 200 | — | module_id, snapshot_id, roster_version, source_id, captured_at, students, official, current | students.roster.read / teacher, admin, worker |

| Attendance method and path | Success | Required request fields | Required response fields | Permission / contract roles |
| --- | --- | --- | --- | --- |
| POST `/sessions` | 201 | module_id, snapshot_id, roster_version | session_id, module_id, snapshot_id, roster_version, state, revision | attendance.create / teacher, admin |
| GET `/sessions/{session_id}` | 200 | — | session_id, module_id, snapshot_id, roster_version, state, revision | attendance.read / teacher, admin, worker |
| POST `/sessions/{session_id}/photos` | 201 | multipart `file`; see contract | photo_id, state, session_id, correlation_id | attendance.upload / teacher, admin |
| GET `/sessions/{session_id}/photos` | 200 | — | items | attendance.read / teacher, admin, worker |
| POST `/sessions/{session_id}/reconciliations` | 200 | recognition_result_id, expected_revision | session_id, module_id, snapshot_id, roster_version, state, revision | attendance.reconcile / teacher, admin, worker |
| GET `/sessions/{session_id}/reconciliation` | 200 | — | session_id, snapshot_id, roster_version, recognition_result_id, revision, review_required, rows, flagged_detection_ids | attendance.read / teacher, admin |
| POST `/sessions/{session_id}/reviews` | 201 | expected_revision, snapshot_id, roster_version, recognition_result_id, decisions, resolutions, reason | review_id, session_id, reviewer_id, reviewed_at, revision, state | attendance.review / teacher, admin |
| PUT `/sessions/{session_id}/review-draft` | 200 | expected_revision, snapshot_id, roster_version, recognition_result_id, decisions, resolutions, reason | review_id, session_id, snapshot_id, roster_version, recognition_result_id, revision, current_revision, state, reviewer_id, saved_at, decisions, resolutions, reason | attendance.review / teacher, admin |
| GET `/sessions/{session_id}/review` | 200 | — | same review fields as draft response | attendance.review / teacher, admin, worker |
| POST `/sessions/{session_id}/finalizations` | 201 | review_id, expected_revision, reason | finalization_id, session_id, module_id, snapshot_id, roster_version, review_id, finalized_by, finalized_at, export_version, state | attendance.finalize / teacher, admin |
| GET `/sessions/{session_id}/finalization` | 200 | — | same finalization fields as POST | attendance.read / teacher, admin, worker |
| GET `/sessions/{session_id}/export` | 200 | — | CSV: student_id, student_name, status | attendance.export / teacher, admin |

The contracts declare error responses 400, 401, 403, 404, 409, 412, 422, 429 and
503; consult each operation for the schema and do not assume every status is
emitted by every implementation path. A missing/invalid identity gives 401;
valid identity without scope gives 403. Malformed headers or bodies give 400;
some semantically invalid values give 422 (see each operation).
An idempotency key replay with the same subject, operation, resource and body
returns the original response; different content using the same key conflicts
with 409. A stale expected roster or session revision can give 412; stale or
conflicting resource state can give 409. Never retry a conflict blindly. The
real HTTP tests also exercise authorization, stale bindings and replay.

The other contracts describe [Auth](../../contracts/http/v1/auth.openapi.json),
[Recognition](../../contracts/http/v1/recognition.openapi.json), and
[Notifications](../../contracts/http/v1/notifications.openapi.json). Check the
service implementation and release configuration before relying on any contract
operation; a contract is not evidence of a deployed endpoint.

## Synthetic local workflow

Use Python 3.12, PostgreSQL 18.7 server binaries on `PATH`, Terraform 1.17.1
(required by `make validate`), and a non-root Linux user. From a clean checkout,
create a virtual environment and install the hash-locked dependencies:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install --require-hashes -r tests/contracts/requirements.lock \
  -r services/students/requirements.lock -r services/attendance/requirements.lock
```

Then run:

```sh
CIRRUS_POSTGRES_TESTS=1 PYTHONPATH=tests python3 -B -m unittest \
  tests.test_postgresql_s03_10 tests.test_s03_10_contracts tests.test_contracts -v
make ha-attendance
make validate
```

The first test suite starts disposable local PostgreSQL and real Students,
Recognition-read and Attendance HTTP servers. It prepares synthetic roster
records, uploads fixture bytes through a synthetic Swift writer, reconciles the
selected result, performs human review and finalization, and compares the CSV to
the [golden output](../../tests/fixtures/attendance/expected-reviewed.csv).
It also checks denial, conflicts, replay and audit/outbox counts. Its exact
requests and assertions are in [the test](../../tests/test_postgresql_s03_10.py).
For a roster request body and its constraints, see the executable test and the
[Students roster example](../../services/students/README.md#import-and-provenance).
Tests use synthetic validators, storage and Recognition adapters. No live
Keystone, Swift or model is asserted by a local pass.

The integrated test's request examples include the following bodies; returned
IDs and revision are taken from preceding responses:

```python
# POST /api/v1/attendance/sessions: expect 201.
selection = {'module_id': module_id, 'snapshot_id': returned_snapshot_id, 'roster_version': 1}
# POST /sessions/{session_id}/reconciliations after two synthetic uploads: expect 200.
reconcile = {'recognition_result_id': result_id, 'expected_revision': 3}
# POST /sessions/{session_id}/finalizations after review: expect 201.
final = {'review_id': returned_review_id, 'expected_revision': returned_revision,
         'reason': 'Synthetic human review'}
```

Run the exact requests and their positive and failure assertions with:

```sh
CIRRUS_POSTGRES_TESTS=1 PYTHONPATH=tests python3 -B -m unittest \
  tests.test_postgresql_s03_10.IntegratedAttendanceHTTPTests.test_official_roster_through_reviewed_http_export -v
```

The test checks 401 for missing/invalid identity, 403 for wrong project/module,
409 for stale selected photo or premature finalization, 412 for stale revision,
and 409 for a new mutation key after finalization. It confirms same-key replay,
six ordered CSV rows and two synthetic photo-outbox records. Generated IDs vary.

The contract assigns `recognition.completed` to Attendance. On `dev`, the
optional [Attendance consumer](../../services/attendance/README.md#optional-recognition-event-consumer-188-proposed)
was merged in [#230](https://github.com/nine11-tech/CIRRUS/pull/230). It runs
as a separate process only with `CIRRUS_ATTENDANCE_RECOGNITION_CONSUMER=1`;
the chart adds no workload for it, and it is absent from installed release Y.
HTTP reconciliation remains the default path. Broker forwarding in the S03-10
tests is a test adapter; see [S03-10 evidence](../evidence/sprint-3/S03-10.md).

## Transactions, events and privacy

The [migration runner](../../database/migrate.py) applies the ordered `MIGRATIONS`
tuple, each with recorded checksum and transactional history. Do not manually
alter published migrations or assume the historical bootstrap manifest is the
full chain. [PostgreSQL operations](postgresql.md) covers order, role separation
and rollback limitations. Roster publication, review/finalization, receipts and
outbox changes use service-owned transactions. An outbox is retried after commit;
a broker acknowledgement is not a universal exactly-once guarantee.

The [Kafka catalogue](../../infrastructure/kafka/topics.json) and
[S03-05 evidence](../evidence/sprint-3/S03-05.md) describe versioned topics,
bounded retry, quarantine and per-consumer DLQs for consumers that exist.
Recognition receipts are not a durable shared exactly-once guarantee. DLQ
records carry diagnostic metadata and correlation rather than event bodies.
Keep Swift containers private, verify access and retention, and minimize object
lifetime. The [retention runbook](privacy-retention.md) is synthetic-only;
production duration, legal basis, deletion and authorization require their own
approved policy. Do not record photographs, embeddings, credentials or real
student data in test evidence.

Use correlation IDs to connect sanitized service logs, events and requests.
[Observability operations](observability.md) describes implemented synthetic
instrumentation, alert checks and their limits; it is not evidence of a live
centralized monitoring stack.

## Deployment, recovery and troubleshooting

Deployment is owned by the authorized integration team on the designated host.
Use [host readiness](host-readiness.md), [checkpoint deployment](checkpoint2-deploy.md),
and [release acceptance](release-acceptance.md) for prerequisites, protected
inputs, image digests and health checks. A successful render or a local test is
not a deployment result. Auth `/healthz` checks liveness only, not Keystone
or database readiness; the gateway does not expose `/healthz`. Verify each
service using its applicable readiness and dependency checks. Investigate a
503 as a dependency or authorization configuration failure without logging
credentials.

Installed release Y does not enable PostgreSQL transport TLS. On `dev`, TLS is
an optional chart setting, `postgres.tls.enabled`, defaulting to `false` (merged
in [#222](https://github.com/nine11-tech/CIRRUS/pull/222)). Encryption at rest
on the designated host has not been verified. Both remain explicit acceptance
items in [#59](https://github.com/nine11-tech/CIRRUS/issues/59). See the
[encryption-at-rest runbook](encryption-at-rest.md); do not infer these
protections from Kafka TLS or gateway HTTPS.

For a stale version, refresh the official roster or session and reconcile the
current selected result. For 401/403 check identity, project, permission,
module and teacher ownership; do not widen grants to make a test pass. For a
409 examine state and idempotency key before any replay. For Swift errors check
private ACL, scope, expiry and TLS; follow the
[Swift procedure](swift-security-verification.md). For undelivered outbox or
DLQ records inspect service-specific retry state and correlation IDs before a
controlled replay. Preserve audit and receipts.

The [HA preparation](s03-23-ha-preparation.md) describes isolated promotion,
fencing, capacity and the real-host prerequisites; the release chart's x1 data
services and a single physical host do not demonstrate host failure tolerance.
Do not inject faults in a shared environment. For database recovery use an
operator-approved backup, isolated restore target and verification plan. The
synthetic logical restore rehearsal from [PR #220](https://github.com/nine11-tech/CIRRUS/pull/220)
is on `dev`: run `make postgresql-restore-check`. Existing isolated
recovery is `make ha-attendance`; it is not an off-host backup or a real-host
acceptance. Roll back a release only using the applicable reviewed release
procedure and verified prior image digest; database rollback can be refused once
later migrations or audit history exist. Never drop a shared database to recover.
