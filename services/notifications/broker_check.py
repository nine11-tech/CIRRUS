"""S02-13 broker check: a terminal event consumed twice gives one notification.

    python3 services/notifications/broker_check.py

Runs a throwaway broker from the pinned image (the S02-11 helper) and a fresh database:
1. produces `attendance.generated` for one finalized session twice (the same record),
   the same finalization under a second event ID, the first event ID with changed
   content, an event without a correlation ID, and two 1.1.0 events carrying
   recognition data: one the consumer profile admits as metadata (ignored), one it
   refuses (`face_embedding`, sent to the DLQ);
2. runs the dispatch and delivery consumers until idle;
3. restarts them (committed offsets: nothing is read again);
4. replays both groups from the beginning of their topics.
After each run there must be exactly one request (status `sent`), one inbox entry with the
expected title and body (S03-15), one `notification.requested` record on the broker, and
none of the recognition fields or values anywhere in the database, the logs or that record.
The changed-content conflict is quarantined (no DLQ event), and since S03-05 the replay
does not send a poison record to the DLQ again, so the DLQ holds the invalid event and the
face embedding after every run.
"""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import time
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from notifications import runner, store  # noqa: E402
from notifications.handlers import events, ROOT  # noqa: E402

sys.path.insert(0, str(ROOT / 'scripts/kafka'))
import broker_check  # noqa: E402

IDLE_SECONDS = 5
CONTENT = {'title': 'Attendance finalized',
           'body': 'Attendance for session synthetic-session (module synthetic-module) '
                   'was finalized on 2026-01-01 at 10:01 UTC.'}
ADMITTED = {'similarity': 918273, 'object_etag': 'etag-zqmarker'}
REFUSED = {'face_embedding': 'zqembeddingmarker'}
MARKERS = (*ADMITTED, *REFUSED, *(str(v) for v in (*ADMITTED.values(), *REFUSED.values())))


def with_extra(event, event_id, extra):
    event = deepcopy(event)
    event['schema_version'] = '1.1.0'
    event['event_id'] = event_id
    event['payload'].update(extra)
    return event['payload']['session_id'].encode(), events.compact(event)


def records():
    event = json.loads((broker_check.FIXTURES / 'valid/attendance.generated.json').read_bytes())
    key, value = events.encode('attendance.generated', event)
    second_id = deepcopy(event)
    second_id['event_id'] = 'synthetic-attendance-generated-2'
    changed = deepcopy(event)
    changed['payload']['finalized_at'] = '2026-01-01T10:05:00Z'
    invalid = (broker_check.FIXTURES / 'invalid/attendance.generated.missing-correlation.json').read_bytes()
    return [
        ('terminal event', key, value),
        ('same record again', key, value),
        ('same finalization, new event ID', *events.encode('attendance.generated', second_id)),
        ('same event ID, changed content', *events.encode('attendance.generated', changed)),
        ('missing correlation', key, invalid),
        ('1.1.0 with admitted recognition metadata', *with_extra(event, 'synthetic-admitted-extra', ADMITTED)),
        ('1.1.0 with a face embedding', *with_extra(event, 'synthetic-refused-extra', REFUSED)),
    ]


def count_records(kafka, bootstrap, topic):
    """How many records the topic holds, from its watermarks."""
    c = kafka.Consumer({'bootstrap.servers': bootstrap, 'group.id': f'cirrus-count-{uuid.uuid4().hex}', **runner.QUIET})
    try:
        partitions = c.list_topics(topic, timeout=10).topics[topic].partitions
        total = 0
        for p in partitions:
            low, high = c.get_watermark_offsets(kafka.TopicPartition(topic, p), timeout=10)
            total += high - low
        return total
    finally:
        c.close()


class IncompleteRead(RuntimeError):
    """The topic could not be read in full, so a check over its records would prove nothing."""


def read_all(kafka, bootstrap, topic, timeout=30):
    """Every record value the topic holds, read by a throwaway group. Raises IncompleteRead
    when a consumer error occurs or fewer records than the watermarks count arrive in time:
    a privacy check over part of a topic must fail, not pass."""
    c = kafka.Consumer({'bootstrap.servers': bootstrap, 'group.id': f'cirrus-read-{uuid.uuid4().hex}',
                        'auto.offset.reset': 'earliest', 'enable.auto.commit': False, **runner.QUIET})
    values, wanted = [], count_records(kafka, bootstrap, topic)
    try:
        c.subscribe([topic])
        deadline = time.monotonic() + timeout
        while len(values) < wanted and time.monotonic() < deadline:
            message = c.poll(0.5)
            if message is None:
                continue
            if message.error():
                raise IncompleteRead(f'{topic}: consumer error after {len(values)} of {wanted} records: '
                                     f'{message.error()}')
            values.append(message.value().decode())
        if len(values) < wanted:
            raise IncompleteRead(f'{topic}: read {len(values)} of {wanted} records in {timeout} s')
        return values
    finally:
        c.close()


def leaks(kafka, bootstrap, conn, lines):
    places = {'database': '\n'.join(conn.iterdump()), 'logs': '\n'.join(lines),
              'notification.requested': '\n'.join(read_all(kafka, bootstrap, 'notification.requested')),
              'dlq': '\n'.join(read_all(kafka, bootstrap, events.topic_entry('attendance.generated')['dlq']))}
    return sorted(f'{marker} in {where}' for where, text in places.items() for marker in MARKERS if marker in text)


def state(kafka, bootstrap, conn):
    counts = store.counts(conn)
    inbox = store.inbox_for(conn, 'synthetic-reviewer')
    request = conn.execute('SELECT notification_id FROM requests').fetchall()
    status = store.request_status(conn, request[0]['notification_id'])['status'] if len(request) == 1 else None
    return {
        'requests': counts['requests'],
        'status': status,
        'inbox': len(inbox),
        'content': [{k: item[k] for k in CONTENT} for item in inbox],
        'quarantined': counts['quarantine'],
        'notification.requested': count_records(kafka, bootstrap, 'notification.requested'),
        'dlq': count_records(kafka, bootstrap, events.topic_entry('attendance.generated')['dlq']),
    }


def check(kafka, bootstrap):
    broker_check.wait_for_broker(kafka, bootstrap)
    broker_check.apply_topics(kafka, kafka.admin.AdminClient({'bootstrap.servers': bootstrap, **broker_check.QUIET}))
    sent = records()
    broker_check.produce_all(kafka, bootstrap, [('attendance.generated', key, value) for _, key, value in sent])
    for name, *_ in sent:
        print(f'produced: {name}')
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        conn = store.connect(str(Path(tmp) / 'notifications.db'))
        expected_runs = {
            'first run': {'created': 2, 'duplicate': 3, 'conflict': 1, 'rejected': 2, 'exhausted': 0},
            'restart': {'created': 0, 'duplicate': 0, 'conflict': 0, 'rejected': 0, 'exhausted': 0},
            'replay from the beginning': {'created': 0, 'duplicate': 5, 'conflict': 1, 'rejected': 2, 'exhausted': 0},
        }
        expected_dlq = {'first run': 2, 'restart': 2, 'replay from the beginning': 2}
        for name, expected in expected_runs.items():
            started = time.monotonic()
            lines = []
            stats = runner.run(kafka, bootstrap, conn, idle_seconds=IDLE_SECONDS,
                               from_beginning=name.startswith('replay'), log=lines.append)
            now = state(kafka, bootstrap, conn)
            print(f'{name}: {stats} -> {now} ({time.monotonic() - started:.0f} s)')
            if stats != expected:
                failures.append(f'{name}: outcomes {stats}, expected {expected}')
            want = {'requests': 1, 'status': 'sent', 'inbox': 1, 'content': [CONTENT], 'quarantined': 1,
                    'notification.requested': 1, 'dlq': expected_dlq[name]}
            if now != want:
                failures.append(f'{name}: state {now}, expected {want}')
            try:
                found = leaks(kafka, bootstrap, conn, lines)
            except IncompleteRead as error:
                failures.append(f'{name}: privacy check incomplete: {error}')
                continue
            if found:
                failures.append(f'{name}: recognition data leaked: {", ".join(found)}')
        conn.close()
    if failures:
        print('FAIL:\n  ' + '\n  '.join(failures), file=sys.stderr)
        return 1
    print('status=ok notifications=1')
    return 0


def main():
    try:
        import confluent_kafka as kafka
        import confluent_kafka.admin  # noqa: F401
    except ImportError:
        raise SystemExit('FAIL: confluent-kafka is not installed; run: '
                         'python3 -m pip install --require-hashes -r tests/kafka/requirements.lock')
    name, bootstrap = broker_check.start_broker()
    try:
        return check(kafka, bootstrap)
    finally:
        broker_check.stop_broker(name)


if __name__ == '__main__':
    sys.exit(main())
