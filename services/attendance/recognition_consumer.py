"""Opt-in Attendance recognition.completed handler (#188); no HTTP impersonation."""
from hashlib import sha256
import logging
import os
import signal
from threading import Event

from scripts.kafka import events, retry
from . import runtime_store as store
from .domain import ServiceError, digest, response_schema, validate

TOPIC = 'recognition.completed'
GROUP = 'attendance'
DLQ = 'recognition.completed.attendance.dlq'
ACTOR = 'attendance-recognition-consumer'
LOGGER = logging.getLogger(__name__)
BINDING = ('result_id', 'job_id', 'session_id', 'snapshot_id', 'roster_version', 'outcome')


class Rejected(Exception):
    """A permanent invalid event; never carry a raw body or exception into the DLQ."""


def receipt(db, event_id, body_digest):
    row = db.execute('SELECT event_digest, outcome FROM attendance.recognition_event_receipts '
                     'WHERE event_id=%s', (event_id,)).fetchone()
    if row is None:
        return None
    if row['event_digest'] != body_digest:
        raise Rejected('conflicting event ID')
    return row['outcome']


def prepared_result(fetch, event, *, policy, sleep):
    payload = event['payload']

    def get(_attempt):
        try:
            result = fetch(payload['result_id'], event['correlation_id'])
        except (OSError, ServiceError) as exc:
            if isinstance(exc, ServiceError) and exc.status != 503:
                raise Rejected('result unavailable for binding') from None
            raise retry.Transient() from None
        # A malformed canonical result is not allowed to mutate Attendance.
        try:
            validate(response_schema('recognition', '/results/{result_id}'), result)
        except ServiceError:
            raise Rejected('invalid canonical result') from None
        if (any(result[k] != payload[k] for k in BINDING)
                or result['correlation_id'] != event['correlation_id']):
            raise Rejected('event and result disagree')
        return result

    return retry.attempt(get, policy, sleep=sleep)


def apply_result(db, event, result):
    """Caller holds event advisory lock; take the same session lock as HTTP mutations."""
    payload = event['payload']
    try:
        s = store.session(db, payload['session_id'])
    except ServiceError as exc:
        if exc.status == 404:
            raise Rejected('unknown session') from None
        raise
    if (any(s[k] != payload[k] for k in ('session_id', 'snapshot_id', 'roster_version'))
            or not s['current_photo_id'] or s['current_photo_id'] != result['photo_id']):
        raise Rejected('stale or unrelated result')
    # Preserve saved teacher work, including drafts and stale historical reviews.
    # This conservative consumer leaves such sessions to explicit HTTP reconciliation.
    if s['state'] in ('reviewed', 'finalized') or db.execute(
            'SELECT EXISTS(SELECT 1 FROM attendance.review_drafts WHERE session_id=%s) '
            'OR EXISTS(SELECT 1 FROM attendance.reviews WHERE session_id=%s) AS human_work',
            (s['session_id'], s['session_id'])).fetchone()['human_work']:
        return 'protected'
    if payload['outcome'] != 'completed':
        return 'ignored_outcome'
    if s['current_result_id'] not in (None, payload['result_id']):
        raise Rejected('another result is already current')
    previous = s['current_result_id']
    try:
        store.reconciliation(db, s, {'recognition_result_id': payload['result_id'],
                                    'expected_revision': s['revision']}, ACTOR,
                             event['correlation_id'], result)
    except ServiceError as exc:
        if exc.status in (400, 404, 409, 412, 422):
            raise Rejected('reconciliation rejected') from None
        raise
    return 'same_result' if previous == payload['result_id'] else 'applied'


def consume_event(connect, fetch, event, *, policy=retry.DEFAULT, sleep=None):
    """Commit the receipt and any reconciliation together, before returning to Kafka."""
    if sleep is None:
        from time import sleep
    try:
        body_digest = digest(event)
    except (ValueError, UnicodeError):
        raise Rejected('invalid event encoding') from None
    event_id = event['event_id']
    # A committed replay requires no Keystone call. Don't keep a DB lock across network I/O.
    with connect() as db:
        existing = receipt(db, event_id, body_digest)
    if existing is not None:
        return 'duplicate'
    prepared = prepared_result(fetch, event, policy=policy, sleep=sleep)
    if isinstance(prepared, retry.Exhausted):
        # Keep the source uncommitted on upstream outages, rather than discard real work.
        raise RetryExhausted(prepared.attempts)
    with connect() as db:
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))',
                   ('attendance-recognition-event:' + event_id,))
        if receipt(db, event_id, body_digest) is not None:
            return 'duplicate'
        outcome = apply_result(db, event, prepared.value)
        db.execute('INSERT INTO attendance.recognition_event_receipts '
                   '(event_id,event_digest,outcome) VALUES (%s,%s,%s)',
                   (event_id, body_digest, outcome))
    return outcome


class RetryExhausted(Exception):
    def __init__(self, attempts):
        self.attempts = attempts
        super().__init__('Recognition result read retry budget exhausted')


def letter_id(message):
    source = f'{GROUP}:{TOPIC}:{message.partition()}:{message.offset()}'
    return sha256(source.encode()).hexdigest()


def dead_letter(message, publish, code, event=None, *, attempts=1, letter=None):
    # Stable letter ID across source replays. No unvalidated payload is copied.
    letter = letter or events.dlq_event(
        TOPIC, event, code, partition=message.partition(), offset=message.offset(), attempt=attempts)
    letter['event_id'] = letter_id(message)
    events.contracts.validate_producer_event('delivery.failed', letter)
    if publish(DLQ, None, events.compact(letter)) is not True:
        raise RuntimeError('Attendance DLQ not confirmed; source offset remains open')


def process_message(message, connect, fetch, publish, commit, *, policy=retry.DEFAULT, sleep=None):
    if message.error() or message.topic() != TOPIC:
        raise RuntimeError('Unexpected Kafka record; source offset remains open')
    checked = events.check_record(TOPIC, message.key(), message.value(),
                                  partition=message.partition(), offset=message.offset())
    if isinstance(checked, events.Rejected):
        dead_letter(message, publish, checked.failure_code, letter=checked.dlq_event)
        outcome = 'dlq'
    else:
        try:
            outcome = consume_event(connect, fetch, checked.event, policy=policy, sleep=sleep)
        except Rejected:
            dead_letter(message, publish, 'schema_invalid', checked.event)
            outcome = 'dlq'
        # Authentication, DB errors and exhausted dependency reads stop the process without
        # advancing the offset. Later offsets must never be committed across an earlier failure.
    commit(message)
    return outcome


def checked_commit(consumer, message):
    partitions = consumer.commit(message=message, asynchronous=False)
    expected = (message.topic(), message.partition(), message.offset() + 1)
    if (not isinstance(partitions, (list, tuple)) or len(partitions) != 1
            or partitions[0].error is not None
            or (partitions[0].topic, partitions[0].partition, partitions[0].offset) != expected):
        raise RuntimeError('Attendance source offset commit not confirmed')


def main():
    if os.environ.get('CIRRUS_ATTENDANCE_RECOGNITION_CONSUMER') != '1':
        raise SystemExit('Attendance recognition consumer is disabled; explicit opt-in required')
    from confluent_kafka import Consumer
    from services import kafka_tls, startup
    from services.auth.http import valid_id
    from services.auth.service_token import service_token_provider
    from .clients import Dependencies, RestClient
    from .runtime_factory import _broker, _database, _origin
    from .finalization_outbox import KafkaPublisher

    project = startup.required('CIRRUS_ATTENDANCE_PROJECT_ID')
    if not valid_id(project):
        raise startup.StartupError('invalid Attendance project ID')
    startup.required('CIRRUS_KEYSTONE_SERVICE_CREDENTIAL_FILE')
    ca = startup.required('CIRRUS_ATTENDANCE_DEPENDENCY_CA_FILE')
    if not os.path.isabs(ca):
        raise startup.StartupError('Attendance dependency CA must be an absolute path')
    connect = _database('CIRRUS_DATABASE_DSN_FILE', 'attendance_api')
    client = RestClient(_origin('CIRRUS_RECOGNITION_BASE_URL', 'recognition'),
                        service_token_provider(project), cafile=ca)
    fetch = Dependencies(None, client).result
    broker = _broker()
    # Per-record REST calls, bounded retry backoff, DB and synchronous commit headroom.
    config = {**broker, **kafka_tls.client_settings(), 'group.id': GROUP, 'auto.offset.reset': 'earliest',
              'enable.auto.commit': False, 'enable.auto.offset.store': False,
              'max.poll.interval.ms': retry.poll_interval_ms((retry.DEFAULT, 40), fixed_seconds=180)}
    publisher = KafkaPublisher(broker)
    consumer = Consumer(config)
    stop = Event()
    try:
        for number in (signal.SIGINT, signal.SIGTERM):
            signal.signal(number, lambda *_: stop.set())
        consumer.subscribe([TOPIC])
        while not stop.is_set():
            message = consumer.poll(1.0)
            if message is not None:
                process_message(message, connect, fetch, publisher.publish,
                                lambda record: checked_commit(consumer, record))
    finally:
        consumer.close()
        publisher.producer.flush(10)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    try:
        main()
    except Exception:
        # Never log event bodies, tokens, result contents or DB exception details.
        LOGGER.error('Attendance recognition consumer stopped; inspect protected service health')
        raise SystemExit(1) from None
