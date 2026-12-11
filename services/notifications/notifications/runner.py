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

Retries with backoff and alerting are S03-05; here a failure stops the loop.
"""
import math
import time

from . import handlers, store
from .handlers import events
from services.observability.context import carrier_headers
from services.observability.telemetry import safe_drop

FLUSH_SECONDS = 30
OUTBOX_RETRY_SECONDS = 5
QUIET = {'log_level': 3}


class DeadLetterUnavailable(RuntimeError):
    pass


class CommitFailed(RuntimeError):
    pass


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


def producer(kafka, bootstrap):
    return kafka.Producer({'bootstrap.servers': bootstrap, 'acks': 'all', 'enable.idempotence': True, **QUIET})


def consumer(kafka, bootstrap, group, *, from_beginning=False, on_assigned=None):
    c = kafka.Consumer({'bootstrap.servers': bootstrap, 'group.id': group, 'enable.auto.commit': False,
                        'auto.offset.reset': 'earliest', **QUIET})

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


def run(kafka, bootstrap, conn, *, groups=(handlers.DISPATCH, handlers.DELIVERY), idle_seconds=None,
        from_beginning=False, log=print, outbox_retry_seconds=OUTBOX_RETRY_SECONDS, telemetry=None):
    """Consume until no record arrives for `idle_seconds` after every group has its partitions
    (None: forever). Returns how many records ended in each outcome."""
    check_retry_seconds(outbox_retry_seconds)
    p = producer(kafka, bootstrap)
    assigned = set()
    last_record = time.monotonic()

    def on_assigned(group):
        nonlocal last_record
        assigned.add(group)
        last_record = time.monotonic()  # The idle time counts from when reading can start.
    consumers = {g: consumer(kafka, bootstrap, g, from_beginning=from_beginning, on_assigned=on_assigned)
                 for g in groups}
    stats = {'created': 0, 'duplicate': 0, 'conflict': 0, 'rejected': 0}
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
                outcome = handlers.handle(conn, group, message.key(), message.value(),
                                          partition=message.partition(), offset=message.offset(), telemetry=telemetry,
                                          trace_headers=trace_headers)
                if outcome.kind == 'rejected':
                    rejected = outcome.dlq
                    if not send(p, [(rejected.dlq_topic, None, events.compact(rejected.dlq_event))]):
                        raise DeadLetterUnavailable(f'{group}: DLQ {rejected.dlq_topic} not confirmed; '
                                                    f'offset {message.offset()} left uncommitted')
                publish_outbox(p, conn)
                last_outbox = time.monotonic()
                commit(c, group, message)
                stats[outcome.kind] += 1
                code = f' code={outcome.dlq.failure_code}' if outcome.dlq else ''
                if telemetry is None:
                    log(f'group={group} partition={message.partition()} offset={message.offset()} '
                        f'outcome={outcome.kind}{code}')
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
