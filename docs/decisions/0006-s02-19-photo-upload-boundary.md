# ADR 0006: S02-19 photo upload and event boundary

- **Status:** accepted for Sprint 2 integration implementation
- **Date:** 2026-12-10
- **Owners:** R2 Swift adapter, R3 attendance upload/reference/outbox, R4 recognition consumer
- **Scope:** S02-19 only; this records the working interface and does not claim a live checkpoint

## Decision

The attendance API validates and authorizes a JPEG or PNG upload before storage.
The encoded file limit is 10 MiB; decoded width and height are each limited to
4096 pixels. Multipart overhead is bounded separately, and at most four upload
requests may validate concurrently in one process.

Attendance reserves an unpredictable object ID, idempotency key, SHA-256 request
digest, Swift ETag, expiration and trusted session/snapshot/module/roster binding
in its own PostgreSQL database before writing. PostgreSQL never stores image
bytes. Swift receives a create-only PUT with `If-None-Match: *`. The adapter
confirms the ETag and `X-Delete-At` using metadata-only HEAD. If the PUT response
is ambiguous, the same reservation can be reconciled through
`inspect(container, object_id)`; the caller never overwrites or deletes an
ambiguous object. Reusing the key with a different body returns 409.

After Swift confirms the object, one PostgreSQL transaction stores the object
reference, marks the reservation stored, advances the attendance revision and
creates the contract-valid `photo.stored` outbox row. A dispatcher marks an
outbox row published only after the Kafka producer confirms delivery. This is
at-least-once publication; downstream processing must tolerate redelivery.
The event contains only the object reference and trusted binding, never image
bytes or embeddings.

The recognition consumer uses a separate scoped Swift reader and the same
immutable reference shape (`container`, `object_id`, `etag`). Reads are bounded,
conditional on ETag, checked against the object checksum and decoded under the
approved image limits. It emits `recognition.completed` only after the result
record is acknowledged and commits the source offset only after that output
confirmation. A Swift storage HTTP 401 causes one token re-authentication and
one request retry; a second 401 or any Swift 403 is fatal and leaves the source
offset uncommitted. A Keystone 401/403 while obtaining the application token is
also fatal, and so is a token whose project, role or method does not match or
whose body cannot be parsed; a Keystone reply that is not 200/201 or has no
`X-Subject-Token` stays retryable. The runnable consumer exits with code 2 and
closes the Kafka consumer, so the failed adapter is not reused in-process.

SAIO `v1tempauth` rehearsal credentials and DevStack Keystone application
credentials are separate schemas and providers. All Swift/Keystone endpoints
require verified HTTPS, TLS 1.2 or newer, a configured CA trust path, no
redirects and no proxy inferred from environment variables. Credentials are
protected external files. Production retention remains required configuration;
no duration is selected here.

For the synthetic checkpoint, the R1 [identity decision](https://github.com/nine11-tech/CIRRUS/issues/37#issuecomment-7872665982)
requires a password-authenticated teacher and current Keystone group membership
and project-scoped role assignments. A reviewed module/project/role mapping
does not itself grant access. The validator's injectable evidence contract and
the pending role, policy and revocation approvals are described in the
[Attendance runbook](../../services/attendance/README.md#keystone-validation-and-the-unresolved-grant-boundary).
The factory reads the private `CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE` mapping
using the exact `project_id`/`required_role` fields and denies uploads without a
resolver. Any resolver must be configured with an explicit positive maximum
evidence age; both observation age and evidence validity window are bounded.
R1/R2 approval of the live duration and revocation mechanism remains pending.

## Consequences

- S02-19 can be tested with a disposable broker and real Swift without changing
  the offline in-memory adapter or depending on frozen Sprint 3 PR #135.
- A pending reservation blocks finalization while its retention is active. An
  expired reservation cannot be retried or announced and no longer blocks
  finalization. Swift lifecycle expiry eventually removes an unreferenced object.
- A database failure after confirmed storage leaves the stable reservation for
  same-key recovery. The service does not delete after an ambiguous database
  acknowledgement.
- The outbox provides durable at-least-once delivery, not exactly-once Kafka
  publication. Durable recognition-job deduplication remains a separate
  requirement for multi-replica/restart scenarios.
- The implementation does not establish real DevStack HTTPS/CA configuration,
  credential issuance, a joint run or acceptance evidence. Those remain with
  their designated owners and approval gates on #37/#148.

## Checkpoint live grant adapter

The explicit `live_attendance_validator` factory implements the read-only
Keystone group-membership/direct project-role resolver. The synthetic teacher
uses the literal `teacher` role on the CIRRUS project through a group;
`synthetic-module` maps to that project and role. Evidence is reread per upload
and bounded to 15 seconds. The original factory stays fail-closed without a
resolver. The host must supply reviewed permission for membership and project
role reads as well as token validation; no provisioning or admin fallback is
performed. See the Attendance runbook for API paths, limits and revocation races.
