# Students · S02-05

Students owns student business records, academic modules, enrollment state and
immutable official roster snapshots. The service uses its own PostgreSQL schema.
Attendance consumes roster data over the [S01-08 Students HTTP API](../../contracts/http/v1/students.openapi.json).
The service has no login accounts or biometric data path.

| Operation | Behavior |
| --- | --- |
| `POST /students`, `POST /modules` | A verified human administrator with the configured project grant creates an academic record. Duplicate IDs return `409`. In a deployment this is a [`cirrus-admin`](../auth/README.md#roster-administrator), also for the two writes below. |
| `GET /students/{student_id}` | An eligible caller needs `students.read` on a module with an active enrollment for the student. Missing and invisible records return `404`. |
| `GET /modules`, `GET /modules/{module_id}` | Uses explicit `students.read` module grants. The list returns the first 1,000 visible IDs in database sort order, the contract's response limit. |
| `PUT /modules/{module_id}/enrollments/{student_id}` | An admin with `students.manage` on the module sets `enrolled` or `withdrawn`. Both records must exist. The composite key keeps one relationship and repeating the same state preserves its update timestamp. |
| `POST /modules/{module_id}/rosters` | An admin with `students.manage` on the module publishes an official snapshot from ordered JSON rows. |
| `GET /modules/{module_id}/rosters/current`, `GET /rosters/{snapshot_id}` | Eligible callers with `students.roster.read` on the owning module read the current or requested immutable snapshot. |

These paths are relative to `/api/v1/students`. Requests use the existing
`Authorization` and `X-Correlation-ID` headers. Mutations also require an
`Idempotency-Key`.

## Import and provenance

Create the module and student records, then enroll the students through the
API. To import the first official roster, post a JSON document such as:

```json
{
  "source_id": "synthetic-registrar-export",
  "expected_roster_version": 0,
  "students": [
    {"student_id": "SYN-002", "student_name": "Synthetic Student Beta"},
    {"student_id": "SYN-001", "student_name": "Synthetic Student Alpha"}
  ]
}
```

The import rejects malformed or empty bodies, duplicate student IDs and rows
without an active enrollment in the selected module. The snapshot stores names
and order exactly from the authorized official import, including meaningful
spacing. An official imported name may differ from the mutable student business
record: it is the administration's name at capture time, not a directory update.
Students validates the ID and active enrollment, not equality with the directory
name. Subsequent directory or enrollment changes never rewrite historical names.

PostgreSQL locks the module for publication and enrollment changes. Within
one transaction, the service checks the expected version, allocates the next
version, inserts the header and ordered rows, and records the idempotency
receipt. The existing foreign keys, uniqueness constraints and deferred
completeness check apply. Failure rolls back the entire mutation. The current
snapshot is the highest committed version for that module. Existing snapshots
stay immutable, including after an enrollment change. A stale expected version
returns `412`.

The same subject, operation, resource, key and canonical request replay the
original response, even after a newer version is published. A key reused for
different content returns `409`. Canonicalization sorts JSON object keys,
preserves array order and treats the correlation ID as transport metadata.
The Students implementation records a SHA-256 digest and a durable receipt
with no automatic expiry. A roster receipt stores only the snapshot ID.
This is Students' explicit Python JSON canonical form (UTF-8,
sorted object keys, compact separators, no Unicode normalization), not a claim of
a shared RFC 8785 canonicalizer. Correlation is validated separately and excluded
from the digest; ordered students remain order-sensitive. No receipt stores a
bearer credential. Receipt expiry/retention and cross-service canonical hashing
remain a coordinated R3/R5/R4 follow-up. No automatic deletion or expiry is
introduced: deleting a receipt could allow an old key to repeat a mutation.

The public representation includes the source reference, capture time, module,
snapshot ID, roster version and ordered rows. The authorized admin identifies
the official source via `source_id`. The contract supplies no external source
registry or signature, so the reference records the admin's declared source.
The database captures the actor from the verified principal, the original
correlation ID and the row count. The public schema exposes none of those three
internal fields. Current-roster discovery adds the contract's `official` and
`current` flags and returns `404` when a permitted module has no snapshot.

## PostgreSQL and trusted authorization

Install the hash-locked requirements from the repository root.

```sh
python3 -m pip install --require-hashes \
  -r tests/contracts/requirements.lock -r services/students/requirements.lock
```

The pure Python driver uses system `libpq`. Use the migration runner and its
ordered, checksum-tracked migrations, including Students audit migrations and
`004_mutation_receipts.sql`. The runtime role must be explicitly granted execute
on `students.bind_verified_actor` after trusted identity validation. The deployed
login is `students_api` (`database/roles/students_api.sql`): its `UPDATE (created_at)` on
`students.modules` exists only for the module lock, and migration 006 rejects any change to
`created_at`. Audit rollback
is refused after migration 004; no receipts rollback is supplied. Published
Students migrations 001/002/003 are byte-for-byte unchanged from dev.
A legacy local schema created by this feature's former standalone
`002_mutation_receipts.sql` must be reconciled explicitly by its owner; do not
rename history entries, fabricate checksums, drop data or baseline it as S01-09.
Use a migration role for DDL and a runtime role with Students-only permissions. Pass the Students DSN from server configuration or a deployment
secret store.

### Start the service

```sh
python3 -B -m services.students
```

All settings come from the environment and all are required. A missing or wrong one stops the start with
one line that names the problem and never the value. Identities come only from Keystone
(`students_validator`, see the [Auth README](../auth/README.md#keystone-integration)); there is no synthetic mode.

| Setting | Meaning | Private file |
|---|---|---|
| `CIRRUS_STUDENTS_BIND_HOST` | Address to listen on, for example `0.0.0.0` in a container. Accepts an IPv4 address or a host name only, never IPv6. | no |
| `CIRRUS_STUDENTS_PORT` | Port, 1 to 65535 | no |
| `CIRRUS_STUDENTS_PROJECT_ID` | The CIRRUS project of this deployment and its database | no |
| `CIRRUS_STUDENTS_DSN_FILE` | One line: the PostgreSQL DSN of the Students login | yes |
| `CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE` | The validation credential, role `service` | yes |
| `CIRRUS_KEYSTONE_CA_FILE` | CA bundle for Keystone | no |
| `CIRRUS_KEYSTONE_SERVICE_PROJECT_ID` | Project of the validation credential | no |
| `CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE` | Module to project and role | yes |
| `CIRRUS_KEYSTONE_SERVICE_IDENTITIES_FILE` | The service map. Attendance needs `students.roster.read` in it | yes |

- A private file is a regular file owned by the service's user, mode 0400 or 0600, with one link, no symlink
  in its path and at most 16384 bytes.
- The service speaks plain HTTP. Expose it only through the approved TLS gateway.
- `GET /healthz` needs no token. It answers `{"status": "ok"}` when the database answers, otherwise 503. It
  does not ask Keystone. The service starts without its database and becomes ready when it answers.
  Use it for readiness only, with a probe timeout above 5 s (the database call's own `connect_timeout`);
  it is not a liveness check, and a database outage alone must never restart the process.
- SIGTERM stops new requests, finishes those in progress and exits with 0. With a very slow Keystone this can
  take longer than the usual 30 s grace period.
- `CIRRUS_OBSERVABILITY_ENABLED=true` is optional and needs `CIRRUS_DATA_MODE=synthetic`.

### The DSN

The database connection comes only from `CIRRUS_STUDENTS_DSN_FILE`. `services/students/__main__.py`
enforces this before any connection is attempted, and never prints the DSN or a part of it:

- The start is refused if any variable libpq reads is set, for example `PGHOST` or `PGPASSWORD`. The
  message names the variable, never its value. The list is in [libpq_env.py](../libpq_env.py). Variables
  libpq does not read are allowed, for example `PGDATA`, which the official postgres image sets.
- The parsed DSN must set non-empty `host`, `dbname`, `user` and `password`. The message names
  whichever of these is missing. A DSN that gives only something like `connect_timeout=5` is refused
  for a missing `host`, not silently filled in from libpq's own defaults.
- The DSN must not set `service`, `servicefile` or `passfile`: each names another source of connection
  parameters (`pg_service.conf` or a service file) instead of the DSN itself.
- Together these rules mean `.pgpass` and `pg_service.conf` are never consulted: a missing password is
  refused outright instead of falling back to `.pgpass`, and `PGSERVICEFILE`/`PGPASSFILE` can never be
  set (libpq reads both, so they are on the list) while `service`/`passfile` can never appear in the DSN itself.

### SQL rights of the Students login

Every operation needs `USAGE ON SCHEMA students`. On top of that, exactly:

| Operation | Rights on `students.*` |
|---|---|
| `GET /modules`, `GET /modules/{id}` | SELECT on `modules` |
| `GET /students/{id}` | SELECT on `students`, `enrollments` |
| both roster reads | SELECT on `roster_snapshots`, `roster_rows` |
| every write | EXECUTE on `bind_verified_actor`; SELECT and INSERT on `mutation_receipts`; plus its row below |
| create a student | SELECT and INSERT on `students` |
| create a module | SELECT and INSERT on `modules` |
| set an enrollment | SELECT and UPDATE(`created_at`) on `modules`; SELECT on `students`; SELECT, INSERT and UPDATE(`state`, `updated_at`) on `enrollments` |
| import a roster | SELECT and UPDATE(`created_at`) on `modules`; SELECT on `enrollments`; SELECT, INSERT and UPDATE(`row_count`) on `roster_snapshots`; SELECT and INSERT on `roster_rows` |

UPDATE on `created_at` and `row_count` is there for the row locks; the service never changes these columns.
The grant alone would still allow a change of `modules.created_at`. The guard against that comes with the
`students_api` role in #197.
Teachers and services reach only the reads. The writes need `students.manage`, which only a verified
[roster administrator](../auth/README.md#roster-administrator) holds (Keystone role `cirrus-admin`).
`tests/test_postgresql_roster_admin.py` loads the frozen roster that way, as `students_api`.
`tests/test_postgresql_service_start.py` proves this table by removing one right at a time.

### Hosting the adapter in tests

The HTTP adapter can also be hosted by calling `students_server(address,
postgres_connector(dsn), validator, project_id=configured_project)` and
serving the returned server. The injected validator must verify the bearer
credential, project and current grants against trusted Keystone data. Claims
from request headers or payloads cannot supply a subject, role, project or
grant. The adapter accepts the shared S02-04 Auth `Identity` directly and retains
the legacy trusted `Principal` interface for existing adapters. It first calls
Auth's `verified_identity` validator on a request-local permission snapshot,
then maps subject, project, human status and roles unchanged. Only explicit
Students project/module action grants are copied; self permissions and unrelated
Auth/Attendance/Recognition/Notifications grants never grant Students access.
Invalid/revoked credentials return 401, insufficient grants return 403 (or an
empty caller-visible module list), and malformed/unavailable trusted output
returns a safe 503 before a database connection is opened.

The same authenticated request transaction binds the verified subject and
validated correlation with `students.bind_verified_actor` before mutation.
A receipt failure rolls back enrollment, sensitive audit, actor context and
receipt together. Unexpected database failures retain the contract's safe 503;
the diagnostic logger records only a five-character SQLSTATE, never query text,
parameters, exception details, credentials or student data.

The OpenAPI policy requires a human admin for project-level student/module
creation. Module-scoped enrollment and roster import require admin plus the
exact module's `students.manage` grant; those two operations deliberately have
no `human_only` restriction. A verified non-human admin with that grant is
therefore eligible and is audited under its own verified subject. A worker role
alone cannot administer enrollments or imports. No extra role or permission is
inferred from being a service identity.

For historical snapshot IDs, an eligible caller with roster access on another
module receives the same 404 as an absent ID. Project/role denials and explicit
module-path denials remain 403 before lookup. Current and historical successful
responses keep the existing S01-08/S02-07 field sets, provenance and order.

S01-09 has no project ownership column for modules. Each Students deployment
binds its entire database to one server-configured Keystone project. Use a
separate database for another project. There is no tenant selection from
request input. S02-04 supplies the shared trusted identity/policy interface.
Tests run both
Auth `/me` and Students against the same synthetic validator and real disposable
PostgreSQL. `/me.module_ids` is the broader assignment scope; Students' listing
is the subset with `students.read`, which a roster administrator does not have. Live Keystone, production transport and
role provisioning remain deployment work. There is no demo credential.

## Local validation

From the repository root, use a non-root Linux/WSL user with PostgreSQL server
and client tools, `libpq`, and the pinned Python dependencies installed.

```sh
CIRRUS_POSTGRES_TESTS=1 python3 -m unittest tests.test_postgresql_students -v
make test-postgresql
make validate
make test
```

The acceptance suite starts PostgreSQL on a private Unix socket and sends HTTP
requests to a loopback test listener. It creates and cleans up its own database
cluster. It does not use a supplied deployment DSN. See the
[PostgreSQL runbook](../../docs/operations/postgresql.md).

## S03-07 retention maintenance

`retention.worker` schedules private synthetic reference expiry and reconciles only
Students-owned metadata, with durable intent and audit. It uses the existing Auth
Identity boundary, not a new identity store. See the
[runbook](../../docs/operations/privacy-retention.md) and
[evidence](../../docs/evidence/sprint-3/S03-07.md).

# S03-14 instrumentation

students_server accepts optional Telemetry for closed JSON HTTP signals and
finite-label metrics. The owning service retains all identity, permission and SQL
transaction decisions. Real temporary PostgreSQL tests verify sink failure does
not change commit/rollback behavior. See the
[runbook](../../docs/operations/observability.md).
