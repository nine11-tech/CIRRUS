-- S03-07. Additive, owner-local synthetic retention ledger; runner owns transaction.
CREATE TABLE attendance.retention_jobs (
    job_id attendance.identifier PRIMARY KEY,
    resource_id attendance.identifier NOT NULL UNIQUE,
    resource_scope attendance.identifier NOT NULL,
    project_id attendance.identifier NOT NULL,
    container attendance.identifier NOT NULL,
    object_id attendance.identifier NOT NULL CHECK (object_id LIKE 'synthetic-%'),
    etag varchar(32) NOT NULL CHECK (etag ~ '^[a-f0-9]{32}$'),
    policy_id varchar(12) NOT NULL DEFAULT 'synthetic-v1' CHECK (policy_id = 'synthetic-v1'),
    retention_seconds integer NOT NULL CHECK (retention_seconds > 0),
    expiry_mode varchar(5) NOT NULL CHECK (expiry_mode IN ('at', 'after')),
    created_at timestamptz NOT NULL,
    planned_expiry timestamptz NOT NULL,
    verified_expiry timestamptz,
    last_attempt_at timestamptz,
    completed_at timestamptz,
    UNIQUE (container, object_id),
    CHECK (isfinite(created_at) AND isfinite(planned_expiry)),
    CHECK (planned_expiry >= created_at + retention_seconds * interval '1 second'),
    CHECK (extract(epoch FROM planned_expiry) <= 9999999999),
    CHECK (verified_expiry IS NULL OR (isfinite(verified_expiry) AND verified_expiry >= planned_expiry
        AND extract(epoch FROM verified_expiry) <= 9999999999)),
    CHECK (completed_at IS NULL OR (isfinite(completed_at)
        AND completed_at >= COALESCE(verified_expiry, planned_expiry)))
);
-- No FK to removable metadata: scope and tombstones must survive its deletion.
CREATE INDEX retention_pending_idx ON attendance.retention_jobs
    (project_id, container, last_attempt_at NULLS FIRST, planned_expiry) WHERE completed_at IS NULL;

CREATE TABLE attendance.retention_audit (
    audit_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id attendance.identifier NOT NULL REFERENCES attendance.retention_jobs,
    attempt_id attendance.identifier NOT NULL,
    event varchar(32) NOT NULL CHECK (event IN (
        'intent_created', 'attempt_started', 'schedule_verified', 'schedule_verified_late',
        'not_due', 'metadata_missing', 'metadata_mismatch', 'object_present',
        'api_absence_observed', 'metadata_deleted', 'metadata_already_missing', 'already_completed',
        'swift_unavailable', 'object_mismatch', 'object_absent', 'expiry_mismatch', 'clock_skew', 'invalid_expiry')),
    actor_id attendance.identifier NOT NULL,
    correlation_id attendance.identifier NOT NULL,
    occurred_at timestamptz NOT NULL CHECK (isfinite(occurred_at)),
    database_role name NOT NULL DEFAULT session_user,
    transaction_id bigint NOT NULL DEFAULT txid_current(),
    UNIQUE (job_id, attempt_id, event)
);
CREATE UNIQUE INDEX retention_attempt_result_idx ON attendance.retention_audit (job_id, attempt_id)
    WHERE event <> 'attempt_started';
CREATE INDEX retention_audit_correlation_idx ON attendance.retention_audit (correlation_id, audit_id);

CREATE FUNCTION attendance.guard_retention_history() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND TG_TABLE_NAME = 'retention_jobs' THEN
        IF (to_jsonb(NEW) - ARRAY['verified_expiry','last_attempt_at','completed_at'])
            IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['verified_expiry','last_attempt_at','completed_at'])
            OR (OLD.verified_expiry IS NOT NULL AND NEW.verified_expiry IS DISTINCT FROM OLD.verified_expiry)
            OR (OLD.completed_at IS NOT NULL AND NEW.completed_at IS DISTINCT FROM OLD.completed_at) THEN
            RAISE EXCEPTION 'Retention intent is immutable' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'Retention evidence cannot be removed or rewritten' USING ERRCODE = '23514';
END;
$$;
CREATE TRIGGER retention_jobs_immutable BEFORE UPDATE OR DELETE ON attendance.retention_jobs
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_retention_history();
CREATE TRIGGER retention_jobs_no_truncate BEFORE TRUNCATE ON attendance.retention_jobs
    FOR EACH STATEMENT EXECUTE FUNCTION attendance.guard_retention_history();
CREATE TRIGGER retention_audit_immutable BEFORE UPDATE OR DELETE ON attendance.retention_audit
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_retention_history();
CREATE TRIGGER retention_audit_no_truncate BEFORE TRUNCATE ON attendance.retention_audit
    FOR EACH STATEMENT EXECUTE FUNCTION attendance.guard_retention_history();

-- A registered metadata identity cannot be retargeted or resurrected.
CREATE FUNCTION attendance.guard_retained_identity() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF EXISTS (SELECT 1 FROM attendance.retention_jobs WHERE resource_id = NEW.photo_id
            OR (container, object_id) = (NEW.container, NEW.object_id)) THEN
            RAISE EXCEPTION 'Retained object identity cannot be reused' USING ERRCODE = '23514';
        END IF;
    ELSIF (NEW.photo_id, NEW.session_id, NEW.container, NEW.object_id, NEW.etag)
        IS DISTINCT FROM (OLD.photo_id, OLD.session_id, OLD.container, OLD.object_id, OLD.etag)
        AND EXISTS (SELECT 1 FROM attendance.retention_jobs WHERE resource_id = OLD.photo_id) THEN
        RAISE EXCEPTION 'Retained object identity cannot be changed' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER retained_identity BEFORE INSERT OR UPDATE ON attendance.photo_objects
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_retained_identity();
REVOKE ALL ON attendance.retention_jobs, attendance.retention_audit FROM PUBLIC;

-- Preserve the original append-only photo insert/update behavior. Only removal
-- of an expired synthetic reference with transaction-local absence proof changes.
DROP TRIGGER guard_photo ON attendance.photo_objects;
CREATE TRIGGER guard_photo BEFORE INSERT OR UPDATE ON attendance.photo_objects
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_evidence();
CREATE FUNCTION attendance.guard_expired_photo_delete() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM attendance.retention_jobs job
        JOIN attendance.retention_audit audit USING (job_id)
        WHERE job.resource_id = OLD.photo_id AND job.resource_scope = OLD.session_id
            AND (job.container, job.object_id, job.etag) = (OLD.container, OLD.object_id, OLD.etag)
            AND job.completed_at IS NULL
            AND audit.event = 'api_absence_observed' AND audit.transaction_id = txid_current()
            AND audit.database_role = session_user
            AND audit.occurred_at >= COALESCE(job.verified_expiry, job.planned_expiry)
    ) THEN
        RAISE EXCEPTION 'Photo metadata deletion requires expired synthetic retention and absence proof'
            USING ERRCODE = '23514';
    END IF;
    RETURN OLD;
END;
$$;
CREATE TRIGGER guard_photo_delete BEFORE DELETE ON attendance.photo_objects
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_expired_photo_delete();

-- Upload receipts and pending/published outbox records outlive photo metadata.
-- The uploader may only complete or expire a reserved receipt.
CREATE FUNCTION attendance.guard_photo_upload_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND
        (to_jsonb(NEW) - ARRAY['state','stored_at']) = (to_jsonb(OLD) - ARRAY['state','stored_at'])
        AND OLD.state = 'reserved' AND NEW.state IN ('stored', 'expired') THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'Upload receipt cannot be rewritten or removed' USING ERRCODE = '23514';
END;
$$;
CREATE TRIGGER guard_photo_upload_receipt BEFORE UPDATE OR DELETE ON attendance.photo_upload_requests
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_photo_upload_receipt();
CREATE TRIGGER guard_photo_upload_receipt_truncate BEFORE TRUNCATE ON attendance.photo_upload_requests
    FOR EACH STATEMENT EXECUTE FUNCTION attendance.guard_photo_upload_receipt();

CREATE FUNCTION attendance.guard_photo_outbox_evidence() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND
        (to_jsonb(NEW) - 'published_at') = (to_jsonb(OLD) - 'published_at')
        AND OLD.published_at IS NULL AND NEW.published_at IS NOT NULL THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'Photo outbox evidence cannot be rewritten or removed' USING ERRCODE = '23514';
END;
$$;
CREATE TRIGGER guard_photo_outbox_evidence BEFORE UPDATE OR DELETE ON attendance.outbox
    FOR EACH ROW EXECUTE FUNCTION attendance.guard_photo_outbox_evidence();
CREATE TRIGGER guard_photo_outbox_truncate BEFORE TRUNCATE ON attendance.outbox
    FOR EACH STATEMENT EXECUTE FUNCTION attendance.guard_photo_outbox_evidence();
