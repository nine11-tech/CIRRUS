-- The Students HTTP service (services/students/http.py and store.py). Proven by
-- tests/test_postgresql_service_roles.py, which reruns the Students PostgreSQL HTTP tests with
-- the server connected as this role. Triggers run with this role's privileges unless they are
-- SECURITY DEFINER (the sensitive-edit audit and bind_verified_actor are).
--
-- Not included: sensitive_audit and audit_context (written only by those SECURITY DEFINER
-- functions), reference_objects and the S03-07 retention tables (retention job), and DELETE.
GRANT USAGE ON SCHEMA students TO students_api;
GRANT SELECT, INSERT ON students.students, students.modules, students.enrollments,
    students.roster_snapshots, students.roster_rows, students.mutation_receipts TO students_api;
-- Every write request binds its verified actor first (http.py); the migration revokes it
-- from PUBLIC.
GRANT EXECUTE ON FUNCTION students.bind_verified_actor(students.identifier, students.identifier)
    TO students_api;
-- set_enrollment upserts: ON CONFLICT ... DO UPDATE SET state, updated_at.
GRANT UPDATE (state, updated_at) ON students.enrollments TO students_api;
-- Row locks only. FOR UPDATE needs UPDATE on some column: module(lock=True) serializes
-- enrollment and roster import (kept, as agreed on #61), and the roster_position_bound trigger
-- locks its snapshot. immutable_snapshot rejects every UPDATE of a snapshot anyway, and
-- students/006 rejects any UPDATE that changes a module's created_at.
GRANT UPDATE (created_at) ON students.modules TO students_api;
GRANT UPDATE (row_count) ON students.roster_snapshots TO students_api;
