-- The finalization dispatcher (python -m services.attendance runtime_main --mode outbox):
-- services/attendance/finalization_outbox.py and runtime_store.finalization_payload(). Proven by
-- tests/test_postgresql_service_roles.py, which reruns the finalization outbox tests with the
-- dispatcher connected as this role.
--
-- No INSERT: attendance_api writes the outbox row in the finalization transaction.
GRANT USAGE ON SCHEMA attendance TO attendance_finalizer;
GRANT SELECT ON attendance.finalization_outbox, attendance.finalizations, attendance.sessions,
    attendance.roster_snapshots TO attendance_finalizer;
-- Delivery state only (FOR UPDATE SKIP LOCKED needs it too); the guard_outbox trigger rejects
-- any change to the event itself.
GRANT UPDATE (attempts, available_at, delivered_at) ON attendance.finalization_outbox
    TO attendance_finalizer;
