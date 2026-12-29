"""S02-13 notifications handlers. Both consumer groups belong to this one service (S01-08).

- dispatch (group `notifications-dispatch`) reads the terminal event `attendance.generated`
  and records one notification request for the teacher who finalized the session, plus the
  `notification.requested` event in the outbox;
- delivery (group `notifications-delivery`) reads `notification.requested` and puts one
  in-app notification in the recipient's inbox, marking the request `sent`.

Each record first goes through the S02-11 consumer-side check. A rejected record has no
effect and goes to the DLQ (the runner sends it). An accepted record is handled in one
transaction with its receipt, so handling the same event again changes nothing.

S03-05: a poison record (rejected by the check) is recorded in `dead_letters` with its DLQ
event, keyed by its source coordinates, in one transaction. A conflict is quarantined only,
with no DLQ event: `delivery.failed` v1 has no code for it, and a new enum value would break
older DLQ readers (contracts/README.md, consumer compatibility). Replaying it returns the stored letter; once it is marked sent, it is not
sent again (at least once overall: see the runner). A transient failure (a busy database) is raised to the runner, which retries.
"""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))  # Shared library also works from this service's documented CLI directory.
sys.path.insert(0, str(ROOT / 'scripts/kafka'))
import events  # noqa: E402

from . import store  # noqa: E402
from services.observability.context import kafka_context  # noqa: E402
from services.observability.telemetry import safe_drop, safe_record  # noqa: E402

DISPATCH = 'notifications-dispatch'
DELIVERY = 'notifications-delivery'
TOPICS = {DISPATCH: 'attendance.generated', DELIVERY: 'notification.requested'}
CHANNEL = 'in_app'  # The only v1 channel in the contracts.


@dataclass(frozen=True)
class Outcome:
    """created: this record made the notification. duplicate: it already existed.
    conflict: same event ID with different content, or a request that does not match the
    stored one; quarantined, no effect. rejected: failed the record check. exhausted: every
    attempt failed transiently (built by the runner). For the last three `dlq` holds what to
    send; `dlq.sent` is true when an earlier read of the same record already sent it."""
    kind: str
    notification_id: str | None = None
    dlq: store.DeadLetter | None = None


def content_hash(event):
    # Sorted-key compact JSON. Not RFC 8785 JCS (still an S01-08 proposal); enough to tell
    # a redelivery of the same event from a different event reusing its ID.
    text = json.dumps(event, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def stable_id(prefix, *parts):
    """An ID derived from business keys, so every retry and replay produces the same one."""
    digest = hashlib.sha256('\x1f'.join(parts).encode('utf-8')).hexdigest()
    return f'{prefix}-{digest[:40]}'


def letter(topic, dlq_event, *, partition, offset):
    payload = dlq_event['payload']
    return store.DeadLetter(topic, partition, offset, events.topic_entry(topic)['dlq'], payload['failure_code'],
                            events.compact(dlq_event))


def handle(conn, consumer, key, value, *, partition, offset, attempt=1, now=events.utc_now, telemetry=None, trace_headers=()):
    if telemetry is None:
        return _handle(conn, consumer, key, value, partition=partition, offset=offset, attempt=attempt, now=now)
    context, attributes = None, {}
    operation = 'notification.dispatch' if consumer == DISPATCH else 'notification.deliver'
    event_name = 'notification.dispatched' if consumer == DISPATCH else 'notification.delivered'
    try:
        checked = events.check_record(TOPICS[consumer], key, value, partition=partition, offset=offset, now=now)
        context = (kafka_context(checked.event, trace_headers, make_id=telemetry.make_id)
                   if isinstance(checked, events.Accepted) else telemetry.context(telemetry.make_id()))
        if isinstance(checked, events.Accepted):
            attributes = {'event_id': checked.event['event_id']}
    except Exception:
        safe_drop(telemetry, 'notifications')
    try:
        result = _handle(conn, consumer, key, value, partition=partition, offset=offset, attempt=attempt, now=now)
    except Exception:
        safe_record(telemetry, 'service.error', operation, 'failure', context=context, error_category='database')
        raise
    outcome = {'created': 'success', 'duplicate': 'duplicate', 'conflict': 'rejected', 'rejected': 'rejected'}[result.kind]
    safe_record(telemetry, event_name, operation, outcome, context=context,
                          error_category='none' if outcome in ('success', 'duplicate') else 'validation',
                          attributes=attributes)
    return result


def _handle(conn, consumer, key, value, *, partition, offset, attempt=1, now=events.utc_now):
    topic = TOPICS[consumer]
    result = events.check_record(topic, key, value, partition=partition, offset=offset, attempt=attempt, now=now)
    if isinstance(result, events.Rejected):
        with store.transaction(conn):
            stored = store.dead_letter(conn, consumer, letter(topic, result.dlq_event, partition=partition,
                                                              offset=offset), now())
        return Outcome('rejected', dlq=stored)
    event = result.event
    digest = content_hash(event)
    with store.transaction(conn):
        seen = conn.execute('SELECT content_hash, notification_id FROM receipts '
                            'WHERE consumer = ? AND event_id = ?', (consumer, event['event_id'])).fetchone()
        if seen is not None:
            if seen['content_hash'] == digest:
                return Outcome('duplicate', seen['notification_id'])
            return conflict(conn, consumer, event, digest, topic, partition, offset, attempt, 'content_changed',
                            now)
        effect = dispatch if consumer == DISPATCH else deliver
        kind, notification_id = effect(conn, event, now())
        if kind == 'conflict':
            # Nothing was written; no receipt either, so the record is never taken as handled.
            return conflict(conn, consumer, event, digest, topic, partition, offset, attempt, 'binding_mismatch',
                            now)
        record_receipt(conn, consumer, event['event_id'], digest, notification_id, now())
    return Outcome(kind, notification_id)


def conflict(conn, consumer, event, digest, topic, partition, offset, attempt, reason, now):
    """Quarantine the event, in the caller's transaction: coordinates, content hash and reason,
    never the body. No DLQ event (see the module docstring), no effect and no receipt."""
    quarantine(conn, consumer, event, digest, topic, partition, offset, reason, now())
    return Outcome('conflict')


def exhausted_letter_id(consumer, topic, partition, offset):
    """The delivery.failed event ID for a record that exhausted its retries: derived from the
    consumer and the source coordinates, which Kafka never reuses for another record."""
    return stable_id('dlq-exhausted', consumer, topic, str(partition), str(offset))


def exhausted(consumer, key, value, *, partition, offset, attempts, failure_code, now=events.utc_now):
    """The DLQ letter for a record whose every attempt failed transiently. It is not recorded
    in dead_letters: once the cause is fixed, a replay must handle the record, not skip it.
    If the cause is not fixed, a replay exhausts the retries again and sends another letter
    for the same source record. It carries the same event ID (exhausted_letter_id), so a DLQ
    reader deduplicates it; its occurred_at and attempt describe the latest exhaustion."""
    topic = TOPICS[consumer]
    checked = events.check_record(topic, key, value, partition=partition, offset=offset, now=now)
    event = checked.event if isinstance(checked, events.Accepted) else None
    letter_id = exhausted_letter_id(consumer, topic, partition, offset)
    failed = events.dlq_event(topic, event, failure_code, partition=partition, offset=offset, attempt=attempts,
                              now=now, make_id=lambda: letter_id)
    return Outcome('exhausted', dlq=letter(topic, failed, partition=partition, offset=offset))


def quarantine(conn, consumer, event, digest, topic, partition, offset, reason, now):
    # Coordinates and content hash only, never the body.
    conn.execute('INSERT INTO quarantine (consumer, event_id, content_hash, source_topic, '
                 'source_partition, source_offset, reason, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) '
                 'ON CONFLICT DO NOTHING',
                 (consumer, event['event_id'], digest, topic, partition, offset, reason, now))


def record_receipt(conn, consumer, event_id, digest, notification_id, now):
    conn.execute('INSERT INTO receipts (consumer, event_id, content_hash, notification_id, received_at) '
                 'VALUES (?, ?, ?, ?, ?)', (consumer, event_id, digest, notification_id, now))


def dispatch(conn, event, now):
    """attendance.generated -> one request per (finalization, recipient, channel)."""
    payload = event['payload']
    recipient = payload['finalized_by']
    notification_id = stable_id('ntf', payload['finalization_id'], recipient, CHANNEL)
    existing = bound_requests(conn, payload['finalization_id'], CHANNEL)
    if existing:
        # Another event for this finalization: the same request, or one that contradicts it
        # (another teacher, session or module).
        kind = 'duplicate' if matches(existing, recipient, payload) else 'conflict'
        return kind, existing[0]['notification_id']
    # finalized_at is kept for the notification text (S03-15, content.py); the first event
    # for a finalization fixes it, like the teacher, session and module.
    conn.execute('INSERT INTO requests (notification_id, finalization_id, recipient_id, channel, session_id, '
                 "module_id, correlation_id, finalized_at, status, created_at) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?)",
                 (notification_id, payload['finalization_id'], recipient, CHANNEL, payload['session_id'],
                  payload['module_id'], event['correlation_id'], payload['finalized_at'], now))
    # Only known fields are copied: unknown 1.x metadata never travels on (S01-08).
    requested = {
        'event_id': stable_id('nreq', notification_id),
        'event_type': 'notification.requested',
        'schema_version': '1.0.0',
        'correlation_id': event['correlation_id'],
        'occurred_at': now,
        'payload': {
            'notification_id': notification_id,
            'session_id': payload['session_id'],
            'module_id': payload['module_id'],
            'finalization_id': payload['finalization_id'],
            'recipient_id': recipient,
            'channel': CHANNEL,
        },
    }
    record_key, value = events.encode('notification.requested', requested)
    conn.execute('INSERT INTO outbox (event_id, topic, record_key, value) VALUES (?, ?, ?, ?)',
                 (requested['event_id'], 'notification.requested', record_key, value))
    return 'created', notification_id


BINDING = ('finalization_id', 'recipient_id', 'channel', 'session_id', 'module_id')


def bound_requests(conn, finalization_id, channel):
    """Every request already recorded for this finalization and channel. A finalization is
    bound to one teacher, session and module, whichever event or request recorded it first."""
    return conn.execute('SELECT * FROM requests WHERE finalization_id = ? AND channel = ? '
                        'ORDER BY created_at, notification_id', (finalization_id, channel)).fetchall()


def matches(rows, recipient_id, payload):
    want = (recipient_id, payload['session_id'], payload['module_id'])
    return all((row['recipient_id'], row['session_id'], row['module_id']) == want for row in rows)


def deliver(conn, event, now):
    """notification.requested -> one in-app inbox entry; the request becomes `sent`.

    Trust boundary: in S01-08, `notification.requested` is produced only by
    notifications-dispatch, and dispatch is this service, writing the same database. Dispatch
    records the request and its outbox event in one transaction before the event can be
    published, so a genuine event always finds its request here. Delivery therefore accepts
    only an event that
    - names a request dispatch recorded (its notification ID is in `requests`);
    - carries the event ID dispatch derives from that notification ID;
    - agrees with that request, and with every request of the same finalization, on
      finalization, recipient, channel, session and module.
    Anything else is a conflict: quarantined with no effect and no receipt, so it can never
    reserve an event ID or a notification that the genuine event needs later."""
    payload = event['payload']
    notification_id = payload['notification_id']
    stored = conn.execute('SELECT * FROM requests WHERE notification_id = ?', (notification_id,)).fetchone()
    if stored is None or event['event_id'] != stable_id('nreq', notification_id):
        return 'conflict', notification_id
    if any(stored[field] != payload[field] for field in BINDING):
        return 'conflict', notification_id
    # Requests made by an earlier version may bind one finalization to several teachers,
    # sessions or modules. None of them is delivered until that is resolved by hand.
    if not matches(bound_requests(conn, payload['finalization_id'], payload['channel']),
                   payload['recipient_id'], payload):
        return 'conflict', notification_id
    inserted = conn.execute('INSERT INTO inbox (notification_id, recipient_id, session_id, module_id, '
                            'finalization_id, created_at) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING',
                            (notification_id, payload['recipient_id'], payload['session_id'],
                             payload['module_id'], payload['finalization_id'], now)).rowcount
    conn.execute("UPDATE requests SET status = 'sent' WHERE notification_id = ? AND status = 'queued'",
                 (notification_id,))
    return ('created' if inserted == 1 else 'duplicate'), notification_id
