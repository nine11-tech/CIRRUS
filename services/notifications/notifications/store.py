"""S02-13 notifications storage: one SQLite database owned by the notifications service.

Every handler runs in ONE write transaction that records the receipt and the effect
together, so a crash leaves either both or neither. Three unique keys make duplicates
impossible rather than unlikely:

- receipts (consumer, event_id): the same event is handled once per consumer group;
- requests (finalization_id, recipient_id, channel): one request per finalized session,
  recipient and channel, even if attendance emits a second event for the same finalization;
- inbox (notification_id): one in-app notification per request.

SQLite is the MVP's local adapter. The service's PostgreSQL schema and role (S01-09
pattern) replace it when the service is deployed; the constraints stay the same.
"""
from contextlib import contextmanager
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS receipts (
    consumer      TEXT NOT NULL,
    event_id      TEXT NOT NULL,
    content_hash     TEXT NOT NULL,
    notification_id  TEXT NOT NULL,
    received_at      TEXT NOT NULL,
    PRIMARY KEY (consumer, event_id)
);
CREATE TABLE IF NOT EXISTS requests (
    notification_id  TEXT PRIMARY KEY,
    finalization_id  TEXT NOT NULL,
    recipient_id     TEXT NOT NULL,
    channel          TEXT NOT NULL CHECK (channel = 'in_app'),
    session_id       TEXT NOT NULL,
    module_id        TEXT NOT NULL,
    correlation_id   TEXT NOT NULL,
    status           TEXT NOT NULL CHECK (status IN ('queued', 'sent', 'failed')),
    created_at       TEXT NOT NULL,
    UNIQUE (finalization_id, recipient_id, channel)
);
CREATE TABLE IF NOT EXISTS inbox (
    notification_id  TEXT PRIMARY KEY REFERENCES requests (notification_id),
    recipient_id     TEXT NOT NULL,
    session_id       TEXT NOT NULL,
    module_id        TEXT NOT NULL,
    finalization_id  TEXT NOT NULL,
    created_at       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
    event_id      TEXT PRIMARY KEY,
    topic         TEXT NOT NULL,
    record_key    BLOB NOT NULL,
    value         BLOB NOT NULL,
    published_at  TEXT
);
CREATE TABLE IF NOT EXISTS quarantine (
    consumer         TEXT NOT NULL,
    event_id         TEXT NOT NULL,
    content_hash     TEXT NOT NULL,
    source_topic     TEXT NOT NULL,
    source_partition INTEGER NOT NULL,
    source_offset    INTEGER NOT NULL,
    reason           TEXT NOT NULL CHECK (reason IN ('content_changed', 'binding_mismatch')),
    received_at      TEXT NOT NULL,
    PRIMARY KEY (source_topic, source_partition, source_offset)
);
"""


def connect(path):
    """Open (and create) the database. `isolation_level=None`: transactions are explicit."""
    conn = sqlite3.connect(path, isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    conn.execute('PRAGMA journal_mode = WAL')
    conn.executescript(SCHEMA)
    migrate(conn)
    return conn


def migrate(conn):
    """Bring a database made by an earlier S02-13 version up to SCHEMA. `CREATE TABLE IF NOT
    EXISTS` leaves an existing table as it was, so new columns are added here.

    - quarantine.reason (added for binding mismatches): the first version quarantined only
      a reused event ID with other content, so its rows are `content_changed`.
    """
    with transaction(conn):  # IMMEDIATE: two services opening the file at once migrate once.
        columns = {row['name'] for row in conn.execute('PRAGMA table_info(quarantine)')}
        if 'reason' not in columns:
            conn.execute("ALTER TABLE quarantine ADD COLUMN reason TEXT NOT NULL DEFAULT 'content_changed' "
                         "CHECK (reason IN ('content_changed', 'binding_mismatch'))")


@contextmanager
def transaction(conn):
    # IMMEDIATE takes the write lock up front, so two consumers handling the same event
    # at once are serialized and the second sees the first one's receipt.
    conn.execute('BEGIN IMMEDIATE')
    try:
        yield conn
    except BaseException:
        conn.execute('ROLLBACK')
        raise
    conn.execute('COMMIT')


def request_status(conn, notification_id):
    """The GET /requests/{notification_id} body (S01-08 notifications OpenAPI), or None."""
    row = conn.execute('SELECT notification_id, session_id, finalization_id, status FROM requests '
                       'WHERE notification_id = ?', (notification_id,)).fetchone()
    return dict(row) if row else None


def inbox_for(conn, recipient_id):
    rows = conn.execute('SELECT * FROM inbox WHERE recipient_id = ? ORDER BY created_at, notification_id',
                        (recipient_id,))
    return [dict(row) for row in rows]


def unpublished(conn):
    return conn.execute('SELECT event_id, topic, record_key, value FROM outbox '
                        'WHERE published_at IS NULL ORDER BY rowid').fetchall()


def mark_published(conn, event_ids, now):
    with transaction(conn):
        conn.executemany('UPDATE outbox SET published_at = ? WHERE event_id = ? AND published_at IS NULL',
                         [(now, event_id) for event_id in event_ids])


def counts(conn):
    tables = ('receipts', 'requests', 'inbox', 'outbox', 'quarantine')
    return {t: conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in tables}
