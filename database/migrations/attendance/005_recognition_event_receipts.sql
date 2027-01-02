-- #188: append-only event receipts, no result bodies or biometric data.
CREATE TABLE attendance.recognition_event_receipts (
    event_id attendance.identifier PRIMARY KEY,
    event_digest char(64) NOT NULL CHECK (event_digest ~ '^[0-9a-f]{64}$'),
    outcome varchar(20) NOT NULL CHECK (outcome IN ('applied','same_result','protected','ignored_outcome'))
);
CREATE TRIGGER immutable_recognition_event_receipts
    BEFORE UPDATE OR DELETE ON attendance.recognition_event_receipts
    FOR EACH ROW EXECUTE FUNCTION attendance.reject_change();
CREATE TRIGGER recognition_event_receipts_no_truncate
    BEFORE TRUNCATE ON attendance.recognition_event_receipts
    FOR EACH STATEMENT EXECUTE FUNCTION attendance.reject_change();
