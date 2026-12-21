-- S01-09, attendance ownership only. Independent of the students database.
BEGIN;
CREATE SCHEMA attendance;
REVOKE ALL ON SCHEMA attendance FROM PUBLIC;
CREATE DOMAIN attendance.identifier AS varchar(64)
    CHECK (VALUE COLLATE "C" ~ '^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$');
CREATE DOMAIN attendance.label AS varchar(200)
    CHECK (VALUE ~ '[^[:space:]]');

-- Verified REST copy owned by attendance: external IDs deliberately have no FK
-- to students. The receiving service must authenticate and verify the copy.
CREATE TABLE attendance.roster_snapshots (
    snapshot_id attendance.identifier PRIMARY KEY,
    module_id attendance.identifier NOT NULL,
    roster_version integer NOT NULL CHECK (roster_version > 0),
    source_id attendance.identifier NOT NULL,
    captured_at timestamptz NOT NULL,
    copied_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    copied_by attendance.identifier NOT NULL,
    correlation_id attendance.identifier NOT NULL,
    row_count integer NOT NULL CHECK (row_count BETWEEN 1 AND 1000),
    UNIQUE (module_id, roster_version)
);
CREATE TABLE attendance.roster_rows (
    snapshot_id attendance.identifier NOT NULL REFERENCES attendance.roster_snapshots,
    student_id attendance.identifier NOT NULL,
    roster_position integer NOT NULL CHECK (roster_position > 0),
    student_name attendance.label NOT NULL,
    PRIMARY KEY (snapshot_id, student_id),
    UNIQUE (snapshot_id, roster_position)
);
CREATE TABLE attendance.sessions (
    session_id attendance.identifier PRIMARY KEY,
    snapshot_id attendance.identifier NOT NULL REFERENCES attendance.roster_snapshots,
    revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
    current_result_id attendance.identifier,
    created_by attendance.identifier NOT NULL,
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    correlation_id attendance.identifier NOT NULL,
    UNIQUE (session_id, snapshot_id)
);
CREATE INDEX sessions_snapshot_idx ON attendance.sessions (snapshot_id);
CREATE TABLE attendance.photo_objects (
    photo_id attendance.identifier PRIMARY KEY,
    session_id attendance.identifier NOT NULL REFERENCES attendance.sessions,
    container attendance.identifier NOT NULL,
    object_id attendance.identifier NOT NULL,
    etag varchar(32) NOT NULL CHECK (etag ~ '^[a-f0-9]{32}$'),
    stored_at timestamptz NOT NULL,
    stored_by attendance.identifier NOT NULL,
    correlation_id attendance.identifier NOT NULL,
    UNIQUE (container, object_id)
);
CREATE INDEX photo_objects_session_idx ON attendance.photo_objects (session_id);
CREATE TABLE attendance.recognition_results (
    result_id attendance.identifier PRIMARY KEY,
    session_id attendance.identifier NOT NULL REFERENCES attendance.sessions,
    job_id attendance.identifier NOT NULL,
    event_id attendance.identifier UNIQUE,
    schema_version text NOT NULL CHECK (schema_version ~ '^1\.[0-9]+\.[0-9]+$'),
    outcome varchar(10) NOT NULL CHECK (outcome IN ('completed', 'incomplete', 'failed')),
    detection_count integer NOT NULL CHECK (detection_count BETWEEN 0 AND 1000),
    received_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    correlation_id attendance.identifier NOT NULL,
    CHECK (outcome <> 'failed' OR detection_count = 0),
    UNIQUE (session_id, result_id)
);
ALTER TABLE attendance.sessions ADD CONSTRAINT current_result_fk
    FOREIGN KEY (session_id, current_result_id)
    REFERENCES attendance.recognition_results (session_id, result_id);

CREATE TABLE attendance.proposals (
    session_id attendance.identifier NOT NULL,
    result_id attendance.identifier NOT NULL,
    snapshot_id attendance.identifier NOT NULL,
    student_id attendance.identifier NOT NULL,
    proposed_status char(1) CHECK (proposed_status = 'P'),
    PRIMARY KEY (result_id, student_id),
    FOREIGN KEY (session_id, result_id) REFERENCES attendance.recognition_results (session_id, result_id),
    FOREIGN KEY (session_id, snapshot_id) REFERENCES attendance.sessions (session_id, snapshot_id),
    FOREIGN KEY (snapshot_id, student_id) REFERENCES attendance.roster_rows
);
-- Only references to detections requiring review. Protected inference contents
-- stay with recognition; no face crops, candidate vectors or scores are copied.
CREATE TABLE attendance.review_flags (
    session_id attendance.identifier NOT NULL,
    result_id attendance.identifier NOT NULL,
    detection_id attendance.identifier NOT NULL,
    PRIMARY KEY (result_id, detection_id),
    FOREIGN KEY (session_id, result_id) REFERENCES attendance.recognition_results (session_id, result_id)
);
CREATE TABLE attendance.reviews (
    review_id attendance.identifier PRIMARY KEY,
    session_id attendance.identifier NOT NULL,
    result_id attendance.identifier NOT NULL,
    snapshot_id attendance.identifier NOT NULL,
    session_revision integer NOT NULL CHECK (session_revision > 0),
    reviewer_id attendance.identifier NOT NULL,
    reviewed_at timestamptz NOT NULL,
    reason attendance.label NOT NULL,
    no_faces_reason attendance.label,
    correlation_id attendance.identifier NOT NULL,
    FOREIGN KEY (session_id, result_id) REFERENCES attendance.recognition_results (session_id, result_id),
    FOREIGN KEY (session_id, snapshot_id) REFERENCES attendance.sessions (session_id, snapshot_id),
    UNIQUE (session_id, session_revision),
    UNIQUE (session_id, result_id, review_id),
    UNIQUE (review_id, snapshot_id)
);
CREATE TABLE attendance.review_decisions (
    review_id attendance.identifier NOT NULL,
    snapshot_id attendance.identifier NOT NULL,
    student_id attendance.identifier NOT NULL,
    status char(1) NOT NULL CHECK (status IN ('P', 'A')),
    reason attendance.label NOT NULL,
    PRIMARY KEY (review_id, student_id),
    FOREIGN KEY (review_id, snapshot_id) REFERENCES attendance.reviews (review_id, snapshot_id),
    FOREIGN KEY (snapshot_id, student_id) REFERENCES attendance.roster_rows
);
CREATE INDEX reviews_result_idx ON attendance.reviews (result_id);
CREATE TABLE attendance.review_resolutions (
    review_id attendance.identifier NOT NULL,
    session_id attendance.identifier NOT NULL,
    result_id attendance.identifier NOT NULL,
    snapshot_id attendance.identifier NOT NULL,
    detection_id attendance.identifier NOT NULL,
    student_id attendance.identifier,
    reason attendance.label NOT NULL,
    PRIMARY KEY (review_id, detection_id),
    FOREIGN KEY (session_id, result_id, review_id)
        REFERENCES attendance.reviews (session_id, result_id, review_id),
    FOREIGN KEY (review_id, snapshot_id) REFERENCES attendance.reviews (review_id, snapshot_id),
    FOREIGN KEY (result_id, detection_id) REFERENCES attendance.review_flags,
    FOREIGN KEY (snapshot_id, student_id) REFERENCES attendance.roster_rows
);
CREATE TABLE attendance.finalizations (
    finalization_id attendance.identifier PRIMARY KEY,
    session_id attendance.identifier NOT NULL UNIQUE,
    result_id attendance.identifier NOT NULL,
    review_id attendance.identifier NOT NULL UNIQUE,
    finalized_by attendance.identifier NOT NULL,
    finalized_at timestamptz NOT NULL,
    reason attendance.label NOT NULL,
    correlation_id attendance.identifier NOT NULL,
    export_version integer NOT NULL DEFAULT 1 CHECK (export_version = 1),
    FOREIGN KEY (session_id, result_id, review_id)
        REFERENCES attendance.reviews (session_id, result_id, review_id)
);

CREATE FUNCTION attendance.reject_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Evidence is immutable; append a new revision before finalization'
        USING ERRCODE = '23514';
END;
$$;
CREATE TRIGGER immutable_snapshot BEFORE UPDATE OR DELETE ON attendance.roster_snapshots
    FOR EACH ROW EXECUTE FUNCTION attendance.reject_change();
CREATE TRIGGER immutable_roster_row BEFORE UPDATE OR DELETE ON attendance.roster_rows
    FOR EACH ROW EXECUTE FUNCTION attendance.reject_change();
CREATE FUNCTION attendance.check_roster_position() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE size integer;
BEGIN
    SELECT row_count INTO size FROM attendance.roster_snapshots
        WHERE snapshot_id = NEW.snapshot_id FOR UPDATE;
    IF NEW.roster_position > size THEN
        RAISE EXCEPTION 'Roster position exceeds declared size' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER roster_position_bound BEFORE INSERT ON attendance.roster_rows
    FOR EACH ROW EXECUTE FUNCTION attendance.check_roster_position();
CREATE FUNCTION attendance.check_complete_roster() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT count(*) FROM attendance.roster_rows WHERE snapshot_id = NEW.snapshot_id)
        <> NEW.row_count THEN
        RAISE EXCEPTION 'Incomplete copied roster' USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER complete_roster AFTER INSERT ON attendance.roster_snapshots
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    EXECUTE FUNCTION attendance.check_complete_roster();

-- All attendance writes take the same parent lock. Flag inserts, reviews and
-- finalization also write that row to invalidate older REPEATABLE READ snapshots.
-- No security-definer or remote writes.
CREATE FUNCTION attendance.guard_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE sid attendance.identifier;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        RAISE EXCEPTION 'Evidence is append-only' USING ERRCODE = '23514';
    END IF;
    IF TG_TABLE_NAME = 'review_decisions' THEN
        SELECT session_id INTO sid FROM attendance.reviews WHERE review_id = NEW.review_id;
    ELSE
        sid := NEW.session_id;
    END IF;
    PERFORM 1 FROM attendance.sessions WHERE session_id = sid FOR UPDATE;
    IF EXISTS (SELECT 1 FROM attendance.finalizations WHERE session_id = sid) THEN
        RAISE EXCEPTION 'Session is finalized' USING ERRCODE = '23514';
    END IF;
    IF TG_TABLE_NAME IN ('proposals', 'review_flags') THEN
        IF EXISTS (SELECT 1 FROM attendance.reviews WHERE result_id = NEW.result_id) THEN
            RAISE EXCEPTION 'Reviewed reconciliation is immutable' USING ERRCODE = '23514';
        END IF;
    END IF;
    IF TG_TABLE_NAME IN ('review_flags', 'reviews') THEN
        -- A lock alone lets a stale snapshot miss the competing child row.
        -- Write a new parent version without advancing the business revision.
        UPDATE attendance.sessions SET revision = revision WHERE session_id = sid;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER guard_photo BEFORE INSERT OR UPDATE OR DELETE ON attendance.photo_objects
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_evidence();
CREATE TRIGGER guard_result BEFORE INSERT OR UPDATE OR DELETE ON attendance.recognition_results
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_evidence();
CREATE TRIGGER guard_proposal BEFORE INSERT OR UPDATE OR DELETE ON attendance.proposals
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_evidence();
CREATE TRIGGER guard_flag BEFORE INSERT OR UPDATE OR DELETE ON attendance.review_flags
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_evidence();
CREATE TRIGGER guard_review BEFORE INSERT OR UPDATE OR DELETE ON attendance.reviews
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_evidence();
CREATE TRIGGER guard_decision BEFORE INSERT OR UPDATE OR DELETE ON attendance.review_decisions
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_evidence();
CREATE TRIGGER guard_resolution BEFORE INSERT OR UPDATE OR DELETE ON attendance.review_resolutions
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_evidence();
CREATE TRIGGER immutable_finalization BEFORE UPDATE OR DELETE ON attendance.finalizations
    FOR EACH ROW EXECUTE FUNCTION attendance.reject_change();

CREATE FUNCTION attendance.guard_session() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' OR EXISTS (
        SELECT 1 FROM attendance.finalizations WHERE session_id = OLD.session_id
    ) THEN
        RAISE EXCEPTION 'Session cannot be removed or changed after finalization' USING ERRCODE = '23514';
    END IF;
    -- A value-preserving UPDATE still creates a PostgreSQL row version. Permit
    -- that concurrency fence before finalization, without changing the business
    -- revision (which must continue to match the human review).
    IF NEW IS NOT DISTINCT FROM OLD THEN
        RETURN NEW;
    END IF;
    IF (NEW.session_id, NEW.snapshot_id, NEW.created_by, NEW.created_at, NEW.correlation_id)
        IS DISTINCT FROM (OLD.session_id, OLD.snapshot_id, OLD.created_by, OLD.created_at, OLD.correlation_id)
        OR NEW.revision <= OLD.revision THEN
        RAISE EXCEPTION 'Fixed session binding or non-increasing revision' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER fixed_session BEFORE UPDATE OR DELETE ON attendance.sessions
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_session();

CREATE FUNCTION attendance.assert_review(rid attendance.identifier) RETURNS void LANGUAGE plpgsql AS $$
DECLARE r attendance.reviews; s attendance.sessions; result attendance.recognition_results; size integer;
BEGIN
    SELECT * INTO STRICT r FROM attendance.reviews WHERE review_id = rid;
    SELECT * INTO STRICT s FROM attendance.sessions WHERE session_id = r.session_id FOR UPDATE;
    SELECT * INTO STRICT result FROM attendance.recognition_results WHERE result_id = r.result_id;
    SELECT row_count INTO size FROM attendance.roster_snapshots WHERE snapshot_id = r.snapshot_id;
    IF s.current_result_id IS DISTINCT FROM r.result_id OR s.revision <> r.session_revision
        OR result.outcome <> 'completed' OR r.reviewed_at < result.received_at
        OR r.reviewed_at < s.created_at THEN
        RAISE EXCEPTION 'Stale review, incomplete result or invalid chronology' USING ERRCODE = '23514';
    END IF;
    IF result.detection_count = 0 AND r.no_faces_reason IS NULL THEN
        RAISE EXCEPTION 'No faces requires explicit manual verification' USING ERRCODE = '23514';
    END IF;
    IF (SELECT count(*) FROM attendance.review_decisions WHERE review_id = rid) <> size
        OR (SELECT count(*) FROM attendance.proposals WHERE result_id = r.result_id) <> size
        OR (SELECT count(*) FROM attendance.review_flags WHERE result_id = r.result_id) > result.detection_count
        OR (SELECT count(*) FROM attendance.review_resolutions WHERE review_id = rid)
            <> (SELECT count(*) FROM attendance.review_flags WHERE result_id = r.result_id) THEN
        RAISE EXCEPTION 'Incomplete roster decisions or unresolved flags' USING ERRCODE = '23514';
    END IF;
END;
$$;
CREATE FUNCTION attendance.check_review() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM attendance.assert_review(NEW.review_id);
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER complete_review AFTER INSERT ON attendance.reviews
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION attendance.check_review();

CREATE FUNCTION attendance.check_finalization() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM 1 FROM attendance.sessions WHERE session_id = NEW.session_id FOR UPDATE;
    -- FK is checked after this trigger; avoid a misleading no_data_found error.
    IF NOT EXISTS (SELECT 1 FROM attendance.reviews WHERE review_id = NEW.review_id
        AND session_id = NEW.session_id AND result_id = NEW.result_id) THEN
        RAISE EXCEPTION 'Finalization requires a matching human review' USING ERRCODE = '23503';
    END IF;
    PERFORM attendance.assert_review(NEW.review_id);
    IF NEW.finalized_at < (SELECT reviewed_at FROM attendance.reviews WHERE review_id = NEW.review_id) THEN
        RAISE EXCEPTION 'Finalization predates review' USING ERRCODE = '23514';
    END IF;
    -- SELECT FOR UPDATE alone does not invalidate an older RR snapshot. A real
    -- UPDATE makes a later lock from that snapshot fail with SQLSTATE 40001.
    -- This write and the finalization INSERT commit or roll back together. Keep
    -- duplicate finalizations governed by the existing UNIQUE constraints.
    IF NOT EXISTS (SELECT 1 FROM attendance.finalizations WHERE session_id = NEW.session_id) THEN
        UPDATE attendance.sessions SET revision = revision WHERE session_id = NEW.session_id;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER reviewed_finalization BEFORE INSERT ON attendance.finalizations
    FOR EACH ROW EXECUTE FUNCTION attendance.check_finalization();

-- No second copy of final decisions: the immutable chosen review is the source.
CREATE VIEW attendance.final_decisions AS
SELECT f.finalization_id, f.session_id, f.review_id, r.snapshot_id,
       r.student_id, roster.student_name, roster.roster_position, r.status,
       r.reason, f.finalized_by, f.finalized_at, f.correlation_id
FROM attendance.finalizations f
JOIN attendance.review_decisions r ON r.review_id = f.review_id
JOIN attendance.roster_rows roster ON (roster.snapshot_id, roster.student_id) = (r.snapshot_id, r.student_id);

CREATE VIEW attendance.decision_audit AS
SELECT r.session_id, r.result_id, r.review_id, r.snapshot_id, d.student_id,
       'attendance_decision_reviewed'::text AS action,
       r.reviewer_id AS actor_id, r.reviewed_at AS occurred_at, r.correlation_id,
       lag(d.status) OVER (PARTITION BY r.session_id, d.student_id ORDER BY r.session_revision) AS previous_decision,
       p.proposed_status, d.status AS decided_status, d.reason
FROM attendance.reviews r
JOIN attendance.review_decisions d ON d.review_id = r.review_id
JOIN attendance.proposals p ON (p.result_id, p.student_id) = (r.result_id, d.student_id);

CREATE VIEW attendance.session_states AS
SELECT s.session_id, s.snapshot_id, s.revision,
       CASE WHEN EXISTS (SELECT 1 FROM attendance.finalizations f WHERE f.session_id = s.session_id)
            THEN 'finalized'
            WHEN EXISTS (SELECT 1 FROM attendance.reviews r WHERE r.session_id = s.session_id
                AND r.result_id = s.current_result_id AND r.session_revision = s.revision) THEN 'reviewed'
            WHEN s.current_result_id IS NOT NULL THEN 'review_required' ELSE 'draft' END AS state
FROM attendance.sessions s;
COMMIT;
