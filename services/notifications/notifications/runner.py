"""S02-13 Kafka loop for the notifications service.

For each record: handle it (effect + receipt in one transaction), send a rejection to
the DLQ and wait for the broker to confirm, publish the outbox, and only then commit the
record's offset. A crash at any point before the commit means the record is read again,
and the receipt makes that second read a no-op. If the DLQ cannot be written, the loop
stops without committing, so nothing is acknowledged without being handled (S01-08).
If the broker does not confirm an offset commit, the loop stops too.

An outbox row the broker did not confirm stays in the database. While no record arrives,
the loop sends unsent rows again every OUTBOX_RETRY_SECONDS, so a notification does not
wait for the next input event once the broker is back.

S03-05 retries, with the shared policy in scripts/kafka/retry.py (bounded attempts,
exponential backoff, jitter):
- handling a record is retried when it fails transiently (the database is locked or busy,
  or the handler raises retry.Transient). When every attempt fails, the record goes to the
  DLQ with the cause's failure code and `attempt` set to the number of attempts made, an
  alert is raised and the offset is committed: the DLQ handoff is durable, so nothing is lost;
- a DLQ write the broker does not confirm is retried too. If it is still not confirmed, an
  alert is raised and the loop stops without committing (S01-08: pause and alert, never drop);
- a poison record whose DLQ send an earlier read recorded (a replay) is not sent again.
  Delivery to the DLQ is at least once, not exactly once: if the process stops after the
  broker confirms a letter but before `sent_at` is recorded, the next read sends the same
  bytes again. Both copies carry the same delivery.failed event ID, which is the key a DLQ
  reader deduplicates on.
Any other error is a bug and stops the loop, as before.

S04-03 (failure injection) found that a broker that stops answering for a while, or is
restarted, is ridden out by the Kafka client (it queues, retries and waits) without any
signal. Two alerts now say so:
- an error the Kafka client reports (broker connection refused, all brokers down) raises
  one alert per error name until a record is committed again, which logs the recovery;
- a record whose hand-off to the broker (DLQ, outbox and offset commit) takes
  BROKER_STALL_SECONDS or more raises an alert with how long it took.
"""
import math
import random
import sqlite3
import sys
import time

from . import handlers, postgres, store
from .handlers import events, ROOT
from services import kafka_tls
from services.observability.context import carrier_headers
from services.observability.telemetry import safe_drop

sys.path.insert(0, str(ROOT / 'scripts/kafka'))
import retry  # noqa: E402

FLUSH_SECONDS = 30
OUTBOX_RETRY_SECONDS = 5
BROKER_STALL_SECONDS = 5
QUIET = {'log_level': 3}


class DeadLetterUnavailable(RuntimeError):
    pass


class CommitFailed(RuntimeError):
    pass


def transient(error):
    """Failures that can go away by themselves: retry.Transient, SQLite reporting the
    database locked or busy (another writer holds it longer than the connection timeout), or
    PostgreSQL refusing a lock in lock_timeout, a serialization failure or a deadlock."""
    if isinstance(error, retry.Transient) or postgres.transient(error):
        return True
    return isinstance(error, sqlite3.OperationalError) and any(
        word in str(error).lower() for word in ('locked', 'busy'))


def stderr_alert(line):
    print(f'ALERT {line}', file=sys.stderr, flush=True)


class ClientErrors:
    """The Kafka clients' error_cb: one alert per error name while the broker is in trouble;
    `recovered()` (after a confirmed commit) logs the recovery and re-arms the alerts."""

    def __init__(self, alert, log):
        self.alert, self.log, self.open = alert, log, set()

    def __call__(self, error):
        name = error.name() if hasattr(error, 'name') else str(error)
        if name not in self.open:
            self.open.add(name)
            self.alert(f'kafka client error {name}: {error.str() if hasattr(error, "str") else error}')

    def recovered(self):
        if self.open:
            self.log(f'kafka recovered after {", ".join(sorted(self.open))}')
            self.open.clear()


def commit(c, group, message):
    """Commit one record's offset and wait. Stop unless the broker confirms exactly this
    record: one result, for its topic and partition, at offset + 1 (the next to read), with
    no error. An empty result, or one about another partition or offset, is not a confirmation."""
    expected = (message.topic(), message.partition(), message.offset() + 1)
    try:
        results = c.commit(message=message, asynchronous=False)
    except Exception as error:
        raise CommitFailed(f'{group}: offset {message.offset()} not committed: {error}') from error
    got = [(tp.topic, tp.partition, tp.offset, tp.error) for tp in results or []]
    if got != [(*expected, None)]:
        detail = ', '.join(f'{t}[{p}]@{o}' + (f': {e}' if e is not None else '') for t, p, o, e in got)
        raise CommitFailed(f'{group}: offset {message.offset()} not committed; expected '
                           f'{expected[0]}[{expected[1]}]@{expected[2]}, broker returned {detail or "nothing"}')


MAX_OUTBOX_RETRY_SECONDS = 3600


def check_retry_seconds(value):
    """The idle outbox retry interval: a number of seconds above 0 and at most one hour. Zero
    or less would resend on every empty poll; NaN, infinity or a huge value would never resend.
    Integers are compared without converting them to float, so 10**400 cannot overflow."""
    numeric = isinstance(value, (int, float)) and not isinstance(value, bool)
    if not numeric or (isinstance(value, float) and not math.isfinite(value)) \
            or not 0 < value <= MAX_OUTBOX_RETRY_SECONDS:
        # repr() of an integer with more than 4,300 digits raises, so a huge one is not printed.
        huge = isinstance(value, int) and not isinstance(value, bool) and abs(value) >= 10 ** 20
        shown = 'a very large integer' if huge else repr(value)
        raise ValueError(f'outbox_retry_seconds must be a number of seconds above 0 and at most '
                         f'{MAX_OUTBOX_RETRY_SECONDS}, not {shown}')
    return value


def _errors(on_error):
    return {'error_cb': on_error} if on_error is not None else {}


def producer(kafka, bootstrap, on_error=None):
    return kafka.Producer({'bootstrap.servers': bootstrap, 'acks': 'all', 'enable.idempotence': True, **QUIET,
                           **kafka_tls.client_settings(), **_errors(on_error)})


def poll_interval_ms(policy, groups=1):
    """max.poll.interval.ms for one pass of the run loop. One record's worst case is handling
    it (each attempt may wait for the database lock), sending its DLQ letter (each attempt may
    wait for the broker), recording the letter as sent (the database again), then one outbox
    flush and the offset commit, which are not retried. The loop polls every group in turn and
    handles what each returned, so a consumer's next poll can wait for a worst-case record in
    each of the `groups`. Raises ValueError if the policy cannot fit."""
    if isinstance(groups, bool) or not isinstance(groups, int) or groups < 1:
        raise ValueError('groups must be a positive integer')
    record = ((policy, store.BUSY_TIMEOUT_SECONDS), (policy, FLUSH_SECONDS), (policy, store.BUSY_TIMEOUT_SECONDS))
    return retry.poll_interval_ms(*(record * groups), fixed_seconds=2 * FLUSH_SECONDS * groups)


def consumer(kafka, bootstrap, group, *, from_beginning=False, on_assigned=None, policy=retry.DEFAULT,
             groups=1, on_error=None):
    c = kafka.Consumer({'bootstrap.servers': bootstrap, 'group.id': group, 'enable.auto.commit': False,
                        'auto.offset.reset': 'earliest',
                        'max.poll.interval.ms': poll_interval_ms(policy, groups),
                        **QUIET, **kafka_tls.client_settings(), **_errors(on_error)})

    def assigned(cons, partitions):
        if from_beginning:  # Replay: re-read everything this group already committed.
            for p in partitions:
                p.offset = kafka.OFFSET_BEGINNING
            cons.assign(partitions)
        if on_assigned:
            on_assigned(group)
    c.subscribe([handlers.TOPICS[group]], on_assign=assigned)
    return c


def send(p, records):
    """Produce (topic, key, value) records and wait. Returns the indexes the broker confirmed."""
    confirmed = []

    def report(index):
        return lambda error, _message: error is None and confirmed.append(index)
    for index, (topic, key, value) in enumerate(records):
        p.produce(topic, key=key, value=value, on_delivery=report(index))
    p.flush(FLUSH_SECONDS)
    return confirmed


def publish_outbox(p, conn):
    rows = store.unpublished(conn)
    if not rows:
        return 0
    confirmed = send(p, [(r['topic'], r['record_key'], r['value']) for r in rows])
    # Unconfirmed rows stay unpublished and go again next time, with the same bytes and event ID.
    store.mark_published(conn, [rows[i]['event_id'] for i in confirmed], events.utc_now())
    return len(confirmed)


def send_dead_letter(p, conn, group, message, outcome, *, policy, sleep, rand, log, alert):
    """Send the outcome's DLQ letter until the broker confirms it, within the retry policy.
    A letter an earlier read already sent is skipped. Raises DeadLetterUnavailable."""
    letter = outcome.dlq
    if letter.sent:
        return 'already'

    def once(n):
        if not send(p, [(letter.dlq_topic, None, letter.value)]):
            raise retry.Transient(f'DLQ {letter.dlq_topic} did not confirm the record')
    result = retry.attempt(once, policy, sleep=sleep, rand=rand,
                           on_retry=lambda n, error, wait: log(f'group={group} offset={message.offset()} '
                                                               f'dlq retry after attempt {n} in {wait:.2f} s'))
    if isinstance(result, retry.Exhausted):
        alert(f'group={group} partition={message.partition()} offset={message.offset()}: DLQ '
              f'{letter.dlq_topic} not confirmed after {result.attempts} attempts; offset left uncommitted')
        raise DeadLetterUnavailable(f'{group}: DLQ {letter.dlq_topic} not confirmed; '
                                    f'offset {message.offset()} left uncommitted')
    if outcome.kind != 'exhausted':  # Exhausted letters are not recorded (handlers.exhausted).
        record_sent(conn, group, message, letter, policy=policy, sleep=sleep, rand=rand, alert=alert)
    return 'sent'


def record_sent(conn, group, message, letter, *, policy, sleep, rand, alert):
    """Record that the broker confirmed the letter, retrying a busy database. If it still
    fails, alert and go on: the DLQ handoff is durable, so the offset may be committed, and
    the only cost is that a later replay of this record sends the same letter again."""
    def once(n):
        store.mark_dead_letter_sent(conn, letter, events.utc_now())
    result = retry.attempt(once, policy, transient=transient, sleep=sleep, rand=rand)
    if isinstance(result, retry.Exhausted):
        alert(f'group={group} partition={message.partition()} offset={message.offset()}: DLQ letter '
              f'confirmed but not recorded as sent after {result.attempts} attempts; a replay sends it again')


def handle_with_retry(conn, group, message, *, handle, policy, sleep, rand, log, alert):
    """handlers.handle within the retry policy; an Exhausted result becomes an `exhausted`
    outcome carrying its DLQ letter."""
    position = {'partition': message.partition(), 'offset': message.offset()}
    result = retry.attempt(
        lambda n: handle(conn, group, message.key(), message.value(), attempt=n, **position),
        policy, transient=transient, sleep=sleep, rand=rand,
        on_retry=lambda n, error, wait: log(f'group={group} offset={message.offset()} retry after attempt {n} '
                                            f'({type(error).__name__}) in {wait:.2f} s'))
    if isinstance(result, retry.Done):
        return result.value
    outcome = handlers.exhausted(group, message.key(), message.value(), attempts=result.attempts,
                                 failure_code=result.failure_code, **position)
    alert(f'group={group} partition={message.partition()} offset={message.offset()}: '
          f'{result.attempts} attempts failed ({type(result.error).__name__}); sent to the DLQ as '
          f'{result.failure_code}')
    return outcome


def run(kafka, bootstrap, conn, *, groups=(handlers.DISPATCH, handlers.DELIVERY), idle_seconds=None,
        from_beginning=False, log=print, outbox_retry_seconds=OUTBOX_RETRY_SECONDS, policy=retry.DEFAULT,
        sleep=time.sleep, rand=random.random, alert=stderr_alert, handle=handlers.handle, telemetry=None):
    """Consume until no record arrives for `idle_seconds` after every group has its partitions
    (None: forever). Returns how many records ended in each outcome. `handle` is injectable
    so the reliability check can make it fail transiently."""
    check_retry_seconds(outbox_retry_seconds)
    client_errors = ClientErrors(alert, log)
    p = producer(kafka, bootstrap, on_error=client_errors)
    assigned = set()
    last_record = time.monotonic()

    def on_assigned(group):
        nonlocal last_record
        assigned.add(group)
        last_record = time.monotonic()  # The idle time counts from when reading can start.
    consumers = {g: consumer(kafka, bootstrap, g, from_beginning=from_beginning, on_assigned=on_assigned,
                             policy=policy, groups=len(groups), on_error=client_errors)
                 for g in groups}
    stats = {'created': 0, 'duplicate': 0, 'conflict': 0, 'rejected': 0, 'exhausted': 0}
    try:
        publish_outbox(p, conn)
        last_outbox = time.monotonic()
        while True:
            got_any = False
            for group, c in consumers.items():
                message = c.poll(0.2)
                if message is None:
                    continue
                got_any = True
                if message.error():
                    raise RuntimeError(f'{group}: consume error {message.error().code()}')
                last_record = time.monotonic()
                try:
                    trace_headers = carrier_headers(message) if telemetry is not None else ()
                except Exception:
                    safe_drop(telemetry, 'notifications')
                    trace_headers = ()
                retrying = {'policy': policy, 'sleep': sleep, 'rand': rand, 'log': log, 'alert': alert}
                active_handle = handle
                if telemetry is not None:
                    def active_handle(*args, **kwargs):
                        return handle(*args, **kwargs, telemetry=telemetry, trace_headers=trace_headers)
                outcome = handle_with_retry(conn, group, message, handle=active_handle, **retrying)
                handed_off = time.monotonic()
                trace = ''
                if outcome.dlq is not None:
                    sent = send_dead_letter(p, conn, group, message, outcome, **retrying)
                    failed = outcome.dlq.dlq_event
                    # The trace: correlation and source coordinates (in the line already), never the body.
                    trace = (f' code={outcome.dlq.failure_code} attempt={failed["payload"]["attempt"]} '
                             f'correlation={failed["correlation_id"]} dlq={sent}')
                publish_outbox(p, conn)
                last_outbox = time.monotonic()
                commit(c, group, message)
                took = time.monotonic() - handed_off
                if took >= BROKER_STALL_SECONDS:
                    alert(f'group={group} partition={message.partition()} offset={message.offset()}: '
                          f'broker hand-off (DLQ, outbox, commit) took {took:.1f} s')
                client_errors.recovered()
                stats[outcome.kind] += 1
                if telemetry is None:
                    log(f'group={group} partition={message.partition()} offset={message.offset()} '
                        f'outcome={outcome.kind}{trace}')
            if not got_any and time.monotonic() - last_outbox >= outbox_retry_seconds:
                if store.unpublished(conn):
                    sent = publish_outbox(p, conn)
                    if telemetry is None:
                        log(f'outbox retry: sent={sent}')
                    else:
                        observe_outbox(telemetry, 'retry')
                last_outbox = time.monotonic()
            if idle_seconds is not None and not got_any and len(assigned) == len(consumers) \
                    and time.monotonic() - last_record >= idle_seconds:
                pending = len(store.unpublished(conn))
                if pending:
                    if telemetry is None:
                        log(f'stopping with {pending} outbox rows unsent; they are sent on the next start')
                    else:
                        observe_outbox(telemetry, 'failure')
                return stats
    finally:
        for c in consumers.values():
            c.close()
        p.flush(FLUSH_SECONDS)


def observe_outbox(telemetry, outcome):
    # This signal describes a batch attempt, not a particular recipient/event.
    try:
        context = telemetry.context(telemetry.make_id())
        telemetry.safe_record('kafka.outbox', 'kafka.publish', outcome, context=context,
                              error_category='delivery')
    except Exception:
        safe_drop(telemetry, 'notifications')
