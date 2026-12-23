-- S03-01. Additive runtime state; published S01-09 evidence stays unchanged.
-- Existing photos have no reliable selection history. Leave them unbound until a new upload.
ALTER TABLE attendance.photo_objects ADD CONSTRAINT photo_session_binding_unique UNIQUE (session_id, photo_id);
CREATE TABLE attendance.selected_photos (
    session_id attendance.identifier PRIMARY KEY REFERENCES attendance.sessions,
    photo_id attendance.identifier NOT NULL,
    FOREIGN KEY (session_id, photo_id) REFERENCES attendance.photo_objects (session_id, photo_id)
        ON DELETE CASCADE
);
CREATE TABLE attendance.mutation_receipts (
    subject_id attendance.identifier NOT NULL,
    operation attendance.identifier NOT NULL,
    resource attendance.identifier NOT NULL,
    idempotency_key attendance.identifier NOT NULL,
    request_digest char(64) NOT NULL,
    result_value attendance.identifier NOT NULL,
    response_revision integer NOT NULL CHECK (response_revision > 0),
    response_state varchar(20) NOT NULL CHECK (response_state IN ('draft','review_required','reviewed','finalized')),
    response_status integer NOT NULL CHECK (response_status IN (200,201)),
    PRIMARY KEY (subject_id, operation, resource, idempotency_key)
);
CREATE TABLE attendance.result_receipts (
    result_id attendance.identifier PRIMARY KEY REFERENCES attendance.recognition_results,
    request_digest char(64) NOT NULL
);
CREATE TABLE attendance.review_drafts (
    review_id attendance.identifier PRIMARY KEY,
    session_id attendance.identifier NOT NULL REFERENCES attendance.sessions,
    result_id attendance.identifier NOT NULL,
    snapshot_id attendance.identifier NOT NULL,
    session_revision integer NOT NULL CHECK (session_revision > 0),
    reviewer_id attendance.identifier NOT NULL,
    saved_at timestamptz NOT NULL,
    reason attendance.label NOT NULL,
    no_faces_reason attendance.label,
    correlation_id attendance.identifier NOT NULL,
    created_transaction bigint NOT NULL DEFAULT txid_current(),
    UNIQUE (session_id, session_revision),
    UNIQUE (review_id,session_id,result_id,snapshot_id),
    FOREIGN KEY (session_id,result_id) REFERENCES attendance.recognition_results (session_id,result_id),
    FOREIGN KEY (session_id,snapshot_id) REFERENCES attendance.sessions (session_id,snapshot_id)
);
CREATE TRIGGER guard_draft BEFORE INSERT OR UPDATE OR DELETE ON attendance.review_drafts
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_evidence();
CREATE TABLE attendance.draft_decisions (
    review_id attendance.identifier NOT NULL,
    session_id attendance.identifier NOT NULL,
    result_id attendance.identifier NOT NULL,
    snapshot_id attendance.identifier NOT NULL,
    student_id attendance.identifier NOT NULL,
    entry_position integer NOT NULL CHECK (entry_position > 0),
    status char(1) NOT NULL CHECK (status IN ('P','A')),
    reason attendance.label NOT NULL,
    PRIMARY KEY (review_id,student_id),
    UNIQUE (review_id,entry_position),
    FOREIGN KEY (review_id,session_id,result_id,snapshot_id)
        REFERENCES attendance.review_drafts (review_id,session_id,result_id,snapshot_id),
    FOREIGN KEY (snapshot_id,student_id) REFERENCES attendance.roster_rows
);
CREATE TABLE attendance.draft_resolutions (
    review_id attendance.identifier NOT NULL,
    session_id attendance.identifier NOT NULL,
    result_id attendance.identifier NOT NULL,
    snapshot_id attendance.identifier NOT NULL,
    detection_id attendance.identifier NOT NULL,
    entry_position integer NOT NULL CHECK (entry_position > 0),
    student_id attendance.identifier,
    reason attendance.label NOT NULL,
    PRIMARY KEY (review_id,detection_id),
    UNIQUE (review_id,entry_position),
    FOREIGN KEY (review_id,session_id,result_id,snapshot_id)
        REFERENCES attendance.review_drafts (review_id,session_id,result_id,snapshot_id),
    FOREIGN KEY (result_id,detection_id) REFERENCES attendance.review_flags,
    FOREIGN KEY (snapshot_id,student_id) REFERENCES attendance.roster_rows
);
CREATE FUNCTION attendance.guard_draft_rows() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'Draft evidence is immutable' USING ERRCODE = '23514';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM attendance.review_drafts WHERE review_id=NEW.review_id
        AND created_transaction=txid_current()) THEN
        RAISE EXCEPTION 'Draft rows must be appended with their header' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER immutable_draft_decisions BEFORE INSERT OR UPDATE OR DELETE ON attendance.draft_decisions
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_draft_rows();
CREATE TRIGGER immutable_draft_resolutions BEFORE INSERT OR UPDATE OR DELETE ON attendance.draft_resolutions
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_draft_rows();
CREATE TABLE attendance.audit_log (
    audit_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    session_id attendance.identifier NOT NULL REFERENCES attendance.sessions,
    actor_id attendance.identifier NOT NULL,
    correlation_id attendance.identifier NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    action attendance.identifier NOT NULL,
    before_revision integer,
    after_revision integer,
    before_state attendance.identifier,
    after_state attendance.identifier,
    before_review_id attendance.identifier,
    after_review_id attendance.identifier,
    before_result_id attendance.identifier,
    after_result_id attendance.identifier,
    finalization_id attendance.identifier REFERENCES attendance.finalizations,
    reason attendance.label NOT NULL
);
CREATE TABLE attendance.finalization_outbox (
    event_id attendance.identifier PRIMARY KEY,
    session_id attendance.identifier NOT NULL UNIQUE REFERENCES attendance.finalizations (session_id),
    schema_version varchar(5) NOT NULL DEFAULT '1.0.0' CHECK (schema_version='1.0.0'),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    delivered_at timestamptz
);
CREATE FUNCTION attendance.guard_outbox() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'Outbox evidence cannot be deleted' USING ERRCODE = '23514';
    END IF;
    IF (NEW.event_id, NEW.session_id, NEW.schema_version) IS DISTINCT FROM (OLD.event_id, OLD.session_id, OLD.schema_version) THEN
        RAISE EXCEPTION 'Outbox event is immutable' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER fixed_outbox BEFORE UPDATE OR DELETE ON attendance.finalization_outbox
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_outbox();
CREATE TRIGGER immutable_audit BEFORE UPDATE OR DELETE ON attendance.audit_log
    FOR EACH ROW EXECUTE FUNCTION attendance.reject_change();
CREATE TRIGGER immutable_result_receipt BEFORE UPDATE OR DELETE ON attendance.result_receipts
    FOR EACH ROW EXECUTE FUNCTION attendance.reject_change();
CREATE TRIGGER immutable_mutation_receipt BEFORE UPDATE OR DELETE ON attendance.mutation_receipts
    FOR EACH ROW EXECUTE FUNCTION attendance.reject_change();
CREATE INDEX finalization_outbox_pending ON attendance.finalization_outbox (available_at, event_id)
    WHERE delivered_at IS NULL;
-- Protect S03-01 and earlier evidence without changing the photo uploader's tables.
DO $$
DECLARE item record;
BEGIN
    FOR item IN SELECT tablename FROM pg_tables WHERE schemaname = 'attendance'
        AND tablename NOT IN ('photo_upload_requests', 'photo_objects', 'outbox') LOOP
        EXECUTE format('CREATE TRIGGER reject_truncate BEFORE TRUNCATE ON attendance.%I '
            'FOR EACH STATEMENT EXECUTE FUNCTION attendance.reject_change()', item.tablename);
    END LOOP;
END;
$$;
