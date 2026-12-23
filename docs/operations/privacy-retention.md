# S03-07 synthetic retention runbook

Owner: R3 — mizolah123. Related to #44. Scope: private fixture object expiry and
Students/Attendance metadata cleanup, using the current dev schemas independently
of the S03-01 Attendance runtime. No production duration or ingestion is enabled.

## Configure and wire the owner

Set CIRRUS_DATA_MODE=synthetic and explicitly set
CIRRUS_SYNTHETIC_RETENTION_SECONDS to a positive decimal integer, at most
2147483647 (technical integer bound, not an institutional retention decision).
CIRRUS_SYNTHETIC_EXPIRY_MODE accepts at (default) or after. There is no default
retention duration. Fractional/boolean/negative/zero/overflow values are rejected.
Deadlines round up and stay inside Swift's ten-digit epoch range. Invalid test
clocks fail closed. Keep the host and Swift clocks synchronized within five
seconds. after adds a five-second safety guard to the remaining configured
interval; the verified server X-Delete-At, not a local estimate, becomes the
cleanup boundary. Transport delay can lengthen this minimum fixture duration;
unexpected readbacks are reported rather than accepted blindly.

Use an owner-controlled, dedicated **private synthetic container**. Do not point
this worker at real biometric storage. Register only synthetic-* object keys with
metadata already written by the owner. Keys must be immutable and never reused,
including after expiry. Verify private ACLs, TLS, token scope and denied anonymous
access with the [Swift security procedure](swift-security-verification.md).
The worker neither changes ACLs nor creates public/signed URLs. It only sends
object HEAD and POST; it never downloads content, uploads bytes or sends DELETE.

Store endpoint, token source and owner PostgreSQL connection settings in protected
local configuration. HTTPSwiftTransport requires a TLS account endpoint of shape
https://swift.invalid/v1/AUTH_project (placeholder only); it verifies TLS and
rejects userinfo, query, fragment and redirects. No credentials belong in command
arguments, environment templates, transcripts or audit. Obtain current scoped
credentials through deployment's Keystone wiring, not a local identity database.
No working live Keystone validator is claimed by S03-07's injected test validator.

Example wiring inside the owning service (names below are injected protected
deployment dependencies, not command-line inputs):

```python
import os

from infrastructure.swift.retention import HTTPSwiftTransport, Policy, SwiftExpiry
from services.students.retention import worker  # Use attendance.retention for photos.

policy = Policy.from_environment(os.environ)
swift = SwiftExpiry(HTTPSwiftTransport(swift_endpoint, swift_token_provider),
                    container=private_fixture_container)
maintenance = worker(owner_connection_factory, swift, keystone_validator,
                     project_id=keystone_project_id, worker_id=dedicated_worker_id,
                     policy=policy, data_mode=os.environ['CIRRUS_DATA_MODE'])
job_id = maintenance.plan(resource_id, credential=current_credential,
                          correlation_id=correlation_id)
results = maintenance.run_batch(credential=current_credential,
                                correlation_id=correlation_id, limit=100)
```

Integrate plan after fixture metadata has committed; then invoke run_batch on
periodic owning-service maintenance ticks, including after restarts. plan persists
before any remote effect. If the process stops before planning, metadata remains
unenrolled: retry registration from the fixture-ingestion task. No deployed
scheduler or public maintenance HTTP endpoint is introduced here. The callable
hook is executable and tested; production hosting is a deployment integration step.
The existing LocalSwiftAdapter remains the offline storage experiment; use
SwiftExpiry with the HTTP transport for this workflow, not its in-memory expiry
as a claim of live Swift deletion.

## Database migration and grants

Attendance's normal uploader assigns opaque random object names, which are not
eligible for this synthetic-only worker. Synthetic integration fixtures explicitly
assign `synthetic-` names; the prefix is not a means to classify real photographs
as synthetic. Operators must not rename or register real objects to use this flow.
The uploader's idempotency reservation and photo outbox remain durable when photo
metadata expires. A pending event may therefore refer to an expired object; a
consumer must handle an absent Swift object rather than treating publication as
proof that the object remains available. Upload replay returns a conflict once
the photo metadata is gone; the original reservation and event remain intact.
Attendance 004 protects receipt identity and photo outbox evidence against
rewrites, deletion and truncation; reserved uploads may still become stored or
expired, and an outbox event may still be acknowledged once.
The selected-photo foreign key cascades
on cleanup, so subsequent reconciliation must not accept the expired selection.

Use the existing approved migration runner on an explicitly selected isolated
database. The additive files students/005_synthetic_retention.sql and
attendance/004_synthetic_retention.sql follow the published Attendance 003 migration. Published migrations
and database/apply.sql remain unchanged. The repository's local runner applies
the combined test schema; production service owners must deploy only their own
ordered schema migrations through their reviewed provisioning process. No
cross-service grant, FK, trigger or write is introduced.

The migrator owns DDL. The dedicated maintenance database role gets only USAGE
on its schema; SELECT/DELETE on reference_objects or photo_objects, plus UPDATE
of reference_id/photo_id for PostgreSQL's SELECT FOR UPDATE row-lock requirement
(registered identities remain guarded against changes); SELECT/INSERT
on retention_jobs and retention_audit; UPDATE of verified_expiry, last_attempt_at,
completed_at on retention_jobs; and USAGE on retention_audit_audit_id_seq.
Students additionally needs EXECUTE on bind_verified_actor. Never grant table
ownership, DDL, TRUNCATE, audit UPDATE/DELETE, general intent UPDATE, the other
service's schema, or direct audit_context/sensitive_audit writes. Metadata writers
also need SELECT on their local retention_jobs for the identity-fencing trigger.
Real restricted-role tests exercise this grant set. No roles/passwords are
provisioned by the migrations.

retention_jobs is an immutable intent and deletion tombstone; it deliberately
survives removable metadata. retention_audit has fixed events, one terminal
receipt per attempt, and correlation indexes. Both reject deletion/truncation;
audit also rejects updates. SQL constraints enforce positive intervals and expiry
ordering. Existing references are preserved without automatic enrollment.

Attendance photo deletion now requires a matching expired synthetic intent and
an absence observation made in the same transaction and database role. Its
existing INSERT/UPDATE guards and all session/review/finalization protections are
preserved. This removes only photo lookup metadata, never the human attendance
decision. Students still binds the verified actor for its existing sensitive
delete audit. Its pre-existing audit_context lifecycle limitation remains in
[ADR 0005](../decisions/0005-migration-audit-context.md); no purge is added here.

## Reconcile and investigate

1. Inspect intent_created, then schedule_verified and verified_expiry. A POST
   failure or mismatch leaves the intent pending. Replaying a successful header
   write whose DB commit failed verifies the existing header without renewal.
2. At expiry, an X-Newest HEAD must observe 404. While it returns 200, keep
   metadata and retry. 401/403/429/5xx, connection failure and redirects are errors.
3. Commit api_absence_observed, metadata deletion and the terminal receipt in one
   owner transaction. Missing metadata is recorded as metadata_already_missing;
   inconsistent scope/version is quarantined without a remote write or deletion.
4. Reuse the attempt_id and correlation_id to recover an uncertain receipt. A new
   retry gets a new attempt ID. Row locks serialize workers. An audit/DB failure
   rolls back metadata work; a lost commit acknowledgement remains unconfirmed
   until replay. Do not manufacture a deletion result from an attempt start.
5. An unconfirmed intent whose original scheduling deadline was missed can be
   scheduled in the future as schedule_verified_late. Investigate the outage;
   this event makes the retention extension explicit. Batches rotate failed jobs
   by last_attempt_at so they cannot permanently starve newer jobs.

For evidence, join the owner's retention_audit and retention_jobs on job_id. Keep
only IDs, policy/deadlines, event, actor, database role, correlation, transaction
and timestamps in exports. Audit/tombstone retention and real erasure SLAs need
institutional approval. Restricted audit is tamper-resistant to ordinary service
roles, not to a superuser/DDL owner. No WORM/cryptographic attestation is claimed.

Swift [expiring-object documentation](https://docs.openstack.org/swift/2026.2/overview_expiring_objects.html)
states that expired objects can return 404 before physical reaping. Therefore
API absence is the evidence boundary. Do not report disk/replica/backup erasure.
Backup deletion, restore filtering, derived recognition storage and in-flight jobs
need separate verified owner processes before real biometric use.

## Validate and collect live proof

```sh
python3 -m pip install --require-hashes -r tests/contracts/requirements.lock -r services/students/requirements.lock
python3 -B -m unittest discover -s tests -p test_retention.py -v
make validate
make test
make test-postgresql
make ci
git diff --check
```

Use a non-root Linux/WSL account for temporary PostgreSQL. For long Windows/WSL
runs, snapshot the exact tracked and nonignored untracked files into a fresh
Linux-native directory, preserve Git file modes and include local Git history for
the CI secret scan. Verify source SHA-256 values before running. Do not edit,
commit or publish from that copy. Keep venvs/caches out of the source snapshot.

Live Swift is **not verified** by fakes. On the designated authorized host, use
fresh synthetic objects in both private fixture containers, register their owner
metadata, exercise both modes, record sanitized POST/HEAD status and expiry
readback, then run maintenance through expiry. Record actual 404, committed audit
and removed metadata; exercise a still-visible expired object and a denied worker
as well. Do not record tokens or bodies. Physical reaping and backup erasure need
additional independent operator evidence; an API trace cannot establish either.
Do not touch existing containers, volumes or project data during tests.
