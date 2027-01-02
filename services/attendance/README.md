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
installing the complete runtime lock with
`python -m pip install --require-hashes -r services/attendance/requirements.lock`.
Required settings are `CIRRUS_DATABASE_DSN_FILE`, `CIRRUS_ATTENDANCE_PROJECT_ID`,
`CIRRUS_SWIFT_CONTAINER`, `CIRRUS_SWIFT_PROJECT_ID`,
`CIRRUS_SWIFT_CREDENTIAL_FILE`, `CIRRUS_SWIFT_STORAGE_URL`,
`CIRRUS_SWIFT_CA_FILE`, `CIRRUS_SWIFT_RETENTION_SECONDS`,
`CIRRUS_UPLOAD_CONCURRENCY` (1–4), `CIRRUS_ATTENDANCE_AUTH_FACTORY`,
`CIRRUS_ATTENDANCE_BIND_HOST`, `CIRRUS_ATTENDANCE_PORT`, and
`KAFKA_BOOTSTRAP_SERVERS`. `CIRRUS_MAX_PHOTO_BYTES` must be exactly
`10485760`. The factory must return the trusted Keystone `TokenValidator`; the
service has no local-user fallback. `/healthz` checks database connectivity.

### Keystone validation and the unresolved grant boundary

This section describes the baseline factory, which grants nothing. For real teachers and
services use `services.auth.keystone:live_attendance_validator`; its rights and settings
are in the [Auth README](../auth/README.md#keystone-integration).

Set `CIRRUS_ATTENDANCE_AUTH_FACTORY=services.auth.keystone:attendance_validator`,
`CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE` to a separate owner-only file,
`CIRRUS_KEYSTONE_CA_FILE` to the trusted CA bundle, and
`CIRRUS_KEYSTONE_SERVICE_PROJECT_ID` to the validation service's scoped project.
Optionally, set `CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE` to the absolute path of
the Phase C JSON mapping, for example:

```json
{"synthetic-module":{"project_id":"PROJECT_ID","required_role":"teacher"}}
```

The mapping accepts exactly `project_id` and `required_role` for each valid
module ID; the old `role` field, duplicate keys and unknown fields are rejected.
The file must be regular, owned by the effective uploader UID, mode 0400 or 0600,
with one link and at most 16384 bytes. No path component may be a symlink.
The factory rejects an invalid supplied file and passes a read-only snapshot to
the validator. If the setting is absent, the map is empty and uploads remain denied.
The JSON credential file has exactly these fields:

```json
{"auth_type":"v3applicationcredential","auth_url":"https://identity.example/v3",
 "application_credential_id":"<id>","application_credential_secret":"<secret>"}
```

Use a regular file owned by the uploader UID, mode 0400 or 0600, with one link;
never put this credential in the runner's exact six-file intake folder. Deliver it
separately through the approved protected channel and revoke it after the run.
The endpoint must be HTTPS with a trusted CA and matching hostname; redirects
are refused. The client authenticates with the application credential, checks
the service token's project, expiry, application-credential method and single
`service` role, then uses GET `/v3/auth/tokens` with `X-Auth-Token` and
`X-Subject-Token`. It never uses HEAD to validate a token. Khalid must verify
that the deployed policy actually permits GET for this identity and, where
Keystone enforces application-credential access rules on Identity, restrict it
to GET on `/v3/auth/tokens`; verify user listing and Swift access are denied.
No admin or Swift access is required. The validation service reuses its own token
until shortly before expiry; every caller is checked again on each request. No
secret or token is logged. Invalid/revoked tokens are denied;
Keystone/TLS errors fail closed as dependency failures.

**This factory deliberately provides no resolver and cannot
authorize a live teacher upload yet.** The checkpoint decision on
[#37](https://github.com/nine11-tech/CIRRUS/issues/37#issuecomment-7872665982)
requires a password-authenticated synthetic teacher and verified Keystone group
membership plus project-scoped role assignments. `TrustedGrants` is evidence
from an independently trusted resolver: subject, project, token methods and
roles, group IDs, group/project/role assignments, observation time, expiration
and revocation status. The resolver receives the validated subject, project,
methods and role names, but no bearer credential. It must query the authoritative source on each
validation, fail closed on incomplete or ambiguous results, and detect revocation.
Any integration supplying a resolver must explicitly pass a positive `timedelta`
as `max_evidence_age`; no production duration is selected here. The validator
rejects future or expired observations, revoked evidence, evidence older than
the maximum, and evidence whose validity window exceeds it. A missing or invalid
bound cannot grant access, including if a resolver is injected later. The explicit live checkpoint factory below selects a 15-second bound and
per-request reads; the host must verify the deployed revocation behavior. The validator checks these bindings;
the data structure itself does not verify Keystone or provide revocation events.
`ModuleMapping` only translates a module to a project and required role. A
matching verified membership and assignment are still required. A password and
the token's literal `teacher` role are required; `member` is never mapped to
`teacher`. The checkpoint design selects the literal project-scoped `teacher` role through
a dedicated synthetic teacher group. Host provisioning must still establish
that assignment and the required API policy before a live integration. R2 must confirm
the deployed group/assignment query policy, role and project scope, revocation
and freshness limits and propose a reviewed implementation/rollback plan. R5
must update the Phase C credential handoff for a password-authenticated teacher
and the reviewed mapping, keeping the HTTPS/CA and access matrix gates.
Attendance obtains the target module from its own stored session and enforces
`attendance.upload` through `allows`.
The runner must not use synthetic grants as a production fallback. Before
Phase C, integrate the approved resolver, test positive and negative real scope,
and verify TLS, policy, isolated credential delivery and cleanup on the host.
Synthetic tests can be run with `python -m unittest discover -s tests -p
'test_keystone_attendance.py'`; they do not constitute a DevStack checkpoint.

The writer uses create-only Swift PUT and reconciles an ambiguous response with
a metadata-only HEAD. A retry with the same key/body keeps its PostgreSQL
reservation and object ID; a different body gets 409. Expired reservations stop
blocking finalization once their configured Swift retention has elapsed.

This does not claim a live
DevStack deployment or a passing #37 real-component checkpoint.
## S03-01

Runnable Python HTTP service and PostgreSQL outbox for issue
[#38](https://github.com/nine11-tech/CIRRUS/issues/38), owned by R3 (`mizolah123`).
Uses the [canonical Attendance OpenAPI](../../contracts/http/v1/attendance.openapi.json),
shared Auth policy and the five-service architecture. No writes to Students,
inference or identity store. Only synthetic development data is approved.

S03-14 observes the preserved acceptance adapter's human review and finalization
in an explicit [synthetic observability rehearsal](../../docs/operations/observability.md).
The rehearsal does not implement or exercise the S03-01 Attendance runtime or its
database write path; the runtime is provided by S03-01 as described below. The
rehearsal is not evidence of a live deployment.

S01-08 [OpenAPI v1](../../contracts/http/v1/attendance.openapi.json) describes session
snapshots, photo coordination, reconciliation, explicit human review, finalization
and P/A export. See [business constraints and pending team decisions](../../contracts/README.md).
Unreviewed recognition never finalizes an absence.

S01-02 V1 business rules and local synthetic acceptance examples are documented in
[attendance rules](../../docs/domain/attendance-rules.md). The original test-only
adapter remains a stand-in and is not the REST/Kafka contract or PostgreSQL schema.
## Run and configure

From the repository root on Linux/WSL, Python 3.12+, with system libpq:

S01-09 adds [attendance-owned SQL migrations](../../database/migrations/attendance/001_initial.sql)
and documents the [ERD and review design](../../docs/architecture/postgresql-schema.md).
The schema ties the session to a local copy of the official roster snapshot.
Finalization requires a complete review of the current recognition evidence,
including resolution of its review flags.

### Runnable checkpoint grant resolver

For the S02-19 checkpoint, explicitly select
`services.auth.keystone:live_attendance_validator` as the auth factory. It loads
the same private credential, CA and module map as `attendance_validator`, and optionally
the service map in `CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE`. A verified teacher receives
every `attendance.*` permission on the assigned modules, no longer only the upload.

A teacher acts only on sessions they created. Another teacher of the same module gets 403 on
every operation on that session, also when it is finalized. The checkpoint runner therefore
seeds its session with the uploading teacher as creator. See
[ADR 0008](../../docs/decisions/0008-access-rights.md).

The original factory remains available for deployments that have not enabled live
lookups. The Phase C example now selects the live factory and the literal
`teacher` role. The synthetic teacher group is assigned that role on the CIRRUS
project; there is no domain/system/admin grant or local identity store.

The live resolver authenticates the validation service, reads
`GET /v3/users/{subject}/groups`, reads
`GET /v3/projects/{project}/groups/{group}/roles` for each group, then rechecks
membership. These are read-only Keystone APIs. The service credential therefore
needs reviewed permission for these two grant reads in addition to token
validation. Its existing token-validation-only access policy is insufficient.
No broad admin credential or policy bypass is substituted when a read is denied.
The host operator must configure the
[policy override](../auth/README.md#keystone-policy-for-the-two-group-lookups) and verify those reads
against the deployed release. User listing and Swift access must remain denied.

The checkpoint evidence limit is 15 seconds, with no grant cache. Every upload
rechecks membership and direct project role assignments; removal is detected on
the next request. Pagination, duplicate IDs/names, more than 64 groups/roles,
malformed responses, TLS errors or denied queries fail closed. Large deployments
need a separately reviewed pagination design. Keystone does not provide an
atomic snapshot of these calls: a change after the final observation remains a
race, bounded by request execution and token validation. No instantaneous
revocation guarantee is claimed. The module map grants nothing by itself.

Local validation uses synthetic responses and the actual Attendance HTTP route:
`python -m unittest discover -s tests -p 'test_keystone*.py'`.
Only the live #37 run can establish host policy, certificate and credential
compatibility; this code does not provision them or close that checkpoint.
```sh
.venv/bin/python -m pip install --require-hashes \
  -r tests/contracts/requirements.lock -r services/attendance/requirements.lock \
  -r tests/kafka/requirements.lock
python3 -B database/migrate.py apply --database YOUR_EXPLICIT_ATTENDANCE_DATABASE
python3 -m services.attendance --factory your_integrations:attendance_config --port 8080
python3 -m services.attendance --factory your_integrations:attendance_config --mode outbox
```

The operator supplies a trusted local Python factory, never a request field. It
returns `connect` (new connection per call), `validator` (shared Auth
`TokenValidator`), `project_id`, `dependencies` and, for outbox mode, `publisher`.
For combined HTTP operation, the factory supplies the configured S02-19
`upload_service` and a dedicated Kafka `photo_producer` with `produce` and `flush`.
Factory HTTP startup refuses uploads without that producer. It starts the photo
dispatcher automatically, stops it and flushes the producer on shutdown. Without
an upload service, authorized photo uploads return 503. The existing
environment-configured uploader and photo outbox remain available without CLI
arguments. `--mode outbox` runs the independent finalization dispatcher.
Photo selection changes only after a successful Swift write and committed upload;
reconciliation checks the trusted Recognition result's photo against that selection.
Pre-upgrade sessions have no selected photo until a new upload completes.
`runtime_store.postgres_connector(dsn)` uses psycopg dict rows, READ COMMITTED, connection,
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

`finalization_outbox.KafkaPublisher(config)` uses the pinned Kafka client and secret-backed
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
| GET `/sessions/{session_id}/finalization` | Finalization metadata after finalization; `attendance.read` |
| GET `/sessions/{session_id}/export` | Authorized and audited CSV; `attendance.export` |
| GET `/sessions/{session_id}/photos` | Stored photo metadata, original upload correlation; `attendance.read` |
| POST `/sessions/{session_id}/photos` | Authorized Swift upload when an uploader is configured; `attendance.upload` |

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

The finalization dispatcher exits on database errors and must run under a
restarting supervisor. The photo dispatcher retries database failures in its
loop, and its process also requires restart after an exit. A broker flush
timeout has an ambiguous outcome and may result in redelivery; consumers must
deduplicate by event ID.

Sprint 2 PR #160 owns attendance migration 002. S03-01 adds migration 003;
004 is reserved for PR #149. Preserve the published migration checksums and
verify the combined migration history and upload/outbox behavior before merging.

Published `attendance/001_initial.sql` is unchanged. Additive
`attendance/003_service_runtime.sql` adds mutation/result receipts, append-only
draft revisions with typed decisions/resolutions, audit and outbox after the six existing migrations in the
runner. Reapplying is a no-op; original migration hashes and existing evidence
are preserved. No Students schema changes are introduced.
No generic JSON/binary storage is added. Receipts keep typed response references;
draft children preserve input ordering and are sealed with their creating
transaction. Audit before/after references resolve to immutable review rows.

Each request owns a fresh connection/transaction. Reads avoid mutation row locks.
Reconciliation fetches Recognition evidence before taking the session lock, then
rechecks scope, receipt and revision under the lock. Advisory locks serialize
first-copy/idempotency races. Receipts are scoped by verified
subject, operation, resource and key; authorization is rechecked before replay.
Identical retries return the original response; different content returns 409.
New keys must satisfy current revision/state requirements.

Finalization rechecks PostgreSQL `assert_review`, then atomically writes the
unique finalization, separate finalizer/reason, audit, outbox and receipt. Nothing
is sent before commit/deferred constraints succeed. Errors roll back all changes
and close the connection. Finalized sessions reject ordinary edits/late results.
The immutable selected review supplies final P/A; CSV follows roster_position,
exact golden header, LF/final newline, standard quoting and UTF-8 without BOM.
Formula-like cells receive a leading apostrophe, and downloads carry
`Content-Disposition: attachment; filename="attendance.csv"`.

Audit includes verified actor, server time, correlation, action, before/after and
reason for drafts, resolutions, decisions and finalization, plus authorized CSV
access. Protected human reasons must not contain biometrics/secrets. Triggers
reject protected runtime evidence changes/deletion and TRUNCATE, including CASCADE;
the S02-19 photo tables retain their existing controls. DB owners can
alter triggers: separate migrator and runtime roles in deployment. Grant the
HTTP role SELECT/INSERT on required Attendance tables and UPDATE on sessions and
`attendance.selected_photos` for photo replacement. The selection references a
photo in the same session and cascades away if that photo is deleted; existing
photo evidence protections and retention policy remain in force.
The published roster-position trigger also needs UPDATE(row_count) on
roster_snapshots for its SELECT FOR UPDATE; immutable triggers still reject any
actual header change. Grant sequence usage for audit; the finalization publisher
needs SELECT and delivery-column UPDATE on `attendance.finalization_outbox`.
The photo publisher retains its separately provisioned `attendance.outbox` access.
Neither needs Students SQL privileges. Retention and correction
workflow require separate approval; no automatic purge is provided.

## Kafka outbox and recovery

The photo dispatcher uses `attendance.outbox` for `photo.stored`. The independent
finalization dispatcher uses `attendance.finalization_outbox` for `attendance.generated`.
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
The finalization publisher role needs SELECT on finalizations, sessions,
roster_snapshots and finalization_outbox. Event ID/schema version are frozen there; correlation,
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

S03-07 adds synthetic photo retention maintenance; see the [runbook](../../docs/operations/privacy-retention.md).


### S03-24 release factory (R3/R5 handoff)

The release HTTP process must use the combined factory, not the legacy
argument-free photo-only mode. The finalization dispatcher is a distinct process:

```sh
python3 -B -m services.attendance --factory services.attendance.runtime_factory:attendance_config --mode http --bind 0.0.0.0 --port 8080
python3 -B -m services.attendance --factory services.attendance.runtime_factory:finalizer_config --mode outbox
```

Use the HTTP workload's existing Attendance settings (project ID, photo bounds,
Swift container/project/storage URL/CA/credential, retention, concurrency,
`CIRRUS_DATABASE_DSN_FILE`) plus:

| HTTP factory setting | Requirement |
| --- | --- |
| `CIRRUS_STUDENTS_BASE_URL` | HTTPS gateway origin ending in `/api/v1/students` |
| `CIRRUS_RECOGNITION_BASE_URL` | HTTPS gateway origin ending in `/api/v1/recognition` |
| `CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE` | Absolute path to the private gateway CA bundle, hostname verification enabled |
| `CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE`, `CIRRUS_KEYSTONE_CA_FILE`, `CIRRUS_KEYSTONE_SERVICE_PROJECT_ID`, `CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE`, `CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE` | Live validator configuration as in Auth; service map grants Recognition the scoped Attendance read |
| `CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE` | Dedicated Attendance worker credential for renewable Students roster and Recognition result read tokens |
| `KAFKA_BOOTSTRAP_SERVERS`, `CIRRUS_KAFKA_CA_FILE` | Broker address and mandatory TLS CA |

HTTP mode selects the live validator explicitly; legacy
`CIRRUS_ATTENDANCE_AUTH_FACTORY` and bind/port environment variables do not
select the factory or bind address in the above command. Keep the existing
legacy mode for existing local tests and deployments until the chart handoff
lands. The HTTP command's bind/port arguments are explicit; set the Service and
probe to the same port (GET /healthz). The finalizer takes only
`CIRRUS_ATTENDANCE_FINALIZER_DSN_FILE` and the two Kafka settings. Each DSN
must specify host, dbname, user and password, without libpq environment,
service or passfile fallback; the HTTP login is exactly `attendance_api`,
the finalizer exactly `attendance_finalizer`. Use Secrets
`cirrus-attendance-db` and `cirrus-attendance-finalizer-db` respectively
(check the chart's key names), copied into protected regular owner-only files.
Never mount a finalizer DB credential into the HTTP workload. Mount the CA
bundles as ConfigMaps, not private signing keys. No synthetic HTTP, fixed
bearer, plaintext Kafka or Swift TempAuth fallback is enabled by these factories.
The chart workload wiring and live-start/role/TLS checks remain follow-up
acceptance work with R5; this is not evidence of a deployed cluster.
Option A uses the gateway floating IP over HTTPS with CA and IP certificate
verification; pod-to-floating-IP reachability remains unverified.

Follow-up: compare Notifications' connect-time session and role-privilege checks
with Attendance's DSN role check before adding equivalent checks to both
Attendance database connections. The current check validates the DSN login, not
the live session's privileges.

### Frozen synthetic roster (#61)

From repository root, verify the exact current roster with an authorized
teacher or scoped service read token stored in a mode-0400 or mode-0600
owner-only file, not on the command line:

```sh
CIRRUS_DATA_MODE=synthetic python3 -B -m scripts.kubernetes.import_demo_roster \
  --base-url "$STUDENTS_HTTPS_BASE_URL" --ca-file "$GATEWAY_CA_FILE" \
  --read-token-file "$ROSTER_READ_TOKEN_FILE"
```

For a clean synthetic deployment, add
`--apply --admin-token-file "$ROSTER_ADMIN_TOKEN_FILE"` to the same command
**only after** the Students owner has approved a real Keystone administrator
grant path. The restricted `cirrus-admin` authorization proposed in
[PR #204](https://github.com/nine11-tech/CIRRUS/pull/204) requires approval and
deployment. The current Students validator on dev does not grant
project/module `students.manage` rights to an admin: the exact
required permissions are in the Students OpenAPI contract. The import therefore
must not be claimed operational until that policy is resolved and tested.
The command first checks the current roster; if it already matches, it writes
nothing. Otherwise only a 404 plus an explicit apply allows a fresh
module/student/enrollment/roster sequence, using stable idempotency keys,
expected version 0 and the frozen ordered rows. A denial or unexpected
conflict stops; no replacement roster, direct database write or fake auth.
Read back the current published version and names/order before confirming.
The server allocates its own snapshot ID; use the returned ID for the
Attendance session, not the fixture label. The golden reviewed CSV remains
a separate end-to-end acceptance check.

### Optional recognition event consumer (#188, proposed)

The existing HTTP path remains unchanged. No chart workload is added. To opt in on a
separate reviewed deployment only, run `python -m services.attendance.recognition_consumer`
with `CIRRUS_ATTENDANCE_RECOGNITION_CONSUMER=1`. Apply migration 005, and apply the
updated `attendance_api` role grants first. The process uses that existing DB role,
its own scoped Keystone worker credential (never a teacher), fixed Recognition HTTPS
origin, verified dependency CA and required Kafka CA; it needs no Swift credentials.
The audit actor names the consumer, not the teacher. Do not enable it on Y.

The consumer validates the event and key, looks up the canonical result through REST,
then obtains the session mutation lock and verifies event/result/selected-photo bindings.
The event ID and canonical JSON digest are inserted atomically with reconciliation.
An exact replay is acknowledged without another REST call; a conflicting ID is sent
to the existing minimized DLQ. New IDs for the same current result do not advance the
revision. Completed results may create proposals but never final decisions; incomplete
or failed outcomes are recorded as ignored only after a verified canonical fetch and
binding. Human-reviewed, finalized and saved-draft sessions are left unchanged; the
conservative policy also leaves any session with historical human work on the HTTP path.
A malformed/stale/conflicting record must be confirmed in the DLQ before offset commit.
Unconfirmed DLQ, database or identity failures and exhausted REST reads stop without
committing the source offset; restart resumes from the confirmed offset. The caller
must alert on repeated process failure. The DLQ uses the existing schema and a stable
coordinate-derived letter ID; at-least-once delivery can duplicate letters.

Offline: `python -m unittest discover -s tests -p test_attendance_recognition_consumer.py`.
PostgreSQL fixture: `make test-postgresql` (the new tests use the restricted Attendance
role and scoped REST fixtures). `make attendance-recognition-check` exercises the handler
against disposable Kafka and PostgreSQL with synthetic Keystone and Recognition fixtures.
Team acceptance and deployment-specific validation are required before enabling.
