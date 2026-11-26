# services/students
SCAFFOLDED — Enrollment and official roster ownership.
No runnable implementation or passing deployment is implied.

S01-08 [OpenAPI v1](../../contracts/http/v1/students.openapi.json) describes academic
records, enrollment and immutable roster snapshots. See [contract ownership and
pending team decisions](../../contracts/README.md).

S01-09 adds [students-owned SQL migrations](../../database/migrations/students/001_initial.sql)
and documents the [ERD and ownership boundaries](../../docs/architecture/postgresql-schema.md).
The students schema stores academic records, official roster snapshots and Swift
reference metadata.
