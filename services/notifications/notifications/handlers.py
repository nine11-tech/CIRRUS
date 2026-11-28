"""S02-13 notifications handlers. Both consumer groups belong to this one service (S01-08).

- dispatch (group `notifications-dispatch`) reads the terminal event `attendance.generated`
  and records one notification request for the teacher who finalized the session, plus the
  `notification.requested` event in the outbox;
- delivery (group `notifications-delivery`) reads `notification.requested` and puts one
  in-app notification in the recipient's inbox, marking the request `sent`.

Each record first goes through the S02-11 consumer-side check. A rejected record has no
effect and goes to the DLQ (the runner sends it). An accepted record is handled in one
transaction with its receipt, so handling the same event again changes nothing.
"""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'scripts/kafka'))
import events  # noqa: E402

from . import store  # noqa: E402

DISPATCH = 'notifications-dispatch'
DELIVERY = 'notifications-delivery'
TOPICS = {DISPATCH: 'attendance.generated', DELIVERY: 'notification.requested'}
CHANNEL = 'in_app'  # The only v1 channel in the contracts.


@dataclass(frozen=True)
class Outcome:
    """created: this record made the notification. duplicate: it already existed.
    conflict: same event ID with different content, or a request that does not match the
    stored one; quarantined, no effect. rejected: failed the record check; `dlq` holds what
    to send."""
    kind: str
    notification_id: str | None = None
    dlq: events.Rejected | None = None


def content_hash(event):
    # Sorted-key compact JSON. Not RFC 8785 JCS (still an S01-08 proposal); enough to tell
    # a redelivery of the same event from a different event reusing its ID.
    text = json.dumps(event, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def stable_id(prefix, *parts):
    """An ID derived from business keys, so every retry and replay produces the same one."""
    digest = hashlib.sha256('\x1f'.join(parts).encode('utf-8')).hexdigest()
    return f'{prefix}-{digest[:40]}'


def handle(conn, consumer, key, value, *, partition, offset, now=events.utc_now):
    topic = TOPICS[consumer]
    result = events.check_record(topic, key, value, partition=partition, offset=offset, now=now)
    if isinstance(result, events.Rejected):
        return Outcome('rejected', dlq=result)
    event = result.event
    digest = content_hash(event)
    with store.transaction(conn):
        seen = conn.execute('SELECT content_hash, notification_id FROM receipts '
                            'WHERE consumer = ? AND event_id = ?', (consumer, event['event_id'])).fetchone()
        if seen is not None:
            if seen['content_hash'] == digest:
                return Outcome('duplicate', seen['notification_id'])
            quarantine(conn, consumer, event, digest, topic, partition, offset, 'content_changed', now())
            return Outcome('conflict')
        effect = dispatch if consumer == DISPATCH else deliver
        kind, notification_id = effect(conn, event, now())
        if kind == 'conflict':
            # Nothing was written; no receipt either, so the record is never taken as handled.
            quarantine(conn, consumer, event, digest, topic, partition, offset, 'binding_mismatch', now())
            return Outcome('conflict')
        record_receipt(conn, consumer, event['event_id'], digest, notification_id, now())
    return Outcome(kind, notification_id)


def quarantine(conn, consumer, event, digest, topic, partition, offset, reason, now):
    # Coordinates and content hash only, never the body.
    conn.execute('INSERT OR IGNORE INTO quarantine (consumer, event_id, content_hash, source_topic, '
                 'source_partition, source_offset, reason, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                 (consumer, event['event_id'], digest, topic, partition, offset, reason, now))


def record_receipt(conn, consumer, event_id, digest, notification_id, now):
    conn.execute('INSERT INTO receipts (consumer, event_id, content_hash, notification_id, received_at) '
                 'VALUES (?, ?, ?, ?, ?)', (consumer, event_id, digest, notification_id, now))


def dispatch(conn, event, now):
    """attendance.generated -> one request per (finalization, recipient, channel)."""
    payload = event['payload']
    recipient = payload['finalized_by']
    notification_id = stable_id('ntf', payload['finalization_id'], recipient, CHANNEL)
    existing = conn.execute('SELECT * FROM requests WHERE finalization_id = ? '
                            'AND recipient_id = ? AND channel = ?',
                            (payload['finalization_id'], recipient, CHANNEL)).fetchone()
    if existing is not None:
        # Another event for this finalization: the same request, or one that contradicts it.
        same = (existing['session_id'], existing['module_id']) == (payload['session_id'], payload['module_id'])
        return ('duplicate' if same else 'conflict'), existing['notification_id']
    conn.execute('INSERT INTO requests (notification_id, finalization_id, recipient_id, channel, session_id, '
                 "module_id, correlation_id, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?)",
                 (notification_id, payload['finalization_id'], recipient, CHANNEL, payload['session_id'],
                  payload['module_id'], event['correlation_id'], now))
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


def deliver(conn, event, now):
    """notification.requested -> one in-app inbox entry; the request becomes `sent`.
    Nothing is written unless the event matches the stored request in every bound field."""
    payload = event['payload']
    notification_id = payload['notification_id']
    stored = conn.execute('SELECT * FROM requests WHERE notification_id = ?', (notification_id,)).fetchone()
    if stored is not None:
        if any(stored[field] != payload[field] for field in BINDING):
            return 'conflict', notification_id
    else:
        same_target = conn.execute('SELECT notification_id FROM requests WHERE finalization_id = ? '
                                   'AND recipient_id = ? AND channel = ?',
                                   (payload['finalization_id'], payload['recipient_id'],
                                    payload['channel'])).fetchone()
        if same_target is not None:
            # Another request already covers this finalization, recipient and channel.
            return 'duplicate', same_target['notification_id']
        conn.execute('INSERT INTO requests (notification_id, finalization_id, recipient_id, channel, session_id, '
                     "module_id, correlation_id, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?)",
                     (notification_id, payload['finalization_id'], payload['recipient_id'], payload['channel'],
                      payload['session_id'], payload['module_id'], event['correlation_id'], now))
    inserted = conn.execute('INSERT OR IGNORE INTO inbox (notification_id, recipient_id, session_id, module_id, '
                            'finalization_id, created_at) VALUES (?, ?, ?, ?, ?, ?)',
                            (notification_id, payload['recipient_id'], payload['session_id'],
                             payload['module_id'], payload['finalization_id'], now)).rowcount
    conn.execute("UPDATE requests SET status = 'sent' WHERE notification_id = ? AND status = 'queued'",
                 (notification_id,))
    return ('created' if inserted == 1 else 'duplicate'), notification_id
