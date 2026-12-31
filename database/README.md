# S01-09 — SQL PostgreSQL

- [ERD, tables, intégrité, frontières et décisions en attente](../docs/architecture/postgresql-schema.md).
- [Ordre des migrations et tests locaux isolés](../docs/operations/postgresql.md).
- [Manifeste psql pour une base neuve](apply.sql).
- [Runner S02-06 avec historique et rollback limité](migrate.py).
- [S03-11 service login roles](roles.py): one role per [roles/](roles) file, holding exactly
  its grants; the password comes from the service's DSN and reaches PostgreSQL as a SCRAM
  verifier only.

Migrations numérotées et transactionnelles par service. Aucun service de
production, aucune donnée réelle, aucune écriture interservices. Les fixtures
synthétiques sont réservées aux tests ; les détails des validations réellement
exécutées figurent dans le rapport S01-09.

Issue #61 adds the notifications schema (`migrations/notifications/001_inbox.sql`) and its
service login `notifications_worker` (`roles/notifications_worker.sql`). It also adds the
logins `students_api` (Students HTTP service) and `attendance_finalizer` (finalization
dispatcher), proven by `tests/test_postgresql_service_roles.py`. `migrations/students/006_module_created_at_guard.sql`
rejects any UPDATE that changes `students.modules.created_at`, for every role: `students_api`
holds `UPDATE (created_at)` only for the module lock (`SELECT ... FOR UPDATE`).

S02-19 adds attendance-owned upload reservations and a durable photo.stored
outbox. These tables keep request digests and Swift references only; image
bytes remain in private Swift.
