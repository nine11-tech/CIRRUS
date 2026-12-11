-- S02-19 attendance upload idempotency and durable photo.stored publication.
-- Image bytes remain in private Swift; only scoped references and digests persist here.
ALTER TABLE attendance.roster_snapshots
    ADD CONSTRAINT roster_snapshot_binding_unique
    UNIQUE (snapshot_id, module_id, roster_version);

CREATE TABLE attendance.photo_upload_requests (
    requester_id attendance.identifier NOT NULL,
    session_id attendance.identifier NOT NULL REFERENCES attendance.sessions,
    idempotency_key attendance.identifier NOT NULL,
    request_digest varchar(64) NOT NULL CHECK (request_digest ~ '^[a-f0-9]{64}$'),
    expected_etag varchar(32) NOT NULL CHECK (expected_etag ~ '^[a-f0-9]{32}$'),
    photo_id attendance.identifier NOT NULL UNIQUE,
    container attendance.identifier NOT NULL,
    object_id attendance.identifier NOT NULL,
    module_id attendance.identifier NOT NULL,
    snapshot_id attendance.identifier NOT NULL,
    roster_version integer NOT NULL CHECK (roster_version > 0),
    content_type text NOT NULL CHECK (content_type IN ('image/jpeg', 'image/png')),
    correlation_id attendance.identifier NOT NULL,
    retention_seconds integer NOT NULL CHECK (retention_seconds > 0),
    delete_at bigint NOT NULL CHECK (delete_at > 0),
    state text NOT NULL DEFAULT 'reserved' CHECK (state IN ('reserved', 'stored', 'expired')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    stored_at timestamptz,
    UNIQUE (container, object_id),
    UNIQUE (requester_id, session_id, idempotency_key),
    FOREIGN KEY (session_id, snapshot_id)
        REFERENCES attendance.sessions (session_id, snapshot_id),
    FOREIGN KEY (snapshot_id, module_id, roster_version)
        REFERENCES attendance.roster_snapshots (snapshot_id, module_id, roster_version),
    CHECK ((state IN ('reserved', 'expired') AND stored_at IS NULL)
        OR (state = 'stored' AND stored_at IS NOT NULL))
);
CREATE INDEX attendance_photo_pending_idx ON attendance.photo_upload_requests (session_id)
    WHERE state = 'reserved';

CREATE TABLE attendance.outbox (
    event_id attendance.identifier PRIMARY KEY,
    photo_id attendance.identifier NOT NULL UNIQUE REFERENCES attendance.photo_upload_requests(photo_id),
    occurred_at varchar(40) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    published_at timestamptz
);
CREATE INDEX attendance_outbox_pending_idx ON attendance.outbox (created_at, event_id)
    WHERE published_at IS NULL;

CREATE FUNCTION attendance.reject_finalization_with_pending_upload() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM 1 FROM attendance.sessions WHERE session_id = NEW.session_id FOR UPDATE;
    IF EXISTS (SELECT 1 FROM attendance.photo_upload_requests
               WHERE session_id = NEW.session_id AND state = 'reserved'
                 AND delete_at > extract(epoch FROM clock_timestamp())::bigint) THEN
        RAISE EXCEPTION 'Photo upload reconciliation is pending' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER prevent_pending_photo_upload_finalization
    BEFORE INSERT ON attendance.finalizations
    FOR EACH ROW EXECUTE FUNCTION attendance.reject_finalization_with_pending_upload();
