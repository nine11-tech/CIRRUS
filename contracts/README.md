# S01-08 — Service boundaries and versioned contracts

Status: **R3 proposal; R1, R4 and R5 confirmation pending**. Contract examples and
offline checks only: no production microservices, IAM, database migrations,
Kafka/Swift deployment or delivery guarantees are implemented.

Authority: [official brief](../docs/source/requirements.txt),
[canonical roadmap](../roadmap.html), [architecture](../docs/architecture/overview.md),
[privacy requirements](../docs/security/privacy.md). S01-08 depends on S01-02.
The S01-02 specification was read from local branch `docs/S01-02-attendance-spec`
at commit `ba45355`; it is not yet present in this branch's `dev` base. Its R1/R4
approval is still pending. No merge, cherry-pick or duplicate implementation of
S01-02 is included here. Test transport fields `roster_version` / `result_id`
map to S01-02's `version` / recorded recognition result; fixture files in S01-02
are not pre-existing wire contracts. Their six synthetic roster rows and final
P/A decisions are preserved in the HTTP example bundle.

## Versions and validation

- API base paths: `/api/v1/{service}`. OpenAPI **3.1.0**, contract **1.0.0**.
- JSON Schema dialect: **2020-12**. Common definitions: [v1.json](common/v1.json).
- Kafka `schema_version` is the exact string **1.0.0**. Consumers reject any other
  value until an explicitly reviewed schema release is supported. Topic names do
  not change with this version. Breaking changes require a new major contract and
  a coordinated migration; additive fields are rejected by the current strict
  schemas and therefore also require a coordinated consumer update.
- `https://cirrus.invalid/contracts/` identifiers are offline schema IDs, not
  deployed endpoints. Validation uses an explicit local registry; it cannot fetch
  missing references from the network.
- `scripts/checks/contracts.py` checks schema syntax and synthetic examples with
  jsonschema; `tests/test_contracts.py` adds negative and consistency checks.
  OpenAPI shape/security checks are project checks, not a full official OpenAPI
  metaschema certification. No HTTP requests are sent to real services.

Tools use exact transitive versions and PyPI SHA-256 hashes in
[requirements.lock](../tests/contracts/requirements.lock). The lock includes the
typing-extensions dependency needed by referencing on Python 3.12. Published
wheel hashes do not establish target CPU compatibility; actual runs are separate
evidence. No optional format extras: the checker validates date-time values with
Python's parser plus the schema's restricted UTC-Z pattern.

From a Linux/WSL repository root, before `make validate` / `make test`:

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install --require-hashes -r tests/contracts/requirements.lock
make validate
make test
git diff --check
```

Tests run offline after installation. The JSON bundles under
[HTTP examples](../tests/fixtures/contracts/http/valid.json) and
[invalid HTTP examples](../tests/fixtures/contracts/http/invalid.json) describe
independent exchanges sharing the same synthetic IDs, not a running service.
The multipart body contains an explicit text placeholder, not a real JPEG or
an image-decoding test. The OpenAPI CSV schema checks the header; a separate
fixture consistency check checks roster order, names and reviewed P/A values.

## Service ownership and API inventory

All paths below are relative to the corresponding service base path. Every
operation requires a scoped Keystone bearer token and `X-Correlation-ID`.
Every mutation requires `Idempotency-Key`. Schemas are deliberately closed to
unexpected properties. IDs are opaque, nonempty, 1–64 ASCII letters/digits,
underscores or hyphens. Timestamps are UTC RFC3339 strings ending in Z.

| Service / contract | Responsibility | Operations |
| --- | --- | --- |
| [auth](http/v1/auth.openapi.json) | Keystone adapter; current subject and caller access checks. No passwords, signup, local identities, token minting or JWT assumption. | GET `/me`; POST `/access-checks` |
| [students](http/v1/students.openapi.json) | Student business records, academic modules, enrollments and ordered immutable official roster snapshots with provenance. | POST `/students`; GET `/students/{student_id}`; GET/POST `/modules`; GET `/modules/{module_id}`; PUT `/modules/{module_id}/enrollments/{student_id}`; POST `/modules/{module_id}/rosters`; GET `/rosters/{snapshot_id}` |
| [recognition](http/v1/recognition.openapi.json) | Jobs, protected identity proposals and completion outcomes. No final P/A decision. | POST `/jobs`; GET `/jobs/{job_id}`; GET `/results/{result_id}` |
| [attendance](http/v1/attendance.openapi.json) | Session snapshot binding, authorized photo storage coordination, reconciliation, human decisions, audit, finalization and export. | POST `/sessions`; GET `/sessions/{session_id}`; POST `/sessions/{session_id}/photos`; POST `/sessions/{session_id}/reconciliations`; GET `/sessions/{session_id}/reconciliation`; POST `/sessions/{session_id}/reviews`; POST `/sessions/{session_id}/finalizations`; GET `/sessions/{session_id}/finalization`; GET `/sessions/{session_id}/export` |
| [notifications](http/v1/notifications.openapi.json) | Dispatch only for approved attendance, delivery requests and status. | POST `/requests`; GET `/requests/{notification_id}` |

Students are academic records, not identity accounts. `student_id` and Keystone
`subject_id` are different identifiers; this contract creates no login mapping.
Teachers access only assigned modules; admins use scoped administrative rights;
workers use action-specific service credentials. `x-authorization` documents
proposed roles, never implements permission enforcement. The service must derive
module ownership from the resource, not trust a supplied module ID. Students are
visible only through authorized enrollment. For notification status, teachers
must also be the recipient or have explicitly delegated scope. Worker access
must be restricted to the requested action, not granted by the role name alone.

Each service owns its records and PostgreSQL schema/role. Cross-service access
uses authenticated REST and events, never cross-service database writes. Photos
are private Swift objects; PostgreSQL retains only structured metadata and
references. Upload is coordinated by attendance for the session, without adding
a sixth storage service. The HTTP recognition job and notification request
operations are internal adapters to the same logical work as their Kafka inputs;
they must not create a second job or delivery if both transports are used.

## HTTP errors, concurrency and human review

All responses echo `X-Correlation-ID`; invalid/missing correlation headers produce
400 and a new safe correlation ID. Error bodies contain only a bounded enumerated
`code` and the correlation ID, never exception text, secrets or biometric input.
400: malformed request; 401: invalid identity; 403: denied scope; 404: absent/not
visible resource; 409: business-state or idempotency conflict; 412: stale expected
revision; 422: schema/business validation; 429: throttling; 503: unavailable
dependency. Detailed causes belong in sanitized protected observability, not
responses. Documented statuses are possibilities, not required behavior for every
failure. Never use an error to infer absence.

For a mutation, scope the idempotency key by authenticated subject/service,
operation and resource. Same key and canonical request return the original
response; different content returns 409. Check idempotency replay before revision
checks. Persist effect and idempotency receipt atomically. Retention and canonical
request hashing need R5/R3 agreement; no duration or algorithm is silently chosen.

`expected_revision` binds reconciliation/review/finalization to current session
state (412 when stale). Review binds the exact snapshot/version and recognition
result; a newer result invalidates review. Snapshot mismatches and attempts to
alter finalized sessions return 409. Roster imports assign versions in students
and compare `expected_roster_version` (0 means no previous version). Enrollment
updates never mutate an existing snapshot.

Runtime obligations inherited from S01-02, beyond what JSON Schema alone proves:

- Every student must occur exactly once in the review, against the bound roster;
  every A requires its own explicit reasoned human confirmation.
- Known faces may propose P. Unknown, duplicate, low-confidence and ambiguous
  detections require reasoned identity resolution or explicit exclusion. Multiple
  detections of one identity never create multiple attendance rows.
- Failed/incomplete recognition cannot finalize in this initial V1. A no-face
  result requires a manual session verification reason and individual decisions.
- Reviewer identity and time are server-generated from Keystone and the clock;
  requests cannot supply `reviewer_id` or `reviewed_at`. Audit every correction
  and finalization with who/when/what/before/after/why.
- Finalize only after the current complete authorized review. Only finalized
  sessions export CSV: `student_id,student_name,status`, UTF-8, comma, LF, final
  newline, standard escaping, original roster order, P or A only.
- Finalized data is immutable through ordinary endpoints. Post-finalization
  corrections require a separately approved authorized/audited workflow, not
  invented endpoints in this task.

The schema validates shapes, enums and identifiers; it cannot authenticate a
person, prove the review was performed, check live roster membership, enforce
transactionality or perform inference. Those require future service tests.

## Kafka producers, consumers and DLQ

Every event requires `event_id`, `event_type`, `schema_version`, `correlation_id`,
`occurred_at` and `payload`, with no extra envelope properties. Validate against
the subscribed topic's schema, not a schema chosen from untrusted event content.
Publish with session ID as key, preserving partition order only within that key;
DLQ records preserve the source topic/partition/offset. Correlation follows the
original upload through derived events. A malformed event without valid
correlation gets a new generated safe correlation ID in its DLQ metadata.

| Topic / schema | Producer | Consumer group | Allowed payload | Consumer DLQ |
| --- | --- | --- | --- | --- |
| [photo.stored](kafka/v1/photo.stored.schema.json) | attendance, after confirmed private Swift storage | recognition | Session/module/snapshot/photo IDs and private container/object/etag reference | `photo.stored.recognition.dlq` |
| [recognition.completed](kafka/v1/recognition.completed.schema.json) | recognition | attendance | Job/result/session/snapshot IDs and completed/incomplete/failed outcome; retrieve protected proposals by REST | `recognition.completed.attendance.dlq` |
| [attendance.generated](kafka/v1/attendance.generated.schema.json) | attendance, after human finalization | notifications-dispatch | Finalization/session/module/snapshot/review IDs, finalizer, time, finalized state and export version 1 | `attendance.generated.notifications-dispatch.dlq` |
| [notification.requested](kafka/v1/notification.requested.schema.json) | notifications dispatch | notifications-delivery | Request/session/module/finalization/recipient IDs and proposed in_app channel | `notification.requested.notifications-delivery.dlq` |

Both notification consumer groups belong to the **same notifications service**;
they are separate responsibilities, not extra microservices. No raw names,
addresses, attendance roster, photos, crops, embeddings, model weights, signed
URLs, tokens or secrets in Kafka. Object references grant no access themselves;
Swift scope must be verified with worker Keystone credentials. Never put
biometrics in free-text identifiers or other fields. Strict schemas reject
unexpected properties; they cannot establish the real-world origin of a string.

Each consumer publishes minimized failures using the shared
[delivery.failed schema](kafka/v1/delivery.failed.schema.json) to its own DLQ above.
`delivery.failed` is the DLQ envelope event type, **not an additional business
topic**. Payload: source topic, consumer, nullable original event ID,
partition/offset, attempt count and enumerated failure code. It never copies the
rejected body, arbitrary exception strings or stack traces. Original invalid
biometric payloads must not be retained in DLQ or logs. If investigation needs
source context, use access-controlled broker coordinates under an approved
retention policy. A malformed original ID is represented as null.

Treat delivery as at least once. The producer's durable outbox reuses event_id
and payload on retry. Consumers deduplicate atomically by (consumer, event_id),
persist effect plus receipt before offset acknowledgement, and reject/quarantine
the same ID with different canonical content. Replaying must not duplicate
sessions, attendance, audit or notifications. Stable business keys also dedupe
photo_id jobs, session/finalization creation and
(finalization_id, recipient_id, channel) delivery requests. Multiple deliveries
of `attendance.generated` are possible; there is only one logical original event
per finalized V1 session. This is not an exactly-once broker claim.

Schema-invalid, unsupported-version or malformed input goes to the relevant DLQ
without business effects. Temporary dependency failures use bounded retry with
backoff; exhaustion goes to DLQ. Do not acknowledge until either the business
effect/receipt or safe DLQ handoff is durable. If DLQ is unavailable, pause/retry
and alert instead of dropping/acknowledging. Replay requires operator
authorization, correction of the cause and retention of original logical event
ID/correlation where valid; it still passes schema and idempotency checks. Retry
limits, delays, TTLs, ACLs, transaction strategy and recovery proof are deferred to
R5 confirmation and S03-05/S04-03 implementation.

## Team decisions and future work

| Decision | Confirmation required |
| --- | --- |
| S01-02 V1 approval, review UX, snapshot freeze time and CSV agreement | R1/R4 with R3; not approved by this document |
| Role/action mapping, administrative and notification recipient scopes | R1/R4/R5 with R3 |
| Photo upload ownership/routing, media limits and retention | R1/R4/R5 with R3; attendance proposal retains five-service boundary |
| Detection categories, threshold calibration and protected result access | R4 with R3; no confidence threshold invented |
| Notification channel and dispatch/delivery split within notifications | R1/R5; in_app is an initial contract proposal, not implemented transport |
| DLQ names/ACLs, retry policy, outbox and idempotency retention/hashing | R5 with R3/R4; safety constraints above already required |
| Schema evolution and corrected finalization/event migration | R1/R4/R5 with R3; ordinary finalization version fixed to 1 for now |
| S01-02 merge/approval and S01-08 contract acceptance | R1/R4/R5; prerequisite to treating these drafts as frozen integration contracts |

S01-09 owns the ERD/migrations, not these schemas. Later service, integration,
reliability and E2E issues must prove authorization, roster comparison, reviewed
export, outbox/idempotency, storage access and delivery on real components. No
approval, deployment, CPU compatibility or production guarantee is claimed here.

References for tooling: [OpenAPI 3.1.0 specification](https://spec.openapis.org/oas/v3.1.0.html),
[jsonschema validation documentation](https://python-jsonschema.readthedocs.io/en/stable/validate/).
