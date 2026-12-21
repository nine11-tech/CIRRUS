-- S02-06. Applied by database/migrate.py in one transaction.
CREATE TABLE students.sensitive_audit (
    audit_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor_id text NOT NULL,
    database_role text NOT NULL,
    action text NOT NULL CHECK (action IN ('student_update', 'student_delete',
        'module_update', 'module_delete', 'enrollment_update', 'enrollment_delete',
        'reference_update', 'reference_delete')),
    resource_id students.identifier NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    correlation_id students.identifier NOT NULL,
    before_state varchar(9),
    after_state varchar(9)
);

-- Ordinary clients cannot write this table. Only a trusted service role may be
-- granted EXECUTE on bind_verified_actor after Keystone validation.
CREATE TABLE students.audit_context (
    backend_pid integer NOT NULL,
    transaction_id bigint NOT NULL,
    actor_id students.identifier NOT NULL,
    correlation_id students.identifier NOT NULL,
    database_role text NOT NULL,
    bound_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (backend_pid, transaction_id)
);
REVOKE ALL ON students.audit_context FROM PUBLIC;

CREATE FUNCTION students.bind_verified_actor(p_actor students.identifier,
    p_correlation students.identifier) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, students AS $$
BEGIN
    IF p_actor IS NULL OR p_correlation IS NULL THEN
        RAISE EXCEPTION 'Verified actor and correlation are required' USING ERRCODE = '23514';
    END IF;
    INSERT INTO students.audit_context
        (backend_pid, transaction_id, actor_id, correlation_id, database_role)
    VALUES (pg_backend_pid(), txid_current(), p_actor, p_correlation, session_user);
    -- Never silently rebind a transaction to another actor.
END;
$$;
REVOKE ALL ON FUNCTION students.bind_verified_actor(students.identifier, students.identifier) FROM PUBLIC;

CREATE FUNCTION students.record_sensitive_edit() RETURNS trigger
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
CREATE TRIGGER audit_student_edit AFTER UPDATE OR DELETE ON students.students
    FOR EACH ROW EXECUTE FUNCTION students.record_sensitive_edit();
CREATE TRIGGER audit_module_edit AFTER UPDATE OR DELETE ON students.modules
    FOR EACH ROW EXECUTE FUNCTION students.record_sensitive_edit();
CREATE TRIGGER audit_enrollment_edit AFTER UPDATE OR DELETE ON students.enrollments
    FOR EACH ROW EXECUTE FUNCTION students.record_sensitive_edit();
CREATE TRIGGER audit_reference_edit AFTER UPDATE OR DELETE ON students.reference_objects
    FOR EACH ROW EXECUTE FUNCTION students.record_sensitive_edit();

CREATE FUNCTION students.reject_audit_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Audit history is append-only' USING ERRCODE = '23514';
END;
$$;
CREATE TRIGGER immutable_audit BEFORE UPDATE OR DELETE ON students.sensitive_audit
    FOR EACH ROW EXECUTE FUNCTION students.reject_audit_change();
REVOKE ALL ON students.sensitive_audit FROM PUBLIC;
