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
No admin or Swift access is required. Authentication is repeated for each
validation; no secret or token is logged. Invalid/revoked tokens are denied;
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

Other attendance operations remain scaffolded. This does not claim a live
DevStack deployment or a passing #37 real-component checkpoint.

S03-14 observes the preserved acceptance adapter's human review/finalization in an
explicit [synthetic observability rehearsal](../../docs/operations/observability.md).
No Attendance runtime, S03-01 implementation or database write path is added.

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

### Runnable checkpoint grant resolver

For the S02-19 checkpoint, explicitly select
`services.auth.keystone:live_attendance_validator` as the auth factory. It loads
exactly the same private credential, CA and module map as `attendance_validator`.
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
The host operator must configure least-privilege policy and verify those reads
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
