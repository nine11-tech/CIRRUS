"""S04-03 failure injection: Kafka broker, consumer process and Swift fetch interruptions.

    python3 tests/integration/failure_injection.py

Three kinds of failure are injected into the consumers that exist (the S02-13 notifications
service and the S02-12 recognition worker, both with the S03-05 retry and DLQ code), with
synthetic records only:

1. Kafka broker down while a consumer is processing: the broker container is paused (it
   stops answering) or killed and restarted, right after a record's effect was stored and
   before its output and offset commit reach the broker. A supervisor stands in for the
   Kubernetes restart: when the consumer stops it raises an alert and restarts it with
   backoff.
2. Consumer killed mid-message: the notifications consumer runs as a child process that is
   SIGKILLed after a record's effect, after its outbox was published but before its offset
   commit, and after the broker confirmed the outbox but before that was recorded. The next
   child starts from the last committed offset. The recognition worker keeps its receipts in
   memory (S03-05 gap), so its crash case is simulated in-process and checked for stable IDs.
3. Swift object fetch failing for the recognition worker, through a stub over the S01-10
   local adapter: timeouts, a 503 once, a 503 that lasts until fixed, an object that was
   deleted, and bytes that do not match the ETag.

For each case the check records retries (backoff waits or reads), DLQ records with their
trace, alert lines and the end state, and fails unless every effect happened exactly once,
no valid record reached a DLQ, and every permanent failure is in its DLQ once.

Offline (tests/test_failure_injection.py) the same scenarios run on an in-memory Kafka that
can be taken down, with an injected clock, and the kill is an exception raised at the same
points. Run as a script, a throwaway broker from the pinned image is started, paused and
restarted with `docker`, and removed afterwards.
"""
from dataclasses import dataclass, field
import importlib.util
import json
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import tempfile
import threading
import time
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


reliability = _load('kafka_reliability', 'tests/integration/kafka_reliability.py')
pipeline = reliability.pipeline
handlers, runner, store = reliability.handlers, reliability.runner, reliability.store
events, retry = reliability.events, reliability.retry
from infrastructure.swift import local_adapter as swift  # noqa: E402
from services.recognition import worker as recognition  # noqa: E402

SOURCE, REQUESTED = reliability.SOURCE, reliability.REQUESTED
DISPATCH_DLQ, DELIVERY_DLQ, PHOTO_DLQ = reliability.DISPATCH_DLQ, reliability.DELIVERY_DLQ, reliability.PHOTO_DLQ
RECIPIENT = reliability.RECIPIENT
PREFIX = 's0403'
QUICK = reliability.QUICK          # Consumer retries on a real broker: 0.1 s, 0.5 s, 2.5 s.
# The supervisor stands in for the Kubernetes restart backoff: 2, 4, 8, 16, 16 s.
SUPERVISOR = retry.RetryPolicy(max_attempts=6, base_seconds=2.0, factor=2.0, max_seconds=16.0)
OUTAGE_SECONDS = 10                # How long a paused broker stays paused.
KILL_POINTS = ('after-effect', 'after-outbox', 'before-outbox-mark')


@dataclass
class Row:
    """One injected failure, as the evidence table shows it."""
    scenario: str
    injection: str
    expected: str
    retries: str = ''
    dlq: str = ''
    alerts: list = field(default_factory=list)
    recovery: str = ''
    problems: list = field(default_factory=list)

    def line(self):
        status = 'ok' if not self.problems else 'FAIL'
        return (f'{self.scenario}: {status} | retries: {self.retries} | dlq: {self.dlq} | '
                f'alerts: {len(self.alerts)} | recovery: {self.recovery}')


class Stop(Exception):
    """The consumer stopped with work left (it went idle while the broker was away)."""


def supervise(run_once, *, sleep, rand, alert, log, policy=SUPERVISOR):
    """Call run_once until it returns, restarting it with backoff when it stops. A stop
    raises an alert (in a cluster: the pod restart and its restart count); an idle return
    with work left (Stop) is only logged. Returns (value, restarts)."""
    restarts = []

    def on_retry(n, error, wait):
        restarts.append(n)
        line = f'consumer stopped ({type(error).__name__}: {error}); restart {n} in {wait:.1f} s'
        (log if isinstance(error, Stop) else alert)(line)
    result = retry.attempt(lambda n: run_once(), policy, transient=lambda error: True, sleep=sleep, rand=rand,
                           on_retry=on_retry)
    if isinstance(result, retry.Exhausted):
        raise RuntimeError(f'consumer did not recover after {result.attempts} starts: {result.error}')
    return result.value, len(restarts)


# ---------------------------------------------------------------- an in-memory Kafka that can go down

class _ErrorMessage:
    """What poll returns while every broker is down: an error event, not a record."""
    class _Error:
        def code(self):
            return '_TRANSPORT'

    def error(self):
        return self._Error()


class OutageKafka(reliability.FakeKafka):
    """FakeKafka whose broker can be down: nothing is confirmed, poll returns a transport
    error, and commits fail. `clock` is advanced by the injected sleep; an outage ends once
    it has run for its length (librdkafka would queue and retry instead; the real broker run
    covers that)."""

    def __init__(self):
        super().__init__()
        self.clock, self.down_until = 0.0, None
        kafka, BaseProducer, BaseConsumer = self, self.Producer, self.Consumer

        class Producer(BaseProducer):
            def flush(self, timeout=None):
                if kafka.down:
                    for _topic, _key, _value, callback in self.pending:
                        if callback:
                            callback('_TRANSPORT', None)
                    self.pending = []
                    return 0
                return super().flush(timeout)

        class Consumer(BaseConsumer):
            def poll(self, timeout):
                return _ErrorMessage() if kafka.down else super().poll(timeout)

            def commit(self, message=None, asynchronous=True):
                if kafka.down:
                    raise RuntimeError('KafkaError{code=_TRANSPORT}')
                return super().commit(message=message, asynchronous=asynchronous)
        self.Producer, self.Consumer = Producer, Consumer

    @property
    def down(self):
        return self.down_until is not None and self.clock < self.down_until

    def advance(self, seconds):
        self.clock += seconds

    def send(self, records):
        return [] if self.down else super().send(records)

    def consume(self, topic, group):
        for message in super().consume(topic, group):
            if self.down:
                raise RuntimeError(f'{group}: consume error _TRANSPORT')
            yield message

    def commit(self, message):
        if self.down:
            raise RuntimeError('KafkaError{code=_TRANSPORT}')
        super().commit(message)


class FakeInjector:
    def __init__(self, kafka):
        self.kafka, self.injected = kafka, []

    def outage(self, kind):
        self.injected.append(kind)
        self.kafka.down_until = self.kafka.clock + OUTAGE_SECONDS

    def settle(self):
        self.kafka.down_until = None


class DockerInjector:
    """Pause or kill-and-restart the throwaway broker container. Both return at once; the
    broker comes back in the background, as an outage would end on its own."""

    def __init__(self, name):
        self.name, self.injected, self.threads = name, [], []

    def _docker(self, *args):
        subprocess.run(['docker', *args, self.name], check=True, stdout=subprocess.DEVNULL)

    def outage(self, kind):
        self.injected.append(kind)
        if kind == 'pause':
            self._docker('pause')
            later = threading.Timer(OUTAGE_SECONDS, self._docker, args=('unpause',))
        else:  # SIGKILL, then start again: the restart takes the broker several seconds.
            later = threading.Thread(target=self._docker, args=('restart', '--time', '0'))
        later.start()
        self.threads.append(later)

    def settle(self):
        for thread in self.threads:
            thread.join()


# ---------------------------------------------------------------- Swift fetch faults (recognition)

class SwiftServerError(swift.SwiftAdapterError):
    """What a Swift client raises for a 5xx answer. Stand-in: the local adapter has no HTTP."""

    def __init__(self, status):
        super().__init__(f'synthetic Swift {status}')
        self.status = status


class FaultyFetch(pipeline.StorageStub):
    """The S02-14 storage stub with scripted recognition reads: `script` maps object_id to a
    list of steps used one per read (then storage answers normally), or to one step used on
    every read until fix(). A step is an exception to raise or bytes to return."""

    def __init__(self, script):
        super().__init__()
        self.script = {name: list(plan) if isinstance(plan, list) else plan for name, plan in script.items()}

    def fix(self, object_id):
        self.script.pop(object_id, None)

    def fetch(self, ref, *, actor):
        plan = self.script.get(ref.object_id) if actor == pipeline.RECOGNIZER else None
        if plan is None or plan == []:
            return super().fetch(ref, actor=actor)
        self.reads.append((ref.object_id, actor))
        step = plan.pop(0) if isinstance(plan, list) else plan
        if isinstance(step, BaseException):
            raise step
        return step


def photo(name):
    return f'synthetic-photo-{PREFIX}-{name}'


def correlation(name):
    return f'synthetic-correlation-{PREFIX}-{name}'


# name -> (script for its reads, expected outcome, expected recognition reads on the first pass)
SWIFT_CASES = {
    'timeout': ([TimeoutError('synthetic Swift read timeout')] * 2, 'completed', 3),
    '503-once': ([SwiftServerError(503)], 'completed', 2),
    '503-until-fixed': (SwiftServerError(503), 'dlq dependency_unavailable attempt 4', 4),
    'object-deleted': (None, 'dlq dependency_unavailable attempt 4', 4),
    'wrong-bytes': (b'synthetic bytes that are not the stored photo', 'dlq schema_invalid attempt 1', 1),
}


class Delivery:
    """BrokerDelivery for process_message over a broker with send/commit."""

    def __init__(self, broker):
        self.broker = broker

    def publish(self, records):
        return len(self.broker.send(records)) == len(records)

    def commit(self, message):
        self.broker.commit(message)


def recognize_all(broker, worker, *, policy, sleep, rand, log, alert):
    """One consumer pass of photo.stored; returns the decisions. The consumer is closed even
    when the pass stops, so a restarted pass does not wait for the group to drop it."""
    decisions, messages = [], broker.consume(pipeline.PHOTO, pipeline.GROUP)
    try:
        for message in messages:
            decisions.append(recognition.process_message(worker, Delivery(broker), message, policy=policy,
                                                         sleep=sleep, rand=rand, log=log, alert=alert))
    finally:
        messages.close()
    return decisions


def upload(storage, outbox, name):
    result = pipeline.UploadCoordinator(storage, outbox).upload(pipeline.BINDING, photo(name), pipeline.CONTENT,
                                                                correlation_id=correlation(name))
    return result.state == 'stored'


def mine(records, name=None):
    """Decoded records of this check (or of one case), by correlation ID."""
    want = correlation(name) if name else f'synthetic-correlation-{PREFIX}-'
    found = []
    for _key, value in records:
        decoded = json.loads(value)
        if decoded['correlation_id'] == want or (name is None and decoded['correlation_id'].startswith(want)):
            found.append(decoded)
    return found


def swift_faults(env):
    """Each Swift case through the recognition worker, a restart, then the 503 fixed and
    its record replayed by an operator, together with a photo already recognized (which
    must stay a duplicate)."""
    script = {photo(name): plan for name, (plan, _, _) in SWIFT_CASES.items() if plan is not None}
    storage, outbox, seen, alerts, lines, waits = FaultyFetch(script), pipeline.Outbox(), [], [], [], []
    problems = []
    for name in SWIFT_CASES:
        if not upload(storage, outbox, name):
            return [Row('swift', 'upload', 'stored', problems=[f'upload {name} failed'])]
    gone = storage._refs[(pipeline.CONTAINER, photo('object-deleted'))]
    storage.adapter.delete(gone, actor=pipeline.UPLOADER)  # As retention or an operator would.
    originals = {row['key'].decode(): (pipeline.PHOTO, row['key'], row['value']) for row in outbox.rows}
    if outbox.publish(env.broker) != len(SWIFT_CASES):
        return [Row('swift', 'publish', 'confirmed', problems=['not every photo.stored record was confirmed'])]
    # The stand-in bytes are not a real photo: skip decoding, as storage_kafka_ai.py does.
    worker = recognition.RecognitionWorker(storage, lambda image: seen.append(image) or 'completed',
                                           actor=pipeline.RECOGNIZER, decoder=lambda image: image)
    sleep = env.sleeper(waits)
    common = {'policy': env.policy, 'sleep': sleep, 'rand': env.rand, 'log': lines.append, 'alert': alerts.append}
    first = recognize_all(env.broker, worker, **common)
    restart = recognize_all(env.broker, worker, **common)
    storage.fix(photo('503-until-fixed'))
    if len(env.broker.send([originals[photo('503-until-fixed')], originals[photo('timeout')]])) != 2:
        problems.append('the operator replay was not confirmed')
    replayed = sorted(d.kind for d in recognize_all(env.broker, worker, **common))
    if len(first) != len(SWIFT_CASES) or restart or replayed != ['completed', 'duplicate']:
        problems.append(f'swift: passes read {len(first)}, {len(restart)}, {replayed}; '
                        f'expected {len(SWIFT_CASES)}, 0, [completed, duplicate]')
    results, dlq = env.broker.records(pipeline.RESULT), env.broker.records(PHOTO_DLQ)
    rows = []
    for name, (_plan, expected, reads) in SWIFT_CASES.items():
        row = Row(f'swift {name}', f'fetch of {photo(name)}: {describe(SWIFT_CASES[name][0])}', expected)
        attempts = sum(1 for object_id, actor in storage.reads
                       if object_id == photo(name) and actor == pipeline.RECOGNIZER)
        done, failed = mine(results, name), mine(dlq, name)
        own_alerts = [a for a in alerts if a.endswith(f'correlation={correlation(name)}')]
        row.alerts = own_alerts
        row.retries = f'{reads - 1} on the first pass ({attempts} reads in all)'
        row.dlq = ', '.join(f'{f["payload"]["failure_code"]} attempt {f["payload"]["attempt"]} '
                            f'p{f["payload"]["source_partition"]}@{f["payload"]["source_offset"]} '
                            f'correlation {f["correlation_id"]}' for f in failed) or 'none'
        row.recovery = f'recognition.completed={len(done)}'
        replayed = name == '503-until-fixed'
        want_done = 1 if expected == 'completed' or replayed else 0
        want_reads = reads + (1 if replayed else 0)
        if len(done) != want_done:
            row.problems.append(f'{len(done)} results, expected {want_done}')
        if len({d['payload']['result_id'] for d in done}) != len(done):
            row.problems.append('two results for one photo')
        if attempts != want_reads:
            row.problems.append(f'{attempts} reads, expected {want_reads}')
        if expected.startswith('dlq'):
            code, attempt = expected.split()[1], int(expected.split()[-1])
            got = [(f['payload']['failure_code'], f['payload']['attempt']) for f in failed]
            if got != [(code, attempt)]:
                row.problems.append(f'DLQ {got}, expected [{(code, attempt)}]')
            want = ([f'{attempt} attempts failed'] if attempt > 1 else []) + \
                [f'sent to the DLQ code={code} attempt={attempt}']
            if len(own_alerts) != len(want) or not all(any(w in a for a in own_alerts) for w in want):
                row.problems.append(f'{len(own_alerts)} alerts, expected {len(want)} ({"; ".join(want)})')
            if not any(f'code={code} attempt={attempt} correlation={correlation(name)}' in line for line in lines):
                row.problems.append('no DLQ log line with the trace')
        else:
            if failed:
                row.problems.append('a recovered photo reached the DLQ')
            if len(own_alerts) != 1 or f'recovered after {reads} attempts' not in own_alerts[0]:
                row.problems.append(f'{len(own_alerts)} alerts, expected 1 (recovered after {reads} attempts)')
        if any(pipeline.CONTENT in json.dumps(f).encode() or 'object_ref' in json.dumps(f) for f in failed):
            row.problems.append('a DLQ record carries the source body')
        if replayed:
            row.recovery += ' after the fix and an operator replay'
        rows.append(row)
    calls = len(seen)
    if calls != 3:
        problems.append(f'recognizer ran {calls} times, expected 3 (timeout, 503-once, 503 after the fix)')
    if len(waits) != 2 + 1 + 3 + 3:
        problems.append(f'swift: {len(waits)} backoff waits, expected 9')
    if problems:
        rows[0].problems.extend(problems)
    return rows


def describe(plan):
    if plan is None:
        return 'object deleted after upload (ObjectNotFound from the adapter)'
    if isinstance(plan, list):
        return f'{len(plan)} x {type(plan[0]).__name__}' + (f' {plan[0].status}' if hasattr(plan[0], 'status') else '')
    if isinstance(plan, bytes):
        return 'returns other bytes on every read'
    return f'{type(plan).__name__} {getattr(plan, "status", "")} on every read until fixed'.replace('  ', ' ')


# ---------------------------------------------------------------- notifications helpers

def finalizations(name, count):
    terminal = json.loads((reliability.FIXTURES / 'valid/attendance.generated.json').read_bytes())
    out = []
    for i in range(1, count + 1):
        event = reliability.finalization(terminal, f'{PREFIX}-{name}-{i}')
        out.append((SOURCE, *events.encode(SOURCE, event)))
    return out


def notification_effects(conn, reader, name):
    like = f'synthetic-finalization-{PREFIX}-{name}-%'
    requested = [r for r in mine(reader.records(REQUESTED))
                 if r['payload']['finalization_id'].startswith(like[:-1])]
    return {
        'requests': conn.execute('SELECT COUNT(*) FROM requests WHERE finalization_id LIKE ?', (like,)).fetchone()[0],
        'sent': conn.execute("SELECT COUNT(*) FROM requests WHERE finalization_id LIKE ? AND status = 'sent'",
                             (like,)).fetchone()[0],
        'inbox': conn.execute('SELECT COUNT(*) FROM inbox WHERE finalization_id LIKE ?', (like,)).fetchone()[0],
        'receipts per event': max((row[0] for row in conn.execute(
            'SELECT COUNT(*) FROM receipts GROUP BY consumer, event_id')), default=0),
        'notification.requested records': len(requested),
        'notification.requested event IDs': len({r['event_id'] for r in requested}),
        'dlq': len([d for d in mine(reader.records(DISPATCH_DLQ))
                    if d['correlation_id'].startswith(f'synthetic-correlation-{PREFIX}-{name}-')])
        + len([d for d in mine(reader.records(DELIVERY_DLQ))
               if d['correlation_id'].startswith(f'synthetic-correlation-{PREFIX}-{name}-')]),
    }


def check_effects(row, effects, count):
    for key in ('requests', 'sent', 'inbox', 'notification.requested event IDs'):
        if effects[key] != count:
            row.problems.append(f'{key}={effects[key]}, expected {count}')
    if effects['receipts per event'] != 1:
        row.problems.append('a record was applied twice')
    if effects['dlq']:
        row.problems.append(f'{effects["dlq"]} valid records reached a DLQ')


# ---------------------------------------------------------------- 1. broker down mid-consume

def broker_outage_notifications(env, kind, count=6, at=3):
    name = f'broker-{kind}'
    row = Row(f'kafka broker {kind} (notifications)',
              f'broker {"paused " + str(OUTAGE_SECONDS) + " s" if kind == "pause" else "SIGKILLed and restarted"} '
              f'right after finalization {at} of {count} was stored, before its outbox and offset commit',
              f'consumer stops, alerts, restarts with backoff; {count} notifications, each once; no DLQ')
    if len(env.broker.send(finalizations(name, count))) != count:
        row.problems.append('records not confirmed')
        return [row]
    target = f'synthetic-finalization-{PREFIX}-{name}-{at}'.encode()
    alerts, lines, waits = [], [], []

    def handle(conn, group, key, value, **position):
        outcome = handlers.handle(conn, group, key, value, **position)
        if group == handlers.DISPATCH and target in value and outcome.kind == 'created' and not env.injector.injected:
            env.injector.outage(kind)
        return outcome
    with tempfile.TemporaryDirectory() as tmp:
        conn = store.connect(str(Path(tmp) / 'notifications.db'))
        try:
            def run_once():
                runner.run(env.kafka, env.bootstrap, conn, idle_seconds=env.idle, log=lines.append,
                           policy=env.policy, sleep=env.sleeper(waits), rand=env.rand, alert=alerts.append,
                           handle=handle)
                effects = notification_effects(conn, env.broker, name)
                if effects['inbox'] < count or effects['sent'] < count:
                    raise Stop(f'idle with {effects["inbox"]} of {count} notifications delivered')
            try:
                _, restarts = supervise(run_once, sleep=env.sleeper(waits), rand=env.rand, alert=alerts.append,
                                        log=lines.append)
            except RuntimeError as error:
                row.problems.append(str(error))
                restarts = None
            env.injector.settle()
            effects = notification_effects(conn, env.broker, name)
        finally:
            conn.close()
    env.reset()
    row.retries = f'{restarts} consumer restarts, {len(waits)} backoff waits in all'
    row.alerts = alerts
    row.dlq = f'{effects["dlq"]} records (none expected)'
    row.recovery = (f'requests={effects["requests"]} inbox={effects["inbox"]} sent={effects["sent"]} '
                    f'notification.requested={effects["notification.requested records"]} '
                    f'({effects["notification.requested event IDs"]} event IDs)')
    check_effects(row, effects, count)
    if env.injector.injected != [kind]:
        row.problems.append(f'injected {env.injector.injected}, expected [{kind}]')
    if not alerts:
        row.problems.append('no alert for the outage')
    env.injector.injected.clear()
    return [row]


def broker_outage_recognition(env, count=4, at=2):
    name = 'broker-pause-recognition'
    row = Row('kafka broker pause (recognition)',
              f'broker paused {OUTAGE_SECONDS} s while photo {at} of {count} was being recognized, '
              f'before its result and offset commit',
              f'worker stops, alerts, restarts with backoff; one result_id per photo ({count}); no DLQ')
    storage, outbox, seen, alerts, lines, waits = pipeline.StorageStub(), pipeline.Outbox(), [], [], [], []
    names = [f'{name}-{i}' for i in range(1, count + 1)]
    for n in names:
        upload(storage, outbox, n)
    if outbox.publish(env.broker) != count:
        row.problems.append('records not confirmed')
        return [row]

    def recognize(image):
        seen.append(image)
        if len(seen) == at and not env.injector.injected:
            env.injector.outage('pause')
        return 'completed'
    worker = recognition.RecognitionWorker(storage, recognize, actor=pipeline.RECOGNIZER,
                                           decoder=lambda image: image)  # Stand-in bytes, not decoded.

    def run_once():
        recognize_all(env.broker, worker, policy=env.policy, sleep=env.sleeper(waits), rand=env.rand,
                      log=lines.append, alert=alerts.append)
        done = [r for n in names for r in mine(env.broker.records(pipeline.RESULT), n)]
        if len({r['payload']['result_id'] for r in done}) < count:
            raise Stop(f'idle with {len(done)} of {count} results')
    try:
        _, restarts = supervise(run_once, sleep=env.sleeper(waits), rand=env.rand, alert=alerts.append,
                                log=lines.append)
    except RuntimeError as error:
        row.problems.append(str(error))
        restarts = None
    env.injector.settle()
    results = [r for n in names for r in mine(env.broker.records(pipeline.RESULT), n)]
    failed = [d for n in names for d in mine(env.broker.records(PHOTO_DLQ), n)]
    env.reset()
    row.retries = f'{restarts} worker restarts, {len(waits)} backoff waits in all'
    row.alerts = alerts
    row.dlq = f'{len(failed)} records (none expected)'
    row.recovery = (f'recognition.completed={len(results)} ({len({r["payload"]["result_id"] for r in results})} '
                    f'result IDs), recognizer calls={len(seen)}')
    # An unconfirmed publish leaves the offset open, so the photo is recognized again: the
    # effect (one result_id per photo) must still be single; extra copies share the result_id.
    if len({r['payload']['result_id'] for r in results}) != count or len(seen) < count:
        row.problems.append(f'{len({r["payload"]["result_id"] for r in results})} result IDs and {len(seen)} '
                            f'recognizer calls, expected {count} result IDs')
    if failed:
        row.problems.append('a valid photo reached the DLQ')
    if not alerts:
        row.problems.append('no alert for the outage')
    env.injector.injected.clear()
    return [row]


# ---------------------------------------------------------------- 2. consumer killed mid-message

class Killed(BaseException):
    """Offline stand-in for SIGKILL: not an Exception, so no retry or handler catches it."""


def kill_patches(point, target, die):
    """Patches that make the notifications consumer die at `point` for the finalization `target`."""
    state = {'handled': False}

    def handle(conn, group, key, value, **position):
        outcome = handlers.handle(conn, group, key, value, **position)
        if group == handlers.DISPATCH and target in value and outcome.kind == 'created':
            state['handled'] = True
            if point == 'after-effect':
                die()
        return outcome
    original_commit, original_mark = runner.commit, store.mark_published

    def commit(c, group, message):
        if point == 'after-outbox' and group == handlers.DISPATCH and target in message.value():
            die()
        return original_commit(c, group, message)

    def mark_published(conn, event_ids, now):
        if point == 'before-outbox-mark' and state['handled'] and event_ids:
            die()
        return original_mark(conn, event_ids, now)
    return handle, [mock.patch.object(runner, 'commit', commit),
                    mock.patch.object(store, 'mark_published', mark_published)]


def consume_once(kafka, bootstrap, db, *, point, target, die, idle, policy, sleep, rand, log, alert):
    """One consumer life: runner.run on `db`, dying at `point` if given."""
    conn = store.connect(db)
    try:
        if point is None:
            return runner.run(kafka, bootstrap, conn, idle_seconds=idle, log=log, policy=policy, sleep=sleep,
                              rand=rand, alert=alert)
        handle, patches = kill_patches(point, target.encode(), die)
        for patch in patches:
            patch.start()
        try:
            return runner.run(kafka, bootstrap, conn, idle_seconds=idle, log=log, policy=policy, sleep=sleep,
                              rand=rand, alert=alert, handle=handle)
        finally:
            for patch in patches:
                patch.stop()
    finally:
        conn.close()


def consumer_kills(env):
    """Three finalizations; the consumer dies once at each kill point (one per finalization),
    then a last life runs to idle."""
    name = 'kill'
    count = len(KILL_POINTS)
    if len(env.broker.send(finalizations(name, count))) != count:
        return [Row('consumer kill', 'produce', 'confirmed', problems=['records not confirmed'])]
    rows, alerts = [], []
    with tempfile.TemporaryDirectory() as tmp:
        db = str(Path(tmp) / 'notifications.db')
        lives = [(point, f'synthetic-finalization-{PREFIX}-{name}-{i}') for i, point in enumerate(KILL_POINTS, 1)]
        exits = []
        for point, target in lives + [(None, None)]:
            code, lines = env.consumer_life(db, point, target)
            exits.append(code)
            if code != 0:
                alerts.append(f'consumer exited with {code} at {point}; restarted from the last committed offset')
            rows.append((point, target, code, lines))
        conn = store.connect(db)
        try:
            effects = notification_effects(conn, env.broker, name)
        finally:
            conn.close()
    out = []
    for point, target, code, lines in rows[:-1]:
        row = Row(f'consumer SIGKILL {point} (notifications)',
                  f'{"SIGKILL" if env.real else "simulated kill"} of the consumer process {point_text(point)} '
                  f'for {target}',
                  'next life re-reads the record as a duplicate; one request, inbox entry and '
                  'notification.requested event ID per finalization; no DLQ')
        row.retries = f'exit {code}; restarted, record re-read from the last committed offset'
        row.alerts = [a for a in alerts if f'at {point};' in a]
        row.dlq = f'{effects["dlq"]} records for the {count} finalizations (none expected)'
        row.recovery = (f'requests={effects["requests"]} inbox={effects["inbox"]} sent={effects["sent"]} '
                        f'notification.requested={effects["notification.requested records"]} '
                        f'({effects["notification.requested event IDs"]} event IDs)')
        want = -signal.SIGKILL if env.real else 'killed'
        if code != want:
            row.problems.append(f'exit {code}, expected {want}')
        out.append(row)
    if exits[-1] != 0:
        out[-1].problems.append(f'the last life exited {exits[-1]}')
    check_effects(out[0], effects, count)
    # The outbox crash point is at least once: the same notification.requested may be on the topic twice.
    if effects['notification.requested records'] > count + 1:
        out[0].problems.append('more notification.requested copies than one resend explains')
    return out


def point_text(point):
    return {'after-effect': 'after the effect and receipt were stored, before the outbox publish',
            'after-outbox': 'after the outbox was published and marked, before the offset commit',
            'before-outbox-mark': 'after the broker confirmed the outbox record, before it was marked published',
            }[point]


def recognition_crash(env):
    """Recognition worker crash after its result is confirmed, before the offset commit; a new
    worker process (empty memory) reads the record again. Simulated in-process."""
    name = 'crash-recognition'
    row = Row('recognition worker crash after publish (simulated)',
              'worker dies after recognition.completed is confirmed, before the offset commit; '
              'a new worker (empty memory) re-reads the record',
              'S03-05 gap: receipts are in memory, so the photo is recognized again; the second result '
              'must carry the same result_id and job_id so a reader can drop it')
    storage, outbox, seen = pipeline.StorageStub(), pipeline.Outbox(), []
    upload(storage, outbox, name)
    if outbox.publish(env.broker) != 1:
        row.problems.append('record not confirmed')
        return [row]

    class Crash(Delivery):
        def commit(self, message):
            raise Killed('worker killed before the offset commit')
    alerts = []
    common = {'policy': env.policy, 'sleep': lambda s: None, 'rand': env.rand, 'log': lambda line: None,
              'alert': alerts.append}
    first = recognition.RecognitionWorker(storage, lambda image: seen.append(image) or 'completed',
                                          actor=pipeline.RECOGNIZER, decoder=lambda image: image)
    messages = env.broker.consume(pipeline.PHOTO, pipeline.GROUP)
    try:
        for message in messages:
            recognition.process_message(first, Crash(env.broker), message, **common)
    except Killed as error:
        # As for the killed notifications consumer: the process cannot alert on its own death,
        # so the supervisor (in a cluster, the pod restart and its count) records it.
        alerts.append(f'recognition worker exited ({error}); restarted from the last committed offset')
    finally:
        messages.close()
    second = recognition.RecognitionWorker(storage, lambda image: seen.append(image) or 'completed',
                                           actor=pipeline.RECOGNIZER, decoder=lambda image: image)
    recognize_all(env.broker, second, **common)
    results = mine(env.broker.records(pipeline.RESULT), name)
    row.retries = 'none (crash, not a failure the worker sees)'
    row.dlq = f'{len(mine(env.broker.records(PHOTO_DLQ), name))} records'
    row.recovery = (f'recognition.completed={len(results)}, result IDs={len({r["payload"]["result_id"] for r in results})}, '
                    f'job IDs={len({r["payload"]["job_id"] for r in results})}, recognizer calls={len(seen)}')
    row.alerts = alerts
    if len(alerts) != 1 or 'restarted from the last committed offset' not in alerts[0]:
        row.problems.append(f'{len(alerts)} alerts, expected 1 (the restart)')
    if len(results) != 2 or len({r['payload']['result_id'] for r in results}) != 1 \
            or len({r['payload']['job_id'] for r in results}) != 1:
        row.problems.append('the re-read result does not carry the same result_id and job_id')
    return [row]


# ---------------------------------------------------------------- environments

class Offline:
    """In-memory Kafka that can go down; waits advance its clock instead of sleeping."""
    real = False
    idle = 0
    bootstrap = 'fake:9092'

    def __init__(self, policy=retry.DEFAULT):
        self.kafka = self.broker = OutageKafka()
        self.injector = FakeInjector(self.kafka)
        self.policy, self.rand = policy, (lambda: 0.5)

    def sleeper(self, waits):
        return lambda seconds: waits.append(seconds) or self.kafka.advance(seconds)

    def reset(self):
        self.kafka.down_until = None

    def consumer_life(self, db, point, target):
        lines = []

        def die():
            raise Killed(point)
        try:
            consume_once(self.kafka, self.bootstrap, db, point=point, target=target, die=die, idle=0,
                         policy=self.policy, sleep=self.sleeper([]), rand=self.rand, log=lines.append,
                         alert=lines.append)
        except Killed:
            return 'killed', lines
        except Exception as error:  # As the process would: exit with the error.
            return f'crashed ({type(error).__name__})', lines + [f'{type(error).__name__}: {error}']
        return 0, lines


class Real:
    """A throwaway broker in Docker; consumer lives are child processes."""
    real = True
    idle = 5

    def __init__(self, kafka, bootstrap, name):
        self.kafka, self.bootstrap = kafka, bootstrap
        self.broker = pipeline.ConfluentBroker(kafka, bootstrap)
        self.injector = DockerInjector(name)
        self.policy, self.rand = QUICK, random.random

    def sleeper(self, waits):
        return lambda seconds: waits.append(seconds) or time.sleep(seconds)

    def reset(self):
        pass

    def consumer_life(self, db, point, target):
        command = [sys.executable, str(Path(__file__).resolve()), '--consumer', '--bootstrap', self.bootstrap,
                   '--db', db]
        if point:
            command += ['--kill-at', point, '--target', target]
        done = subprocess.run(command, capture_output=True, text=True, timeout=300)
        return done.returncode, (done.stdout + done.stderr).splitlines()


def scenarios(env):
    rows = []
    rows += swift_faults(env)
    rows += broker_outage_notifications(env, 'pause')
    rows += broker_outage_notifications(env, 'restart')
    rows += broker_outage_recognition(env)
    rows += consumer_kills(env)
    rows += recognition_crash(env)
    return rows


def run(env, log=print):
    used = reliability.used_topics(env.broker)
    if used:
        return [Row('setup', 'fresh broker', 'empty topics', problems=used)]
    rows = scenarios(env)
    for row in rows:
        log(row.line())
        for alert in row.alerts:
            log(f'  alert: {alert}')
        for problem in row.problems:
            log(f'  problem: {problem}')
    return rows


def child(args):
    """One consumer life in its own process; SIGKILLs itself at the kill point."""
    import confluent_kafka as kafka
    return consume_once(kafka, args.bootstrap, args.db, point=args.kill_at, target=args.target,
                        die=lambda: os.kill(os.getpid(), signal.SIGKILL), idle=Real.idle, policy=QUICK,
                        sleep=time.sleep, rand=random.random, log=print, alert=runner.stderr_alert)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--consumer', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--bootstrap', help=argparse.SUPPRESS)
    parser.add_argument('--db', help=argparse.SUPPRESS)
    parser.add_argument('--kill-at', choices=KILL_POINTS, help=argparse.SUPPRESS)
    parser.add_argument('--target', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.consumer:
        child(args)
        return 0
    try:
        import confluent_kafka as kafka
        import confluent_kafka.admin  # noqa: F401
    except ImportError:
        raise SystemExit('FAIL: confluent-kafka is not installed; run: '
                         'python3 -m pip install --require-hashes -r tests/kafka/requirements.lock')
    import broker_check
    name, bootstrap = broker_check.start_broker()
    try:
        broker_check.wait_for_broker(kafka, bootstrap)
        broker_check.apply_topics(kafka, kafka.admin.AdminClient({'bootstrap.servers': bootstrap,
                                                                  **broker_check.QUIET}))
        env = Real(kafka, bootstrap, name)
        try:
            rows = run(env)
        finally:
            env.injector.settle()
            env.broker.close()
    finally:
        broker_check.stop_broker(name)
    failed = [row for row in rows if row.problems]
    if failed:
        print(f'FAIL: {len(failed)} of {len(rows)} injected failures not handled', file=sys.stderr)
        return 1
    print(f'status=ok injected={len(rows)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
