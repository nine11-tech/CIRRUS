-- The Attendance HTTP service and its photo outbox dispatcher (python -m services.attendance):
-- store.py and outbox.py (S02-19 upload), runtime_store.py (S03-01 sessions, review, drafts,
-- finalization, CSV), and the triggers those statements fire, which run with this role's
-- privileges. Views run with their owner's. Proven by tests/test_postgresql_attendance_role.py,
-- which reruns the Attendance PostgreSQL tests with the service connected as this role.
--
-- Not included: the finalization dispatcher (runtime_main --mode outbox), which has its own
-- role, attendance_finalizer.
GRANT USAGE ON SCHEMA attendance TO attendance_api;
GRANT SELECT ON attendance.sessions, attendance.roster_snapshots, attendance.roster_rows,
    attendance.finalizations, attendance.photo_upload_requests, attendance.outbox,
    attendance.photo_objects, attendance.selected_photos, attendance.recognition_results,
    attendance.proposals, attendance.review_flags, attendance.reviews,
    attendance.review_decisions, attendance.review_resolutions, attendance.review_drafts,
    attendance.draft_decisions, attendance.draft_resolutions, attendance.mutation_receipts,
    attendance.result_receipts, attendance.session_states, attendance.final_decisions
    TO attendance_api;
-- S03-07 retention (attendance/004_synthetic_retention.sql): the retained_identity trigger on
-- photo_objects reads retention_jobs as the inserting role, so photo uploads need SELECT on it.
-- The retention maintenance job itself runs under its own role, not this one.
GRANT SELECT ON attendance.retention_jobs TO attendance_api;
-- Evidence and records are append-only: their triggers reject UPDATE and DELETE anyway.
GRANT INSERT ON attendance.sessions, attendance.roster_snapshots, attendance.roster_rows,
    attendance.finalizations, attendance.photo_upload_requests, attendance.outbox,
    attendance.photo_objects, attendance.selected_photos, attendance.recognition_results,
    attendance.proposals, attendance.review_flags, attendance.reviews,
    attendance.review_decisions, attendance.review_resolutions, attendance.review_drafts,
    attendance.draft_decisions, attendance.draft_resolutions, attendance.mutation_receipts,
    attendance.result_receipts, attendance.audit_log, attendance.finalization_outbox
    TO attendance_api;
-- Only the columns the service changes. FOR UPDATE row locks (sessions, selected_photos, and
-- the roster-position trigger on roster_snapshots) need an UPDATE grant on some column.
GRANT UPDATE (revision, current_result_id) ON attendance.sessions TO attendance_api;
GRANT UPDATE (row_count) ON attendance.roster_snapshots TO attendance_api;
GRANT UPDATE (photo_id) ON attendance.selected_photos TO attendance_api;
GRANT UPDATE (state, stored_at) ON attendance.photo_upload_requests TO attendance_api;
GRANT UPDATE (published_at) ON attendance.outbox TO attendance_api;
-- Optional #188 consumer uses the existing Attendance DB role. Event receipts are append-only.
GRANT SELECT, INSERT ON attendance.recognition_event_receipts TO attendance_api;
