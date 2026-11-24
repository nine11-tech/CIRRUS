# services/attendance
SCAFFOLDED — Human-reviewed attendance and P/A exports.
No runnable implementation or passing deployment is implied.

S01-02 V1 business rules and local synthetic acceptance examples are documented in
[attendance rules](../../docs/domain/attendance-rules.md). R3 accepted the initial
specification; R1/R4 validation remains pending. The test-only adapter is not a
service implementation, REST/Kafka contract or database schema.

S01-09 adds [owned SQL migrations](../../database/migrations/attendance/001_initial.sql)
and the [ERD/review design](../../docs/architecture/postgresql-schema.md).
The service itself remains scaffolded.
