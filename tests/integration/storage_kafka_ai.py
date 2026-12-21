"""S02-14 Storage -> Kafka -> AI integration contract test.

    python3 tests/integration/storage_kafka_ai.py
    python3 tests/integration/storage_kafka_ai.py --bootstrap localhost:9092 --write-synthetic-records

A synthetic upload is replayed from storage, through a broker, to recognition:

1. The upload stand-in checks the session binding, writes the photo to private storage and
   confirms the write (the returned reference names the requested object, its ETag is the
   MD5 of the bytes sent, and the object reads back unchanged). Only then does it put a
   `photo.stored` event in its outbox (S01-08: "after confirmed private Swift storage").
   Any storage error, or a write it cannot confirm, ends the upload as failed with nothing
   in the outbox, so a failed upload never produces `photo.stored`.
2. The outbox is published; a row stays unpublished until the broker confirms it.
3. The recognition stand-in consumes `photo.stored` with the S02-11 consumer-side check,
   reads the photo from storage as its own worker identity, calls a stub recognizer and
   publishes `recognition.completed` with the upload's correlation ID. Its offset is
   committed only after the result (or the DLQ record) is confirmed.

These are test stand-ins at the service boundaries, not the attendance upload endpoint
(S02-08) or the recognition worker (S02-12). Since S03-05 the recognition stand-in retries a
storage failure with the shared policy (scripts/kafka/retry.py) before the DLQ. Storage is
the S01-10 in-memory local Swift adapter; recognition returns a fixed outcome, no model runs.

Offline, `FakeBroker` stands in for Kafka (tests/test_storage_kafka_ai.py). Run as a script,
the same scenario runs against a throwaway broker from the pinned image (the S02-11 helper),
which is removed afterwards.
"""
from dataclasses import dataclass, replace
from hashlib import md5, sha256
import importlib.util
from pathlib import Path
import random
import struct
import sys
import time
import uuid
import zlib

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts/kafka'))
import events  # noqa: E402
import retry  # noqa: E402
from jsonschema import ValidationError  # noqa: E402


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


swift = _load('cirrus_local_swift', ROOT / 'infrastructure/swift/local_adapter.py')

PHOTO, RESULT = 'photo.stored', 'recognition.completed'
GROUP = events.topic_entry(PHOTO)['consumer_group']
CONTAINER = 'synthetic-private'
UPLOADER = 'synthetic-attendance-worker'
RECOGNIZER = 'synthetic-recognition-worker'
RETENTION_SECONDS = 3600
PLACEHOLDER_ETAG = '0' * 32


class DeliveryFailed(RuntimeError):
    """The broker did not confirm a record; the consumed offset stays uncommitted."""


class CommitFailed(RuntimeError):
    pass


# ---------------------------------------------------------------- storage stub

class StorageStub:
    """Private storage for the test: the S01-10 local Swift adapter, plus faults injected per
    object ID. `faults` maps object_id to one of FAULTS. As with a Swift GET, `fetch` reads by
    container and object name; the ETag in the reference is not what selects the object.

    Faults: unavailable, timeout and denied raise; truncated stores fewer bytes; wrong_etag
    reports another ETag; corrupted stores other bytes but reports the ETag of the bytes sent;
    wrong_object stores under another name and returns that reference;
    no_reference returns nothing; lost_after_write acknowledges, then the object is gone;
    readback_timeout and readback_unavailable store the object, then the uploader's read-back
    raises TimeoutError or ConnectionError (as a network client would).

    `fetch_failures` (S03-05) maps object_id to how many recognition reads of it raise
    ConnectionError before storage answers again; None means it never does."""
    FAULTS = ('unavailable', 'timeout', 'denied', 'truncated', 'wrong_etag', 'corrupted',
              'wrong_object', 'no_reference', 'lost_after_write', 'readback_timeout',
              'readback_unavailable')
    READBACK_ERRORS = {'readback_timeout': TimeoutError, 'readback_unavailable': ConnectionError}

    def __init__(self, *, faults=None, clock=time.time, fetch_failures=None):
        unknown = set((faults or {}).values()) - set(self.FAULTS)
        if unknown:
            raise ValueError(f'unknown storage faults: {sorted(unknown)}')
        self.adapter = swift.LocalSwiftAdapter(clock=clock)
        self.faults = dict(faults or {})
        self.fetch_failures = dict(fetch_failures or {})
        self.writes = []   # object IDs that reached upload()
        self.reads = []    # (object_id, actor) for every fetch
        self._refs = {}    # (container, object_id) -> ObjectRef of objects actually written

    def upload(self, *, container, object_id, content, actor, retention_seconds, readers=()):
        self.writes.append(object_id)
        fault = self.faults.get(object_id)
        if fault == 'unavailable':
            raise ConnectionError('synthetic storage outage')
        if fault == 'timeout':
            raise TimeoutError('synthetic storage timeout')
        if fault == 'denied':
            raise swift.AccessDenied('synthetic write denied')
        name = f'{object_id}-other' if fault == 'wrong_object' else object_id
        written = {'truncated': content[:-1], 'corrupted': bytes(reversed(content))}.get(fault, content)
        ref = self.adapter.upload(container=container, object_id=name, content=written, actor=actor,
                                  retention_seconds=retention_seconds, readers=readers)
        self._refs[(container, name)] = ref
        if fault == 'lost_after_write':
            self.adapter.delete(ref, actor=actor)
        if fault == 'wrong_etag':
            return replace(ref, etag=PLACEHOLDER_ETAG)
        if fault == 'corrupted':
            return replace(ref, etag=md5(content, usedforsecurity=False).hexdigest())
        if fault == 'no_reference':
            return None
        return ref

    def fetch(self, ref, *, actor):
        self.reads.append((ref.object_id, actor))
        error = self.READBACK_ERRORS.get(self.faults.get(ref.object_id))
        if error is not None and actor == UPLOADER:
            raise error(f'synthetic storage read-back {error.__name__}')
        if actor != UPLOADER and ref.object_id in self.fetch_failures:
            left = self.fetch_failures[ref.object_id]
            if left is None or left > 0:
                if left is not None:
                    self.fetch_failures[ref.object_id] = left - 1
                raise ConnectionError('synthetic storage outage')
        stored = self._refs.get((ref.container, ref.object_id))
        if stored is None:
            raise swift.ObjectNotFound('object not found')
        return self.adapter.fetch(stored, actor=actor)

    def resolve(self, object_ref):
        """The reference for an event's container/object_id/etag. An ETag that does not match
        the object written under that name is not found."""
        ref = self._refs.get((object_ref['container'], object_ref['object_id']))
        if ref is None or ref.etag != object_ref['etag']:
            raise swift.ObjectNotFound('no stored object matches this reference')
        return ref


# ---------------------------------------------------------------- upload side

@dataclass(frozen=True)
class Upload:
    photo_id: str
    state: str              # 'stored' or 'failed'
    failure: str | None = None


class Outbox:
    """In-memory stand-in for the attendance outbox: rows keep the exact key and bytes and are
    marked published only for the records the broker confirmed."""

    def __init__(self):
        self.rows = []

    def add(self, topic, key, value):
        self.rows.append({'topic': topic, 'key': key, 'value': value, 'published': False})

    def unpublished(self):
        return [row for row in self.rows if not row['published']]

    def publish(self, broker):
        rows = self.unpublished()
        if not rows:
            return 0
        confirmed = broker.send([(r['topic'], r['key'], r['value']) for r in rows])
        for index in confirmed:
            rows[index]['published'] = True
        return len(confirmed)


class UploadCoordinator:
    """Test stand-in for attendance's photo upload path (the real endpoint is S02-08)."""

    def __init__(self, storage, outbox, *, now=events.utc_now, make_id=events.new_id):
        self.storage, self.outbox, self.now, self.make_id = storage, outbox, now, make_id

    def upload(self, binding, photo_id, content, *, correlation_id):
        try:
            # The binding and IDs are checked before anything is written.
            events.encode(PHOTO, self._event(binding, photo_id, correlation_id, PLACEHOLDER_ETAG))
        except (ValidationError, KeyError, TypeError):
            return Upload(photo_id, 'failed', 'invalid_binding')
        try:
            ref = self.storage.upload(container=CONTAINER, object_id=photo_id, content=content, actor=UPLOADER,
                                      retention_seconds=RETENTION_SECONDS, readers=(RECOGNIZER,))
        except Exception:  # Any storage error: nothing was confirmed, so nothing is announced.
            return Upload(photo_id, 'failed', 'storage_failed')
        if not self._confirmed(ref, photo_id, content):
            # An unconfirmed object is not announced; its retention removes it.
            return Upload(photo_id, 'failed', 'storage_unconfirmed')
        self.outbox.add(PHOTO, *events.encode(PHOTO, self._event(binding, photo_id, correlation_id, ref.etag)))
        return Upload(photo_id, 'stored')

    def _confirmed(self, ref, photo_id, content):
        if not isinstance(ref, swift.ObjectRef):
            return False
        if (ref.container, ref.object_id) != (CONTAINER, photo_id):
            return False
        # Swift ETags are MD5 values: an object integrity check, not a security signature.
        if ref.etag != md5(content, usedforsecurity=False).hexdigest():
            return False
        try:
            return self.storage.fetch(ref, actor=UPLOADER) == content
        # A read-back that times out or loses its connection confirms nothing either.
        except (swift.SwiftAdapterError, OSError):
            return False

    def _event(self, binding, photo_id, correlation_id, etag):
        return {
            'event_id': self.make_id(),
            'event_type': PHOTO,
            'schema_version': '1.0.0',
            'correlation_id': correlation_id,
            'occurred_at': self.now(),
            'payload': {
                'session_id': binding['session_id'],
                'module_id': binding['module_id'],
                'snapshot_id': binding['snapshot_id'],
                'roster_version': binding['roster_version'],
                'photo_id': photo_id,
                'object_ref': {'container': CONTAINER, 'object_id': photo_id, 'etag': etag},
            },
        }


# ---------------------------------------------------------------- recognition side

@dataclass(frozen=True)
class Outcome:
    kind: str                     # 'completed', 'duplicate', 'conflict' or 'rejected'
    records: tuple = ()           # (topic, key, value) to publish before the offset is committed
    photo_id: str | None = None
    digest: str | None = None
    failure_code: str | None = None


def _digest(payload):
    return sha256(events.compact(payload)).hexdigest()


class RecognitionStub:
    """Test stand-in for the recognition worker's `photo.stored` consumer (the real one is
    S02-12). `recognize` is the stub recognizer: photo bytes in, an outcome enum out."""

    def __init__(self, storage, *, recognize=lambda content: 'completed', now=events.utc_now,
                 make_id=events.new_id):
        self.storage, self.recognize, self.now, self.make_id = storage, recognize, now, make_id
        self.jobs = {}   # photo_id -> digest of the photo.stored payload that created the job

    def handle(self, message, attempt=1):
        """Decide what one record leads to. Changes nothing: `remember` records the job once
        the records are confirmed. A storage failure raises retry.Transient; run_recognition
        retries it and calls `exhausted` when every attempt failed."""
        position = {'partition': message.partition(), 'offset': message.offset(), 'attempt': attempt}
        checked = events.check_record(PHOTO, message.key(), message.value(), now=self.now,
                                      make_id=self.make_id, **position)
        if isinstance(checked, events.Rejected):
            return self._dead_letter(checked.dlq_event, checked.failure_code)
        event = checked.event
        payload = event['payload']
        digest = _digest(payload)
        known = self.jobs.get(payload['photo_id'])
        if known is not None:
            # One logical job per photo (S01-08). The same photo with other content is not reprocessed.
            if known == digest:
                return Outcome('duplicate', photo_id=payload['photo_id'])
            failed = events.dlq_event(PHOTO, event, 'schema_invalid', now=self.now,
                                      make_id=self.make_id, **position)
            dead_letter = self._dead_letter(failed, 'schema_invalid')
            return Outcome('conflict', dead_letter.records, photo_id=payload['photo_id'],
                           failure_code='schema_invalid')
        try:
            ref = self.storage.resolve(payload['object_ref'])
            content = self.storage.fetch(ref, actor=RECOGNIZER)
        except (swift.SwiftAdapterError, OSError, ValueError) as error:
            if isinstance(error, (swift.InvalidObject, swift.RetentionExpired, swift.AccessDenied,
                                  PermissionError, ValueError)):
                # Another attempt cannot fix it: the DLQ now, as the worker does.
                failed = events.dlq_event(PHOTO, event, 'dependency_unavailable', now=self.now,
                                          make_id=self.make_id, **position)
                return self._dead_letter(failed, 'dependency_unavailable')
            # Swift is eventually consistent and can be briefly down: retried, then the DLQ.
            raise retry.Transient('photo not readable from storage') from error
        completed = {
            'event_id': self.make_id(),
            'event_type': RESULT,
            'schema_version': '1.0.0',
            'correlation_id': event['correlation_id'],
            'occurred_at': self.now(),
            'payload': {
                'result_id': self.make_id(),
                'job_id': self.make_id(),
                'session_id': payload['session_id'],
                'snapshot_id': payload['snapshot_id'],
                'roster_version': payload['roster_version'],
                'outcome': self.recognize(content),
            },
        }
        return Outcome('completed', ((RESULT, *events.encode(RESULT, completed)),),
                       photo_id=payload['photo_id'], digest=digest)

    def exhausted(self, message, attempts, failure_code):
        """The DLQ record for a photo.stored whose every attempt failed transiently."""
        checked = events.check_record(PHOTO, message.key(), message.value(), partition=message.partition(),
                                      offset=message.offset(), now=self.now, make_id=self.make_id)
        failed = events.dlq_event(PHOTO, checked.event, failure_code, partition=message.partition(),
                                  offset=message.offset(), attempt=attempts, now=self.now, make_id=self.make_id)
        return self._dead_letter(failed, failure_code)

    def remember(self, outcome):
        if outcome.kind == 'completed':
            self.jobs[outcome.photo_id] = outcome.digest

    @staticmethod
    def _dead_letter(failed, code):
        dlq = events.topic_entry(PHOTO)['dlq']
        return Outcome('rejected', ((dlq, None, events.compact(failed)),), failure_code=code)


def run_recognition(broker, stub, *, log=lambda line: None, policy=retry.DEFAULT, sleep=time.sleep,
                    rand=random.random):
    """Consume photo.stored as the recognition group. Each record's offset is committed only
    after every record it leads to is confirmed; otherwise DeliveryFailed, nothing committed.
    A transient storage failure is retried with `policy`; after the last attempt the record
    goes to the DLQ as `dependency_unavailable` with the real attempt count (counted as rejected)."""
    stats = {'completed': 0, 'duplicate': 0, 'conflict': 0, 'rejected': 0}
    for message in broker.consume(PHOTO, GROUP):
        result = retry.attempt(lambda n: stub.handle(message, attempt=n), policy, sleep=sleep, rand=rand,
                               on_retry=lambda n, error, wait: log(f'group={GROUP} offset={message.offset()} '
                                                                   f'retry after attempt {n} in {wait:.2f} s'))
        outcome = (result.value if isinstance(result, retry.Done)
                   else stub.exhausted(message, result.attempts, result.failure_code))
        if outcome.records and len(broker.send(list(outcome.records))) != len(outcome.records):
            raise DeliveryFailed(f'{GROUP}: offset {message.offset()} left uncommitted, '
                                 f'{outcome.kind} records not confirmed')
        stub.remember(outcome)
        broker.commit(message)
        stats[outcome.kind] += 1
        code = f' code={outcome.failure_code}' if outcome.failure_code else ''
        log(f'group={GROUP} offset={message.offset()} outcome={outcome.kind}{code}')
    return stats


# ---------------------------------------------------------------- brokers

class FakeMessage:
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


class FakeBroker:
    """In-memory Kafka for the offline tests: the catalogue topics and partition counts, no
    auto-create, per-group committed offsets. `refuse` holds topics whose records are not
    confirmed (and not stored), as when the broker is down for them."""

    def __init__(self, *, refuse=()):
        self.partitions = {name: [[] for _ in range(count)] for name, count in events.topic_specs()}
        self.committed = {}
        self.refuse = set(refuse)

    def send(self, records):
        confirmed = []
        for index, (topic, key, value) in enumerate(records):
            if topic not in self.partitions or topic in self.refuse:
                continue
            parts = self.partitions[topic]
            # crc32, not Kafka's murmur2: only "same key, same partition" matters here.
            parts[zlib.crc32(key) % len(parts) if key else 0].append((key, value))
            confirmed.append(index)
        return confirmed

    def consume(self, topic, group):
        """Each partition from the group's committed offset. As in Kafka, the read position
        moves on whether or not the record is committed; a new consume starts from the commit."""
        self._group = group
        for partition, rows in enumerate(self.partitions[topic]):
            offset = self.committed.get((group, topic, partition), 0)
            while offset < len(rows):
                yield FakeMessage(topic, partition, offset, *rows[offset])
                offset += 1

    def commit(self, message):
        self.committed[(self._group, message.topic(), message.partition())] = message.offset() + 1

    def records(self, topic):
        return [row for rows in self.partitions[topic] for row in rows]


class ConfluentBroker:
    """The same interface over a real broker with confluent-kafka."""
    QUIET = {'log_level': 3}
    FLUSH_SECONDS = 30

    def __init__(self, kafka, bootstrap, *, idle_seconds=5, assign_seconds=60):
        self.kafka, self.bootstrap, self.idle_seconds = kafka, bootstrap, idle_seconds
        self.assign_seconds = assign_seconds
        self._producer = None
        self._consumer = None

    def send(self, records):
        if self._producer is None:
            # The producer settings the services will use (S02-11).
            self._producer = self.kafka.Producer({'bootstrap.servers': self.bootstrap, 'acks': 'all',
                                                  'enable.idempotence': True, **self.QUIET})
        confirmed = []

        def report(index):
            return lambda error, _message: error is None and confirmed.append(index)
        for index, (topic, key, value) in enumerate(records):
            self._producer.produce(topic, key=key, value=value, on_delivery=report(index))
        self._producer.flush(self.FLUSH_SECONDS)
        return sorted(confirmed)

    def consume(self, topic, group):
        """Records not yet committed by the group, until none arrives for idle_seconds after
        the partitions are assigned. No assignment within assign_seconds stops the check."""
        c = self.kafka.Consumer({'bootstrap.servers': self.bootstrap, 'group.id': group,
                                 'enable.auto.commit': False, 'auto.offset.reset': 'earliest', **self.QUIET})
        assigned_at = []
        c.subscribe([topic], on_assign=lambda _c, _p: assigned_at.append(time.monotonic()))
        self._consumer = c
        last = None
        subscribed = time.monotonic()
        try:
            while True:
                message = c.poll(0.5)
                if message is None:
                    if not assigned_at and time.monotonic() - subscribed >= self.assign_seconds:
                        raise RuntimeError(f'{group}: no partitions assigned within '
                                           f'{self.assign_seconds} s')
                    last = last or (assigned_at[0] if assigned_at else None)
                    if last is not None and time.monotonic() - last >= self.idle_seconds:
                        return
                    continue
                if message.error():
                    raise RuntimeError(f'{group}: consume error {message.error().code()}')
                last = time.monotonic()
                yield message
        finally:
            self._consumer = None
            c.close()

    def commit(self, message):
        """Commit one record and wait; anything but exactly offset + 1 without error stops."""
        expected = [(message.topic(), message.partition(), message.offset() + 1, None)]
        try:
            results = self._consumer.commit(message=message, asynchronous=False)
        except Exception as error:
            raise CommitFailed(f'offset {message.offset()} not committed: {error}') from error
        if [(tp.topic, tp.partition, tp.offset, tp.error) for tp in results or []] != expected:
            raise CommitFailed(f'offset {message.offset()} not committed as expected')

    def records(self, topic):
        """Every record the topic holds, read from the low to the high watermark."""
        c = self.kafka.Consumer({'bootstrap.servers': self.bootstrap, 'group.id': f'cirrus-read-{uuid.uuid4().hex}',
                                 'enable.auto.commit': False, **self.QUIET})
        try:
            ends, starts = {}, []
            for p in c.list_topics(topic, timeout=10).topics[topic].partitions:
                low, high = self._watermarks(c, topic, p)
                if high > low:
                    ends[p] = high
                    starts.append(self.kafka.TopicPartition(topic, p, low))
            found = []
            if not starts:
                return found
            c.assign(starts)
            deadline = time.monotonic() + 60
            while ends and time.monotonic() < deadline:
                message = c.poll(0.5)
                if message is None:
                    continue
                if message.error():
                    raise RuntimeError(f'{topic}: consume error {message.error().code()}')
                found.append((message.key(), message.value()))
                if message.offset() + 1 >= ends.get(message.partition(), 0):
                    ends.pop(message.partition(), None)
            if ends:
                raise RuntimeError(f'{topic}: not every record was read back within 60 s')
            return found
        finally:
            c.close()

    def _watermarks(self, c, topic, partition, attempts=30):
        """Low and high watermarks. Just after a topic is created a client can still see an
        old leader or none; those errors (and others the client marks retriable) are tried
        again for up to `attempts` seconds. librdkafka does not mark NOT_LEADER_FOR_PARTITION
        retriable here."""
        settling = {getattr(self.kafka.KafkaError, name, None) for name in
                    ('NOT_LEADER_FOR_PARTITION', 'LEADER_NOT_AVAILABLE', 'UNKNOWN_TOPIC_OR_PART')} - {None}
        for attempt in range(attempts):
            try:
                return c.get_watermark_offsets(self.kafka.TopicPartition(topic, partition), timeout=10)
            except self.kafka.KafkaException as error:
                cause = error.args[0]
                if attempt == attempts - 1 or not (cause.retriable() or cause.code() in settling):
                    raise
                time.sleep(1)

    def close(self):
        if self._producer is not None:
            self._producer.flush(self.FLUSH_SECONDS)


# ---------------------------------------------------------------- the replayed upload

BINDING = {'session_id': 'synthetic-session', 'module_id': 'synthetic-module',
           'snapshot_id': 'synthetic-roster', 'roster_version': 1}
def _png_chunk(kind, data):
    return (struct.pack('>I', len(data)) + kind + data
            + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF))


# The worker now rejects non-image payloads before calling its recognizer. This
# deterministic 1x1 PNG remains a synthetic stand-in, not a person photograph.
CONTENT = (b'\x89PNG\r\n\x1a\n'
           + _png_chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
           + _png_chunk(b'IDAT', zlib.compress(b'\0\x22\x66\xaa'))
           + _png_chunk(b'IEND', b''))
STORED = 'synthetic-photo-ok'


def uploads():
    """(case, binding, photo_id, content, expected state). One upload succeeds; every other
    one fails before or during storage, or its write cannot be confirmed."""
    cases = [('stored', BINDING, STORED, CONTENT, 'stored')]
    cases += [(f'storage {fault}', BINDING, f'synthetic-photo-{fault.replace("_", "-")}', CONTENT, 'failed')
              for fault in StorageStub.FAULTS]
    cases += [
        ('empty content', BINDING, 'synthetic-photo-empty', b'', 'failed'),
        ('same photo again (object exists)', BINDING, STORED, CONTENT, 'failed'),
        ('invalid session binding', {**BINDING, 'session_id': 'not a valid id'}, 'synthetic-photo-binding',
         CONTENT, 'failed'),
    ]
    return cases


def storage_faults():
    return {f'synthetic-photo-{fault.replace("_", "-")}': fault for fault in StorageStub.FAULTS}


def replay(broker, *, log=print, now=events.utc_now, make_id=events.new_id, worker_factory=None):
    """Every upload in uploads(), the outbox published, recognition run twice (the second run
    reads nothing). Returns the differences from the expected result; empty when it passed."""
    storage = StorageStub(faults=storage_faults())
    outbox = Outbox()
    coordinator = UploadCoordinator(storage, outbox, now=now, make_id=make_id)
    seen = []
    stub = (worker_factory(storage, lambda content: seen.append(content) or 'completed', now, make_id)
            if worker_factory else RecognitionStub(storage, recognize=lambda content: seen.append(content)
                                                   or 'completed', now=now, make_id=make_id))
    problems = []
    for index, (case, binding, photo_id, content, expected) in enumerate(uploads(), start=1):
        result = coordinator.upload(binding, photo_id, content, correlation_id=f'synthetic-correlation-{index}')
        log(f'upload={case} state={result.state} failure={result.failure}')
        if result.state != expected:
            problems.append(f'{case}: upload {result.state}, expected {expected}')
    log(f'outbox rows={len(outbox.rows)} published={outbox.publish(broker)}')
    for name, expected in (('first run', {'completed': 1, 'duplicate': 0, 'conflict': 0, 'rejected': 0}),
                           ('restart', {'completed': 0, 'duplicate': 0, 'conflict': 0, 'rejected': 0})):
        stats = run_worker(broker, stub, log=log) if worker_factory else run_recognition(broker, stub, log=log)
        log(f'recognition {name}: {stats}')
        if stats != expected:
            problems.append(f'recognition {name}: {stats}, expected {expected}')
    stored = broker.records(PHOTO)
    results = broker.records(RESULT)
    dlq = broker.records(events.topic_entry(PHOTO)['dlq'])
    log(f'records photo.stored={len(stored)} recognition.completed={len(results)} dlq={len(dlq)}')
    problems += check_records(stored, results, dlq, seen)
    return problems


def stored_correlation():
    """The correlation ID replay() gives the one upload expected to succeed."""
    index = next(i for i, case in enumerate(uploads(), start=1) if case[4] == 'stored')
    return f'synthetic-correlation-{index}'


def check_records(stored, results, dlq, seen):
    """Exactly one photo.stored (the confirmed upload) and one recognition.completed, both
    carrying the correlation ID and binding the upload was made with; recognition read the
    bytes that were uploaded."""
    problems = []
    correlation = stored_correlation()
    keys = [key for key, _ in stored]
    if keys != [STORED.encode()]:
        problems.append(f'photo.stored keys {keys}, expected only {STORED!r}')
        return problems
    event = events.check_record(PHOTO, *stored[0], partition=0, offset=0)
    if not isinstance(event, events.Accepted):
        return problems + ['photo.stored record does not pass the consumer check']
    ref = event.event['payload']['object_ref']
    if ref != {'container': CONTAINER, 'object_id': STORED, 'etag': md5(CONTENT, usedforsecurity=False).hexdigest()}:
        problems.append(f'photo.stored object_ref {ref} is not the confirmed object')
    if CONTENT in stored[0][1]:
        problems.append('photo.stored carries the photo bytes')
    if event.event['correlation_id'] != correlation:
        problems.append('photo.stored correlation ID is not the upload\'s')
    for field, value in {**BINDING, 'photo_id': STORED}.items():
        if event.event['payload'][field] != value:
            problems.append(f'photo.stored {field} differs from the upload')
    if seen != [CONTENT]:
        problems.append(f'recognizer saw {len(seen)} photos, expected the uploaded bytes once')
    if len(results) != 1:
        return problems + [f'{len(results)} recognition.completed records, expected 1']
    completed = events.check_record(RESULT, *results[0], partition=0, offset=0)
    if not isinstance(completed, events.Accepted):
        return problems + ['recognition.completed record does not pass the consumer check']
    payload = completed.event['payload']
    if completed.event['correlation_id'] != correlation:
        problems.append('recognition.completed lost the upload correlation ID')
    for field in ('session_id', 'snapshot_id', 'roster_version'):
        if payload[field] != BINDING[field]:
            problems.append(f'recognition.completed {field} differs from the upload')
    if dlq:
        problems.append(f'{len(dlq)} DLQ records, expected none')
    return problems


def used_topics(broker):
    """The replay counts every record in its topics, so they must start empty."""
    return [f'{topic} already holds records; use a fresh broker'
            for topic in (PHOTO, RESULT, events.topic_entry(PHOTO)['dlq']) if broker.records(topic)]


def check_broker(kafka, bootstrap):
    """Create the catalogue topics, refuse topics that already hold records (the counts would
    be wrong), then replay. Returns the problems found."""
    import broker_check
    broker_check.wait_for_broker(kafka, bootstrap)
    broker_check.apply_topics(kafka, kafka.admin.AdminClient({'bootstrap.servers': bootstrap, **broker_check.QUIET}))
    broker = ConfluentBroker(kafka, bootstrap)
    try:
        return used_topics(broker) or replay(broker, worker_factory=recognition_worker_factory)
    finally:
        broker.close()


def recognition_worker_factory(storage, recognize, now, make_id):
    from services.recognition.worker import RecognitionWorker
    return RecognitionWorker(storage, recognize, now=now, make_id=make_id, actor=RECOGNIZER,
                             decoder=lambda image: image)


def run_worker(broker, worker, *, log=lambda line: None):
    from services.recognition.worker import DeliveryNotConfirmed, process_message

    class Delivery:
        def publish(self, records):
            return len(broker.send(records)) == len(records)

        def commit(self, message):
            broker.commit(message)

    stats = {'completed': 0, 'duplicate': 0, 'conflict': 0, 'rejected': 0}
    for message in broker.consume(PHOTO, GROUP):
        try:
            decision = process_message(worker, Delivery(), message)
        except DeliveryNotConfirmed as error:
            raise DeliveryFailed(str(error)) from error
        stats[decision.kind] += 1
        log(f'group={GROUP} offset={message.offset()} outcome={decision.kind}')
    return stats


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
    print(f'status=ok uploads={len(uploads())} photo.stored=1 recognition.completed=1')
    return 0


if __name__ == '__main__':
    sys.exit(main())
