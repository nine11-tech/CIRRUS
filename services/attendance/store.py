"""Attendance-owned photo references, idempotency reservations and Kafka outbox."""

from dataclasses import dataclass
import json
from uuid import uuid4

from scripts.kafka import events


PHOTO_TOPIC = "photo.stored"


class ServiceError(Exception):
    def __init__(self, status):
        self.status = status


@dataclass(frozen=True)
class UploadReservation:
    requester_id: str
    session_id: str
    idempotency_key: str
    request_digest: str
    expected_etag: str
    photo_id: str
    container: str
    object_id: str
    module_id: str
    snapshot_id: str
    roster_version: int
    content_type: str
    correlation_id: str
    retention_seconds: int
    delete_at: int
    state: str


def postgres_connector(dsn):
    from psycopg import IsolationLevel, connect
    from psycopg.rows import dict_row

    def open_connection():
        db = connect(dsn, row_factory=dict_row, connect_timeout=5)
        db.isolation_level = IsolationLevel.READ_COMMITTED
        return db

    return open_connection


def session_context(db, session_id, *, lock=False):
    query = (
        "SELECT s.session_id, s.snapshot_id, s.revision, s.created_by, roster.module_id, "
        "roster.roster_version, EXISTS (SELECT 1 FROM attendance.finalizations f "
        "WHERE f.session_id = s.session_id) AS finalized "
        "FROM attendance.sessions s JOIN attendance.roster_snapshots roster "
        "ON roster.snapshot_id = s.snapshot_id WHERE s.session_id = %s"
    )
    row = db.execute(query + (" FOR UPDATE OF s" if lock else ""), (session_id,)).fetchone()
    if row is None:
        raise ServiceError(404)
    return row


def _reservation(row):
    return UploadReservation(**dict(row))


def reserve_upload(connect, *, requester_id, session_id, idempotency_key,
                   request_digest, expected_etag, correlation_id, container,
                   content_type, retention_seconds, delete_at, now_epoch):
    """Commit the idempotency key and stable object ID before any Swift write."""
    lock_key = json.dumps((requester_id, session_id, idempotency_key), separators=(",", ":"))
    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (lock_key,))
        # Expire upload rows before taking the session lock. Completion locks
        # its upload row before its session; preserving that order here avoids
        # a session -> upload / upload -> session deadlock across retries.
        db.execute(
            "UPDATE attendance.photo_upload_requests SET state = 'expired' "
            "WHERE session_id = %s AND state = 'reserved' AND delete_at <= %s",
            (session_id, now_epoch),
        )
        context = session_context(db, session_id, lock=True)
        existing = db.execute(
            "SELECT requester_id, session_id, idempotency_key, request_digest, expected_etag, "
            "photo_id, container, object_id, module_id, snapshot_id, roster_version, content_type, "
            "correlation_id, retention_seconds, delete_at, state "
            "FROM attendance.photo_upload_requests "
            "WHERE requester_id = %s AND session_id = %s AND idempotency_key = %s FOR UPDATE",
            (requester_id, session_id, idempotency_key),
        ).fetchone()
        if existing is not None:
            reservation = _reservation(existing)
            if reservation.request_digest != request_digest:
                raise ServiceError(409)
            if reservation.state == "stored" and db.execute(
                "SELECT 1 FROM attendance.photo_objects WHERE photo_id = %s",
                (reservation.photo_id,),
            ).fetchone() is None:
                # Retention may remove metadata while preserving the receipt.
                # Never report an expired upload as available or select it again.
                raise ServiceError(409)
            if reservation.state == "expired":
                return reservation
            if reservation.state == "reserved" and context["finalized"]:
                raise ServiceError(409)
            return reservation
        if context["finalized"] or context["revision"] >= 2_147_483_647:
            raise ServiceError(409)

        photo_id = uuid4().hex
        object_id = uuid4().hex
        row = db.execute(
            "INSERT INTO attendance.photo_upload_requests "
            "(requester_id, session_id, idempotency_key, request_digest, expected_etag, photo_id, "
            "container, object_id, module_id, snapshot_id, roster_version, content_type, correlation_id, "
            "retention_seconds, delete_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "RETURNING requester_id, session_id, idempotency_key, request_digest, expected_etag, "
            "photo_id, container, object_id, module_id, snapshot_id, roster_version, content_type, "
            "correlation_id, retention_seconds, delete_at, state",
            (requester_id, session_id, idempotency_key, request_digest, expected_etag, photo_id,
             container, object_id, context["module_id"], context["snapshot_id"],
             context["roster_version"], content_type, correlation_id, retention_seconds, delete_at),
        ).fetchone()
        return _reservation(row)


def complete_upload(connect, reservation, ref, *, now=events.utc_now, make_id=events.new_id):
    """Atomically persist only the object reference and its versioned outbox record."""
    if (ref.container != reservation.container or ref.object_id != reservation.object_id
            or ref.etag != reservation.expected_etag):
        raise ServiceError(503)
    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                   (json.dumps((reservation.requester_id, reservation.session_id,
                                reservation.idempotency_key), separators=(",", ":")),))
        current = db.execute(
            "SELECT state, photo_id, correlation_id, expected_etag FROM attendance.photo_upload_requests "
            "WHERE requester_id = %s AND session_id = %s AND idempotency_key = %s FOR UPDATE",
            (reservation.requester_id, reservation.session_id, reservation.idempotency_key),
        ).fetchone()
        if current is None:
            raise ServiceError(503)
        if current["state"] == "stored":
            if db.execute("SELECT 1 FROM attendance.photo_objects WHERE photo_id = %s",
                          (current["photo_id"],)).fetchone() is None:
                raise ServiceError(409)
            return current["photo_id"], current["correlation_id"]
        if current["expected_etag"] != ref.etag:
            raise ServiceError(503)

        context = session_context(db, reservation.session_id, lock=True)
        if context["finalized"] or context["revision"] >= 2_147_483_647:
            raise ServiceError(409)
        photo_id = current["photo_id"]
        db.execute(
            "INSERT INTO attendance.photo_objects "
            "(photo_id, session_id, container, object_id, etag, stored_at, stored_by, correlation_id) "
            "VALUES (%s, %s, %s, %s, %s, clock_timestamp(), %s, %s)",
            (photo_id, reservation.session_id, ref.container, ref.object_id, ref.etag,
             reservation.requester_id, current["correlation_id"]),
        )
        event_id, occurred_at = make_id(), now()
        events.encode(PHOTO_TOPIC, photo_event(event_id, occurred_at, reservation))
        db.execute(
            "INSERT INTO attendance.outbox (event_id, photo_id, occurred_at) VALUES (%s, %s, %s)",
            (event_id, photo_id, occurred_at),
        )
        db.execute("INSERT INTO attendance.selected_photos (session_id, photo_id) VALUES (%s, %s) "
                   "ON CONFLICT (session_id) DO UPDATE SET photo_id = EXCLUDED.photo_id",
                   (reservation.session_id, photo_id))
        db.execute("UPDATE attendance.sessions SET revision = revision + 1, current_result_id = NULL "
                   "WHERE session_id = %s", (reservation.session_id,))
        db.execute(
            "UPDATE attendance.photo_upload_requests SET state = 'stored', stored_at = clock_timestamp() "
            "WHERE requester_id = %s AND session_id = %s AND idempotency_key = %s",
            (reservation.requester_id, reservation.session_id, reservation.idempotency_key),
        )
        return photo_id, current["correlation_id"]


def photo_event(event_id, occurred_at, reservation):
    return {
        "event_id": event_id,
        "event_type": PHOTO_TOPIC,
        "schema_version": "1.0.0",
        "correlation_id": reservation.correlation_id,
        "occurred_at": occurred_at,
        "payload": {
            "session_id": reservation.session_id,
            "module_id": reservation.module_id,
            "snapshot_id": reservation.snapshot_id,
            "roster_version": reservation.roster_version,
            "photo_id": reservation.photo_id,
            "object_ref": {"container": reservation.container, "object_id": reservation.object_id,
                       "etag": reservation.expected_etag},
        },
    }


def unpublished(connect, *, limit=100):
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ValueError("outbox limit must be between 1 and 1000")
    with connect() as db:
        rows = db.execute(
            "SELECT o.event_id, o.occurred_at, r.* FROM attendance.outbox o "
            "JOIN attendance.photo_upload_requests r USING (photo_id) "
            "WHERE o.published_at IS NULL ORDER BY o.created_at, o.event_id LIMIT %s",
            (limit,),
        ).fetchall()
    records = []
    for row in rows:
        event_id, occurred_at = row.pop("event_id"), row.pop("occurred_at")
        row.pop("created_at")
        row.pop("stored_at")
        key, value = events.encode(PHOTO_TOPIC, photo_event(event_id, occurred_at, _reservation(row)))
        records.append({"event_id": event_id, "topic": PHOTO_TOPIC, "record_key": key, "value": value})
    return records


def mark_published(connect, event_ids, *, published_at=None):
    if not event_ids:
        return
    published_at = published_at or events.utc_now()
    with connect() as db:
        db.execute(
            "UPDATE attendance.outbox SET published_at = %s WHERE event_id = ANY(%s) "
            "AND published_at IS NULL",
            (published_at, list(event_ids)),
        )
