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
- Kafka **producers** validate against their current exact schema version,
  **1.0.0**, with closed envelopes and payloads. Future producers must commit a
  strict schema for their own version before publishing it.
- Kafka **consumers** accept compatible versions matching `^1\.\d+\.\d+$`
  (ASCII digits), including 1.0.0, 1.0.1 and 1.1.0. They tolerate unknown optional
  top-level payload metadata within the privacy profile below. Envelopes remain
  closed; required fields, types, enums and nested Swift references remain strict.
  Missing fields, invalid types and incompatible majors such as **2.0.0** fail.
- Minor and patch upgrades must remain backward compatible: additive OPTIONAL
  fields only, within the existing privacy profile. No required-field additions,
  removals, type/meaning changes or new enum values under that rule. Ignoring a new
  field must be safe for an older consumer. Breaking changes require a coordinated
  major-version migration; topic names are not silently renamed by version checks.
- `https://cirrus.invalid/contracts/` identifiers are offline schema IDs, not
  deployed endpoints. Validation uses an explicit local registry; it cannot fetch
  missing references from the network.
- `scripts/checks/contracts.py` checks schema syntax and synthetic examples with
  jsonschema; `tests/test_contracts.py` adds negative and consistency checks.
  OpenAPI shape/security checks are project checks, not a full official OpenAPI
  metaschema certification. No HTTP requests are sent to real services.

The entry points are intentionally separate: `validate_producer_event` uses the
unchanged strict event schemas; `validate_consumer_event` derives a reader schema
using [consumer-v1.policy.schema.json](kafka/consumer-v1.policy.schema.json).
`validate_event` remains an alias for strict PRODUCER validation for existing
callers. `make validate` checks both paths, the four key mappings and the synthetic
[consumer compatibility example](../tests/fixtures/contracts/kafka/consumer/compatible.json).
This 1.1.0 example represents an older reader receiving a future compatible event;
it does not publish or certify a new 1.1.0 producer contract.

### Consumer privacy profile

Unknown optional payload fields are ignored operational metadata: lower-case
ASCII snake-case names of at most 64 characters, with values limited to booleans,
null, integers in the interoperable JSON range ±9,007,199,254,740,991, or short
metadata labels. Labels are 1–64 lower-case ASCII characters, start with a letter
and use only letters, digits, underscores or hyphens. Examples:
`processing_mode: "batch"`, `processing_ms: 12`, `dry_run: true`,
`optional_counter: null`. Their names must
also pass the policy's explicit sensitive-name exclusion. Names mentioning photos,
images, faces, embeddings, vectors, credentials, secrets, tokens, authorization,
signed URLs, student identities/rosters, inference details or raw failure bodies
are rejected even when their value is a boolean. Camel-case, Unicode and other
nonconforming names cannot bypass the name restriction.

Label values pass the same sensitive-word exclusion as field names; recognized
credential prefixes and long hexadecimal opaque values are also rejected.
Thus a compatible v1.1.0 `processing_mode: "batch"` is accepted and ignored by an
older reader, while the current strict v1.0.0 producer still rejects that extra
field. Rejecting every unknown string solely because it is a string was too strict
for this tolerant-reader requirement.

Free text, URLs, overlong/nonconforming strings, objects, arrays and binary values
are rejected even under an innocuous name: extensions cannot become unrestricted
text containers, encoded images, embedding vectors or nested sensitive payloads.
Known structured fields,
including `object_ref`, keep their existing closed schema. This deliberately
conservative profile defines which additions are compatible in v1; arbitrary
optional JSON is not a compatible extension. A future proposal outside this profile
must be redesigned as safe metadata or coordinated through a major migration.
No new confidence thresholds or attendance decisions are introduced here.

The future consumer must use known fields and ignore valid extensions, never copy
the entire input into logs, DLQs, derived events or domain writes. Validation does
not strip fields or implement that consumer. Schemas cannot authenticate the
origin of an ID or label, or detect every secret/covert encoding in permitted
identifiers, labels or numbers. Syntax and denylist checks are not general DLP;
authorized publishers, minimization and R4 review remain necessary. No real photos,
embeddings or secrets are used by these checks.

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
python3 -B -m unittest discover -s tests -p test_contracts.py -v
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
unexpected properties for HTTP and current Kafka producers; only the Kafka
consumer payload extensions described above are tolerated. IDs are opaque,
nonempty, 1–64 ASCII letters/digits,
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
The producer schema annotation `x-kafka-key` names the required payload field for
the record key. The offline `partition_key(topic, event)` helper validates a
producer event and returns that value; it does not implement a Kafka producer.
Ordering is partition-scoped, not global. DLQ records preserve the source
topic/partition/offset. Correlation follows the
original upload through derived events. A malformed event without valid
correlation gets a new generated safe correlation ID in its DLQ metadata.

| Topic / schema | Producer | Consumer group | Allowed payload | Consumer DLQ |
| --- | --- | --- | --- | --- |
| [photo.stored](kafka/v1/photo.stored.schema.json) | attendance, after confirmed private Swift storage | recognition | Session/module/snapshot/photo IDs and private container/object/etag reference | `photo.stored.recognition.dlq` |
| [recognition.completed](kafka/v1/recognition.completed.schema.json) | recognition | attendance | Job/result/session/snapshot IDs and completed/incomplete/failed outcome; retrieve protected proposals by REST | `recognition.completed.attendance.dlq` |
| [attendance.generated](kafka/v1/attendance.generated.schema.json) | attendance, after human finalization | notifications-dispatch | Finalization/session/module/snapshot/review IDs, finalizer, time, finalized state and export version 1 | `attendance.generated.notifications-dispatch.dlq` |
| [notification.requested](kafka/v1/notification.requested.schema.json) | notifications dispatch | notifications-delivery | Request/session/module/finalization/recipient IDs and proposed in_app channel | `notification.requested.notifications-delivery.dlq` |

| Business topic | Kafka record key | Reason |
| --- | --- | --- |
| `photo.stored` | `payload.photo_id` | Different photos in one session can reach different partitions and recognition workers. `payload.session_id` remains required for correlation and later reconciliation. |
| `recognition.completed` | `payload.session_id` | Keep completion handling ordered within the session's partition. |
| `attendance.generated` | `payload.session_id` | Preserve session ordering for finalized attendance. |
| `notification.requested` | `payload.session_id` | Preserve session ordering for notification requests. |

**Configuration proposal, not a deployed setting:** start `photo.stored` with
**6 partitions**, subject to R5 sizing/CPU/load confirmation. Consumers in one
consumer group can run in parallel only up to the number of assigned partitions:
six partitions allow at most six active partition-owning consumers for this topic;
additional consumers in that group are idle. Different keys can still hash to the
same partition. No throughput, uniform distribution or measured scaling is claimed.
Photo-keyed processing removes session-wide photo ordering; reconciliation must
use explicit photo/result/session/snapshot references, not photo completion order.
The S01-02 rules for complete results, current review and human finalization remain
unchanged; multi-photo reconciliation policy still needs R1/R4 agreement.

Both notification consumer groups belong to the **same notifications service**;
they are separate responsibilities, not extra microservices. No raw names,
addresses, attendance roster, photos, crops, embeddings, model weights, signed
URLs, tokens or secrets in Kafka. Object references grant no access themselves;
Swift scope must be verified with worker Keystone credentials. Never put
biometrics in free-text identifiers or other fields. Producers reject all unknown
properties; consumers admit only the privacy-limited metadata described above.
Neither policy establishes the real-world origin of a string.

Each consumer publishes minimized failures using the shared
[delivery.failed schema](kafka/v1/delivery.failed.schema.json) to its own DLQ above.
`delivery.failed` is the DLQ envelope event type, **not an additional business
topic**. Payload: source topic, consumer, nullable original event ID,
partition/offset, attempt count and enumerated failure code. It never copies the
rejected body, arbitrary exception strings or stack traces. Original invalid
biometric payloads must not be retained in DLQ or logs. If investigation needs
source context, use access-controlled broker coordinates under an approved
retention policy. A malformed original ID is represented as null.

Treat delivery as at least once. The future producer's durable outbox must reuse
the original event_id, schema_version, payload and record key on every retry.
Derive the key from the original immutable `photo_id` or `session_id`; never use
attempt number, clock, correlation ID or a newly generated ID as the key. A retry
does not upgrade the event schema version. Stable keys assume the same topic,
partition count and partitioning strategy; changing topology requires a coordinated
plan. These are contract obligations, not implemented outbox/retry guarantees.
Consumers deduplicate atomically by (consumer, event_id),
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
R5 confirmation and S03-05/S04-03 implementation; the concrete proposals below are
not active runtime settings.

### R5 proposals awaiting team confirmation

The key-map and producer/consumer compatibility corrections above are adopted in
this review revision at R3's request. They do not imply team ratification of the
whole draft or deployed Kafka configuration. The following remain proposals:

| Proposal | Status / confirmation |
| --- | --- |
| DLQ naming `<topic>.<consumer>.dlq` | Matches the concrete draft names in the table; R5/R4 must confirm naming, ACLs and replay operations. `delivery.failed` remains the shared envelope type, not a fifth business topic. |
| Up to 3 attempts, with backoff steps 1s, 5s and 25s | R5 proposal only. Clarify whether the initial delivery counts toward three and when each delay applies before implementation. No retry worker or timer is added. |
| Idempotency receipt retention at least source-topic retention; 7 days proposed | R5/R3/R4 confirmation. Seven days is insufficient if the source topic retains longer; replay windows and privacy/deletion obligations must also be agreed. |
| Canonical JSON hashing: SHA-256 over RFC 8785 JSON Canonicalization Scheme (JCS) | R5/R3 proposal. No hashing implementation or dependency is added; ordinary sorted-key JSON serialization must not be represented as an implemented JCS algorithm. |
| Optional Kafka headers `correlation_id`, `event_type`, `schema_version` | R5 proposal. Required envelope fields remain authoritative; proposed duplicate headers must match them and must not select the validation schema. No header serializer is implemented. |
| Notification channel `in_app` for v1 | Already the draft schema's only value and preserved in fixtures; R1/R5 confirmation and actual delivery remain pending. |
| `photo.stored` with 6 partitions | R5 configuration proposal and capacity measurement pending; no broker, Compose, Helm or deployment configuration is added. |

## Team decisions and future work

| Decision | Confirmation required |
| --- | --- |
| S01-02 V1 approval, review UX, snapshot freeze time and CSV agreement | R1/R4 with R3; not approved by this document |
| Role/action mapping, administrative and notification recipient scopes | R1/R4/R5 with R3 |
| Photo upload ownership/routing, media limits and retention | R1/R4/R5 with R3; attendance proposal retains five-service boundary |
| Detection categories, threshold calibration and protected result access | R4 with R3; no confidence threshold invented |
| Notification channel and dispatch/delivery split within notifications | R1/R5; in_app is an initial contract proposal, not implemented transport |
| DLQ names/ACLs, retry policy, outbox and idempotency retention/hashing | R5 with R3/R4; safety constraints above already required |
| Privacy profile and future schema evolution / corrected finalization migration | R1/R4/R5 with R3; ordinary export_version remains 1, consumer envelope schema_version accepts compatible 1.x |
| S01-02 merge/approval and S01-08 contract acceptance | R1/R4/R5; prerequisite to treating these drafts as frozen integration contracts |

S01-09 owns the ERD/migrations, not these schemas. Later service, integration,
reliability and E2E issues must prove authorization, roster comparison, reviewed
export, outbox/idempotency, storage access and delivery on real components. No
approval, deployment, CPU compatibility or production guarantee is claimed here.

References for tooling: [OpenAPI 3.1.0 specification](https://spec.openapis.org/oas/v3.1.0.html),
[jsonschema validation documentation](https://python-jsonschema.readthedocs.io/en/stable/validate/).
