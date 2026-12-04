# Students · S02-05

Students owns student business records, academic modules, enrollment state and
immutable official roster snapshots. The service uses its own PostgreSQL schema.
Attendance consumes roster data over the [S01-08 Students HTTP API](../../contracts/http/v1/students.openapi.json).
The service has no login accounts or biometric data path.

| Operation | Behavior |
| --- | --- |
| `POST /students`, `POST /modules` | A verified human administrator with the configured project grant creates an academic record. Duplicate IDs return `409`. |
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
and order from the authorized official import. Student records and enrollment
states are managed separately.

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
Shared hashing and retention policy remain a team integration decision.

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
on `students.bind_verified_actor` after trusted identity validation. Audit rollback
is refused after migration 004; no receipts rollback is supplied. Use a migration
role for DDL and a runtime role with Students-only
permissions. Pass the Students DSN from server configuration or a deployment
secret store.

The HTTP adapter can be hosted by calling `students_server(address,
postgres_connector(dsn), validator, project_id=configured_project)` and
serving the returned server. The injected validator must verify the bearer
credential, project and current grants against trusted Keystone data. Claims
from request headers or payloads cannot supply a subject, role, project or
grant. The adapter requires a typed principal and applies OpenAPI operation
permissions. Unavailable or malformed validator output fails closed.

S01-09 has no project ownership column for modules. Each Students deployment
binds its entire database to one server-configured Keystone project. Use a
separate database for another project. There is no tenant selection from
request input. The eventual S02-04 integration supplies the trusted validator
and production transport. This branch includes only a synthetic validator in
the tests and has no built-in public listener or demo credentials.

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
