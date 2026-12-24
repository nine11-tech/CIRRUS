-- Notifications owns these tables (services/notifications/notifications/store.py). The same
-- tables, keys and checks as the SQLite adapter's SCHEMA, so a duplicate is refused by the
-- database here too. Only IDs, times and the encoded contract events are stored: no
-- notification text (rendered on read, S03-15), no photo, embedding or recognition field.
-- Times are the services' ISO-8601 UTC strings, kept as text so both adapters store and
-- compare the same bytes.
CREATE SCHEMA IF NOT EXISTS notifications;

CREATE TABLE notifications.receipts (
    consumer         text NOT NULL,
    event_id         text NOT NULL,
    content_hash     text NOT NULL,
    notification_id  text NOT NULL,
    received_at      text NOT NULL,
    PRIMARY KEY (consumer, event_id)
);

CREATE TABLE notifications.requests (
    notification_id  text PRIMARY KEY,
    finalization_id  text NOT NULL,
    recipient_id     text NOT NULL,
    channel          text NOT NULL CHECK (channel = 'in_app'),
    session_id       text NOT NULL,
    module_id        text NOT NULL,
    correlation_id   text NOT NULL,
    finalized_at     text,
    status           text NOT NULL CHECK (status IN ('queued', 'sent', 'failed')),
    created_at       text NOT NULL,
    UNIQUE (finalization_id, recipient_id, channel)
);

CREATE TABLE notifications.inbox (
    notification_id  text PRIMARY KEY REFERENCES notifications.requests (notification_id),
    recipient_id     text NOT NULL,
    session_id       text NOT NULL,
    module_id        text NOT NULL,
    finalization_id  text NOT NULL,
    created_at       text NOT NULL
);
CREATE INDEX inbox_recipient ON notifications.inbox (recipient_id, created_at, notification_id);

-- rowid: insertion order, as SQLite's implicit rowid, so `ORDER BY rowid` publishes in the
-- order dispatch wrote the rows on both adapters.
CREATE TABLE notifications.outbox (
    rowid         bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    event_id      text PRIMARY KEY,
    topic         text NOT NULL,
    record_key    bytea NOT NULL,
    value         bytea NOT NULL,
    published_at  text
);
CREATE INDEX outbox_unpublished ON notifications.outbox (rowid) WHERE published_at IS NULL;

CREATE TABLE notifications.quarantine (
    consumer         text NOT NULL,
    event_id         text NOT NULL,
    content_hash     text NOT NULL,
    source_topic     text NOT NULL,
    source_partition integer NOT NULL,
    source_offset    bigint NOT NULL,
    reason           text NOT NULL CHECK (reason IN ('content_changed', 'binding_mismatch')),
    received_at      text NOT NULL,
    PRIMARY KEY (source_topic, source_partition, source_offset)
);

CREATE TABLE notifications.dead_letters (
    source_topic     text NOT NULL,
    source_partition integer NOT NULL,
    source_offset    bigint NOT NULL,
    consumer         text NOT NULL,
    failure_code     text NOT NULL,
    dlq_topic        text NOT NULL,
    value            bytea NOT NULL,
    recorded_at      text NOT NULL,
    sent_at          text,
    PRIMARY KEY (source_topic, source_partition, source_offset)
);
