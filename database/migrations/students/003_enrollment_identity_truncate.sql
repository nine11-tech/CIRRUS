-- S02-06 review correction. Never change the checksum-tracked 002 migration.
ALTER TABLE students.sensitive_audit ADD COLUMN module_id students.identifier;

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
        INSERT INTO students.sensitive_audit(actor_id, database_role, action, resource_id, module_id,
                                             correlation_id, before_state, after_state)
        VALUES (context_row.actor_id, session_user, 'enrollment_' || lower(TG_OP), OLD.student_id, OLD.module_id,
                context_row.correlation_id, OLD.state, CASE WHEN TG_OP = 'UPDATE' THEN NEW.state ELSE NULL END);
    ELSE
        INSERT INTO students.sensitive_audit(actor_id, database_role, action, resource_id, correlation_id)
        VALUES (context_row.actor_id, session_user, 'reference_' || lower(TG_OP), OLD.reference_id, context_row.correlation_id);
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END;
$$;

-- Statement triggers also fire for TRUNCATE ... CASCADE. Reject even an empty table.
CREATE FUNCTION students.reject_sensitive_truncate() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Protected Students table cannot be truncated: %', TG_TABLE_NAME USING ERRCODE = '23514';
END;
$$;
CREATE TRIGGER no_truncate_students BEFORE TRUNCATE ON students.students
    FOR EACH STATEMENT EXECUTE FUNCTION students.reject_sensitive_truncate();
CREATE TRIGGER no_truncate_modules BEFORE TRUNCATE ON students.modules
    FOR EACH STATEMENT EXECUTE FUNCTION students.reject_sensitive_truncate();
CREATE TRIGGER no_truncate_enrollments BEFORE TRUNCATE ON students.enrollments
    FOR EACH STATEMENT EXECUTE FUNCTION students.reject_sensitive_truncate();
CREATE TRIGGER no_truncate_references BEFORE TRUNCATE ON students.reference_objects
    FOR EACH STATEMENT EXECUTE FUNCTION students.reject_sensitive_truncate();
CREATE TRIGGER no_truncate_audit BEFORE TRUNCATE ON students.sensitive_audit
    FOR EACH STATEMENT EXECUTE FUNCTION students.reject_sensitive_truncate();
