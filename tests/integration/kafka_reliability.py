"""S03-05 Kafka reliability check: duplicates, poison records and transient failures, replayed.

    python3 tests/integration/kafka_reliability.py
    python3 tests/integration/kafka_reliability.py --bootstrap localhost:9092 --write-synthetic-records

Two consumers are driven through the same broker:

1. Notifications (both groups, the real service code). Eight `attendance.generated` records
   for one session: a terminal event, the same record again, the same finalization under a
   new event ID, the first event ID with changed content (a conflict), an event without a
   correlation ID, a malformed record, a second finalization whose handling fails twice
   with a locked database, and a third whose handling fails until the cause is fixed. The
   service runs, restarts, and then (cause fixed) replays both groups from the beginning.
2. Recognition (the real S02-12 worker, `process_message`, over the S02-14 storage stub and
   upload stand-in). Three confirmed uploads, one of whose photos is
   unreadable twice and one until the cause is fixed; duplicates of two of them; the same
   photo with other content; a malformed and an invalid record. Recognition runs, restarts,
   and then an operator replays the original records of two photos once storage is fixed.

What must hold: no second request, inbox entry, receipt, outbox event or recognition result
for the same thing, however often it is read; with no crash in between, each poison record
lands in its DLQ once (the general guarantee is at least once, with a stable event ID), with
its trace (correlation ID and source coordinates) and never its body; a transient
failure is retried and either succeeds or reaches the DLQ with the real attempt count; and a
record that exhausted its retries is handled once the cause is fixed and it is replayed.

Offline, `FakeKafka` and the S02-14 `FakeBroker` stand in for Kafka
(tests/test_kafka_reliability.py). Run as a script, the same check runs against a throwaway
broker from the pinned image (the S02-11 helper), which is removed afterwards.
"""
from collections import Counter
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import random
import sqlite3
import sys
import tempfile
import time
import zlib

ROOT = Path(__file__).resolve().parents[1].parent
sys.path.insert(0, str(ROOT / 'services/notifications'))
sys.path.insert(0, str(ROOT / 'scripts/kafka'))
from notifications import handlers, runner, store  # noqa: E402
import events  # noqa: E402
import retry  # noqa: E402

_spec = importlib.util.spec_from_file_location('storage_kafka_ai', ROOT / 'tests/integration/storage_kafka_ai.py')
pipeline = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pipeline)

FIXTURES = ROOT / 'tests/fixtures/contracts/kafka'
SOURCE = 'attendance.generated'
REQUESTED = 'notification.requested'
DISPATCH_DLQ = events.topic_entry(SOURCE)['dlq']
DELIVERY_DLQ = events.topic_entry(REQUESTED)['dlq']
PHOTO_DLQ = events.topic_entry(pipeline.PHOTO)['dlq']
TOPICS = (SOURCE, REQUESTED, DISPATCH_DLQ, DELIVERY_DLQ, pipeline.PHOTO, pipeline.RESULT, PHOTO_DLQ)
FLAKY, DOWN = 'synthetic-finalization-flaky', 'synthetic-finalization-down'
RECIPIENT = 'synthetic-reviewer'
# What a DLQ record must never carry: fields only the body has.
BODY_MARKERS = (b'finalized_by', RECIPIENT.encode(), b'object_ref', pipeline.CONTENT)
# Real-broker runs wait for real; short steps keep the check quick. Offline runs use the
# default policy and record the waits instead of sleeping.
QUICK = retry.RetryPolicy(base_seconds=0.1, factor=5, max_seconds=2.5)


# ---------------------------------------------------------------- an in-memory Kafka for runner.run

class _TopicPartition:
    def __init__(self, topic, partition, offset=None, error=None):
        self.topic, self.partition, self.offset, self.error = topic, partition, offset, error


class _Message:
    def __init__(self, topic, partition, offset, key, value):
        self._fields = (topic, partition, offset, key, value)

    def topic(self):
        return self._fields[0]

    def partition(self):
        return self._fields[1]

    def offset(self):
        return self._fields[2]

    def key(self):
        return self._fields[3]

    def value(self):
        return self._fields[4]

    def error(self):
        return None


class FakeKafka:
    """Just enough of confluent_kafka for runner.run: the catalogue topics and partition
    counts, per-group committed offsets, OFFSET_BEGINNING for a replay. Every produce is
    confirmed. It is also a broker for the S02-14 recognition loop (send, consume, commit,
    records), so both scenarios share one set of topics, as they do on a real broker."""
    OFFSET_BEGINNING = -2
    TopicPartition = _TopicPartition

    def __init__(self):
        self.partitions = {name: [[] for _ in range(count)] for name, count in events.topic_specs()}
        self.committed = {}
        kafka = self

        class Producer:
            def __init__(self, config):
                self.pending = []

            def produce(self, topic, key=None, value=None, on_delivery=None):
                self.pending.append((topic, key, value, on_delivery))

            def flush(self, timeout=None):
                for topic, key, value, callback in self.pending:
                    kafka.append(topic, key, value)
                    if callback:
                        callback(None, None)
                self.pending = []
                return 0

        class Consumer:
            def __init__(self, config):
                self.group, self.positions = config['group.id'], {}

            def subscribe(self, topics, on_assign=None):
                (self.topic,) = topics
                count = len(kafka.partitions[self.topic])
                self.positions = {p: kafka.committed.get((self.group, self.topic, p), 0) for p in range(count)}
                if on_assign:
                    on_assign(self, [_TopicPartition(self.topic, p) for p in range(count)])

            def assign(self, partitions):
                for p in partitions:
                    if p.offset == FakeKafka.OFFSET_BEGINNING:
                        self.positions[p.partition] = 0

            def poll(self, timeout):
                for partition, rows in enumerate(kafka.partitions[self.topic]):
                    offset = self.positions[partition]
                    if offset < len(rows):
                        self.positions[partition] = offset + 1
                        return _Message(self.topic, partition, offset, *rows[offset])
                return None

            def commit(self, message=None, asynchronous=True):
                position = (self.group, message.topic(), message.partition())
                kafka.committed[position] = message.offset() + 1
                return [_TopicPartition(message.topic(), message.partition(), message.offset() + 1)]

            def close(self):
                pass
        self.Producer, self.Consumer = Producer, Consumer

    def append(self, topic, key, value):
        parts = self.partitions[topic]
        # crc32, not Kafka's murmur2: only "same key, same partition" matters here.
        parts[zlib.crc32(key) % len(parts) if key else 0].append((key, value))

    def records(self, topic):
        return [row for rows in self.partitions[topic] for row in rows]

    def send(self, records):
        for topic, key, value in records:
            self.append(topic, key, value)
        return list(range(len(records)))

    def consume(self, topic, group):
        self._group = group
        for partition, rows in enumerate(self.partitions[topic]):
            offset = self.committed.get((group, topic, partition), 0)
            while offset < len(rows):
                yield _Message(topic, partition, offset, *rows[offset])
                offset += 1

    def commit(self, message):
        self.committed[(self._group, message.topic(), message.partition())] = message.offset() + 1


# ---------------------------------------------------------------- notifications

class FaultyStore:
    """handlers.handle for the dispatch group, failing transiently for chosen finalizations:
    `failures` maps finalization_id to how many calls raise a locked-database error (None:
    every call, until `fix()`)."""

    def __init__(self, failures):
        self.failures = dict(failures)

    def fix(self):
        self.failures.clear()

    def __call__(self, conn, group, key, value, **position):
        if group == handlers.DISPATCH:
            for finalization, left in self.failures.items():
                if isinstance(value, bytes) and finalization.encode() in value and (left is None or left > 0):
                    if left is not None:
                        self.failures[finalization] = left - 1
                    raise sqlite3.OperationalError('database is locked')
        return handlers.handle(conn, group, key, value, **position)


def finalization(base, name):
    event = deepcopy(base)
    event['event_id'] = f'synthetic-attendance-generated-{name}'
    event['correlation_id'] = f'synthetic-correlation-{name}'
    event['payload']['finalization_id'] = f'synthetic-finalization-{name}'
    return event


def notification_records():
    """(case, key, value) produced to attendance.generated, all with the session's key so they
    share one partition and the offsets are 0 to 7."""
    terminal = json.loads((FIXTURES / 'valid/attendance.generated.json').read_bytes())
    key, value = events.encode(SOURCE, terminal)
    second_id = deepcopy(terminal)
    second_id['event_id'] = 'synthetic-attendance-generated-2'
    changed = deepcopy(terminal)
    changed['payload']['finalized_at'] = '2026-01-01T10:05:00Z'
    return [
        ('terminal event', key, value),
        ('same record again', key, value),
        ('same finalization, new event ID', *events.encode(SOURCE, second_id)),
        ('same event ID, changed content', *events.encode(SOURCE, changed)),
        ('missing correlation', key, (FIXTURES / 'invalid/attendance.generated.missing-correlation.json').read_bytes()),
        ('malformed', key, b'{"event_id": "synthetic-broken"'),
        ('database locked twice', *events.encode(SOURCE, finalization(terminal, 'flaky'))),
        ('database locked until fixed', *events.encode(SOURCE, finalization(terminal, 'down'))),
    ]


# Poison and exhausted records: offset -> (failure code, attempt, correlation or None if generated).
NOTIFICATION_DLQ = {
    4: ('schema_invalid', 1, None),
    5: ('malformed', 1, None),
    7: ('dependency_unavailable', 4, 'synthetic-correlation-down'),
}
NOTIFICATION_RUNS = [
    # (run, from the beginning, fixed before it, expected outcomes, expected notifications)
    ('first run', False, False, {'created': 4, 'duplicate': 2, 'conflict': 1, 'rejected': 2, 'exhausted': 1}, 2),
    ('restart', False, False, {'created': 0, 'duplicate': 0, 'conflict': 0, 'rejected': 0, 'exhausted': 0}, 2),
    ('cause fixed, replay from the beginning', True, True,
     {'created': 2, 'duplicate': 6, 'conflict': 1, 'rejected': 2, 'exhausted': 0}, 3),
]


def notification_state(conn, reader):
    counts = store.counts(conn)
    statuses = sorted({row['status'] for row in conn.execute('SELECT status FROM requests')})
    return {
        'requests': counts['requests'],
        'statuses': statuses,
        'inbox': len(store.inbox_for(conn, RECIPIENT)),
        'receipts per event': max((row[0] for row in conn.execute(
            'SELECT COUNT(*) FROM receipts GROUP BY consumer, event_id')), default=0),
        'quarantined': counts['quarantine'],
        'dead letters': counts['dead_letters'],
        REQUESTED: len(reader.records(REQUESTED)),
        DELIVERY_DLQ: len(reader.records(DELIVERY_DLQ)),
    }


def check_trace(name, records, expected, problems):
    """Each DLQ record: a valid delivery.failed, one per source coordinate, with the expected
    code, attempt and correlation, and no body. `expected` maps source offset (or source event
    ID) to (code, attempt, correlation)."""
    seen = Counter()
    for _, value in records:
        if any(marker in value for marker in BODY_MARKERS):
            problems.append(f'{name}: a DLQ record carries the source body')
        failed = json.loads(value)
        try:
            events.contracts.validate_producer_event('delivery.failed', failed)
        except Exception as error:  # noqa: BLE001 - reported, not raised
            problems.append(f'{name}: DLQ record is not a valid delivery.failed: {type(error).__name__}')
            continue
        payload = failed['payload']
        where = (payload['source_partition'], payload['source_offset'])
        seen[where] += 1
        want = expected.get(payload['source_offset']) or expected.get(payload['source_event_id'])
        if want is None:
            problems.append(f'{name}: unexpected DLQ record for offset {payload["source_offset"]}')
            continue
        code, attempt, correlation = want
        got = (payload['failure_code'], payload['attempt'])
        if got != (code, attempt):
            problems.append(f'{name}: offset {payload["source_offset"]} in the DLQ as {got}, expected {(code, attempt)}')
        if correlation is not None and failed['correlation_id'] != correlation:
            problems.append(f'{name}: offset {payload["source_offset"]} lost its correlation ID')
    twice = [where for where, count in seen.items() if count > 1]
    if twice:
        problems.append(f'{name}: source records in the DLQ more than once: {twice}')
    if len(seen) != len(expected):
        problems.append(f'{name}: {len(seen)} source records in the DLQ, expected {len(expected)}')


def replay_notifications(kafka, bootstrap, reader, *, policy, sleep, rand, idle_seconds, log=print):
    """Produce notification_records(), then the three runs. Returns the problems found."""
    sent = notification_records()
    confirmed = runner.send(runner.producer(kafka, bootstrap), [(SOURCE, k, v) for _, k, v in sent])
    if len(confirmed) != len(sent):
        return [f'only {len(confirmed)} of {len(sent)} attendance.generated records confirmed']
    problems, faults, waits, alerts = [], FaultyStore({FLAKY: 2, DOWN: None}), [], []
    with tempfile.TemporaryDirectory() as tmp:
        conn = store.connect(str(Path(tmp) / 'notifications.db'))
        try:
            for name, from_beginning, fix, expected, notifications in NOTIFICATION_RUNS:
                if fix:
                    faults.fix()
                stats = runner.run(kafka, bootstrap, conn, idle_seconds=idle_seconds, from_beginning=from_beginning,
                                   log=lambda line: None, policy=policy, rand=rand, alert=alerts.append,
                                   sleep=lambda seconds: waits.append(seconds) or sleep(seconds), handle=faults)
                state = notification_state(conn, reader)
                log(f'notifications {name}: {stats} -> {state}')
                if stats != expected:
                    problems.append(f'notifications {name}: outcomes {stats}, expected {expected}')
                want = {'requests': notifications, 'statuses': ['sent'], 'inbox': notifications,
                        'receipts per event': 1, 'quarantined': 1, 'dead letters': 2,
                        REQUESTED: notifications, DELIVERY_DLQ: 0}
                if state != want:
                    problems.append(f'notifications {name}: state {state}, expected {want}')
                check_trace(f'notifications {name}', reader.records(DISPATCH_DLQ), NOTIFICATION_DLQ, problems)
        finally:
            conn.close()
    # Two retries for the flaky finalization, three for the one down until fixed.
    if len(waits) != 5:
        problems.append(f'notifications: {len(waits)} backoff waits, expected 5')
    if len(alerts) != 1:
        problems.append(f'notifications: {len(alerts)} alerts, expected 1 (the exhausted record)')
    return problems


# ---------------------------------------------------------------- recognition

PHOTOS = {'ok': 'synthetic-photo-ok', 'flaky': 'synthetic-photo-flaky', 'down': 'synthetic-photo-down'}


def replay_recognition(broker, *, policy, sleep, rand, log=print):
    """Uploads, duplicates and poison records through the recognition stand-in, a restart, and
    an operator replay once storage is fixed. Returns the problems found."""
    storage = pipeline.StorageStub(fetch_failures={PHOTOS['flaky']: 2, PHOTOS['down']: None})
    outbox = pipeline.Outbox()
    coordinator = pipeline.UploadCoordinator(storage, outbox)
    seen, waits, alerts = [], [], []
    from services.recognition.worker import RecognitionWorker, process_message
    # The stand-in bytes are not a real photo: skip decoding, as storage_kafka_ai.py does.
    worker = RecognitionWorker(storage, lambda content: seen.append(content) or 'completed',
                               actor=pipeline.RECOGNIZER, decoder=lambda image: image)
    problems = []
    for name, photo_id in PHOTOS.items():
        result = coordinator.upload(pipeline.BINDING, photo_id, pipeline.CONTENT,
                                    correlation_id=f'synthetic-correlation-{name}')
        if result.state != 'stored':
            problems.append(f'upload {name}: {result.state}')
    originals = {row['key'].decode(): (pipeline.PHOTO, row['key'], row['value']) for row in outbox.rows}
    if outbox.publish(broker) != len(PHOTOS):
        return problems + ['not every photo.stored record was confirmed']
    other = json.loads(originals[PHOTOS['ok']][2])
    other['event_id'] = 'synthetic-photo-stored-other'
    other['payload']['roster_version'] = 2
    invalid = (FIXTURES / 'invalid/photo.stored.missing-correlation.json').read_bytes()
    invalid_id = json.loads(invalid)['event_id']
    extra = [originals[PHOTOS['ok']], originals[PHOTOS['flaky']],             # duplicates
             (pipeline.PHOTO, *events.encode(pipeline.PHOTO, other)),          # same photo, other content
             (pipeline.PHOTO, PHOTOS['ok'].encode(), b'{"event_id": "synthetic-broken"'),
             (pipeline.PHOTO, json.loads(invalid)['payload']['photo_id'].encode(), invalid)]
    if len(broker.send(extra)) != len(extra):
        return problems + ['not every replayed photo.stored record was confirmed']

    class Delivery:
        def publish(self, records):
            return len(broker.send(records)) == len(records)

        def commit(self, message):
            broker.commit(message)

    def recognize(name, expected):
        stats = {'completed': 0, 'duplicate': 0, 'conflict': 0, 'rejected': 0}
        for message in broker.consume(pipeline.PHOTO, pipeline.GROUP):
            decision = process_message(worker, Delivery(), message, policy=policy, rand=rand,
                                       sleep=lambda seconds: waits.append(seconds) or sleep(seconds),
                                       log=lambda line: None, alert=alerts.append)
            stats[decision.kind] += 1
        log(f'recognition {name}: {stats}')
        if stats != expected:
            problems.append(f'recognition {name}: {stats}, expected {expected}')
    recognize('first run', {'completed': 2, 'duplicate': 2, 'conflict': 1, 'rejected': 3})
    recognize('restart', {'completed': 0, 'duplicate': 0, 'conflict': 0, 'rejected': 0})
    storage.fetch_failures.clear()  # The cause is fixed; an operator replays the original records.
    if len(broker.send([originals[PHOTOS['down']], originals[PHOTOS['ok']]])) != 2:
        return problems + ['the operator replay was not confirmed']
    recognize('cause fixed, operator replay', {'completed': 1, 'duplicate': 1, 'conflict': 0, 'rejected': 0})

    results = [json.loads(value) for _, value in broker.records(pipeline.RESULT)]
    correlations = sorted(r['correlation_id'] for r in results)
    log(f'recognition records: recognition.completed={len(results)} dlq={len(broker.records(PHOTO_DLQ))}')
    if correlations != sorted(f'synthetic-correlation-{name}' for name in PHOTOS):
        problems.append(f'recognition.completed correlations {correlations}, expected one per photo')
    if len(seen) != len(PHOTOS):
        problems.append(f'recognizer ran {len(seen)} times, expected once per photo')
    # Keyed by source event ID: photo.stored has six partitions, so offsets are not fixed.
    ok_event = json.loads(originals[PHOTOS['ok']][2])['event_id']
    down_event = json.loads(originals[PHOTOS['down']][2])['event_id']
    by_event = {other['event_id']: ('schema_invalid', 1, 'synthetic-correlation-ok'),
                invalid_id: ('schema_invalid', 1, None),
                down_event: ('dependency_unavailable', 4, 'synthetic-correlation-down')}
    dlq = broker.records(PHOTO_DLQ)
    malformed = [v for _, v in dlq if json.loads(v)['payload']['source_event_id'] is None]
    if [json.loads(v)['payload']['failure_code'] for v in malformed] != ['malformed']:
        problems.append('recognition: the malformed record is not in the DLQ exactly once')
    check_trace('recognition', [(k, v) for k, v in dlq if json.loads(v)['payload']['source_event_id']],
                by_event, problems)
    if ok_event in by_event:
        problems.append('recognition: a valid photo reached the DLQ')
    if len(waits) != 5:
        problems.append(f'recognition: {len(waits)} backoff waits, expected 5')
    # S04-03: the worker alerts on a recovery after retries (flaky), when storage outlasts every
    # retry (down), and on each confirmed DLQ hand-off (down, conflict, malformed, invalid).
    kinds = sorted('recovered' if 'recovered after' in a else 'exhausted' if 'retries exhausted' in a
                   else 'dlq' if 'sent to the DLQ' in a else 'other' for a in alerts)
    if kinds != ['dlq'] * 4 + ['exhausted', 'recovered']:
        problems.append(f'recognition: alerts {kinds}, expected 4 dlq, 1 exhausted, 1 recovered')
    return problems


# ---------------------------------------------------------------- the check

def used_topics(reader):
    return [f'{topic} already holds records; use a fresh broker' for topic in TOPICS if reader.records(topic)]


def replay(kafka, bootstrap, broker, *, policy=retry.DEFAULT, sleep=time.sleep, rand=random.random,
           idle_seconds=5, log=print):
    """Both scenarios on one broker: `kafka` for the notifications runner, `broker` (send,
    consume, commit, records) for recognition and for reading topics back."""
    return (used_topics(broker)
            or replay_notifications(kafka, bootstrap, broker, policy=policy, sleep=sleep, rand=rand,
                                    idle_seconds=idle_seconds, log=log)
            + replay_recognition(broker, policy=policy, sleep=sleep, rand=rand, log=log))


def check_broker(kafka, bootstrap):
    import broker_check
    broker_check.wait_for_broker(kafka, bootstrap)
    broker_check.apply_topics(kafka, kafka.admin.AdminClient({'bootstrap.servers': bootstrap, **broker_check.QUIET}))
    broker = pipeline.ConfluentBroker(kafka, bootstrap)
    try:
        return replay(kafka, bootstrap, broker, policy=QUICK)
    finally:
        broker.close()


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--bootstrap', help='an existing, empty broker instead of a throwaway one')
    parser.add_argument('--write-synthetic-records', action='store_true',
                        help='required with --bootstrap: the check leaves synthetic records in its topics')
    args = parser.parse_args(argv)
    if args.bootstrap and not args.write_synthetic_records:
        parser.error('--bootstrap writes synthetic records into the catalogue topics; '
                     'add --write-synthetic-records if that broker is disposable')
    try:
        import confluent_kafka as kafka
        import confluent_kafka.admin  # noqa: F401
    except ImportError:
        raise SystemExit('FAIL: confluent-kafka is not installed; run: '
                         'python3 -m pip install --require-hashes -r tests/kafka/requirements.lock')
    if args.bootstrap:
        problems = check_broker(kafka, args.bootstrap)
    else:
        import broker_check
        name, bootstrap = broker_check.start_broker()
        try:
            problems = check_broker(kafka, bootstrap)
        finally:
            broker_check.stop_broker(name)
    if problems:
        print('FAIL:\n  ' + '\n  '.join(problems), file=sys.stderr)
        return 1
    print('status=ok notifications=3 recognition.completed=3 dlq.notifications=3 dlq.recognition=4')
    return 0


if __name__ == '__main__':
    sys.exit(main())
