-- Standalone guard too: dropping module_id must never erase historical identity.
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM students.sensitive_audit) THEN
        RAISE EXCEPTION 'Historical audit rows make rollback irreversible';
    END IF;
END $$;
DROP TRIGGER no_truncate_audit ON students.sensitive_audit;
DROP TRIGGER no_truncate_references ON students.reference_objects;
DROP TRIGGER no_truncate_enrollments ON students.enrollments;
DROP TRIGGER no_truncate_modules ON students.modules;
DROP TRIGGER no_truncate_students ON students.students;
DROP FUNCTION students.reject_sensitive_truncate();
CREATE OR REPLACE FUNCTION students.record_sensitive_edit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, students AS $$
DECLARE context_row students.audit_context%ROWTYPE;
BEGIN
    SELECT * INTO context_row FROM students.audit_context
      WHERE backend_pid = pg_backend_pid() AND transaction_id = txid_current();
    IF NOT FOUND OR context_row.database_role <> session_user THEN
        RAISE EXCEPTION 'Sensitive edit requires a verified actor context' USING ERRCODE = '23514';
    END IF;
    IF TG_TABLE_NAME = 'students' THEN
        INSERT INTO students.sensitive_audit(actor_id, database_role, action, resource_id, correlation_id)
        VALUES (context_row.actor_id, session_user, 'student_' || lower(TG_OP), OLD.student_id, context_row.correlation_id);
    ELSIF TG_TABLE_NAME = 'modules' THEN
        INSERT INTO students.sensitive_audit(actor_id, database_role, action, resource_id, correlation_id)
        VALUES (context_row.actor_id, session_user, 'module_' || lower(TG_OP), OLD.module_id, context_row.correlation_id);
    ELSIF TG_TABLE_NAME = 'enrollments' THEN
        INSERT INTO students.sensitive_audit(actor_id, database_role, action, resource_id, correlation_id, before_state, after_state)
        VALUES (context_row.actor_id, session_user, 'enrollment_' || lower(TG_OP), OLD.student_id, context_row.correlation_id,
                OLD.state, CASE WHEN TG_OP = 'UPDATE' THEN NEW.state ELSE NULL END);
    ELSE
        INSERT INTO students.sensitive_audit(actor_id, database_role, action, resource_id, correlation_id)
        VALUES (context_row.actor_id, session_user, 'reference_' || lower(TG_OP), OLD.reference_id, context_row.correlation_id);
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END;
$$;
ALTER TABLE students.sensitive_audit DROP COLUMN module_id;
