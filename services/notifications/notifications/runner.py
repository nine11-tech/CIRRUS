"""S02-13 Kafka loop for the notifications service.

For each record: handle it (effect + receipt in one transaction), send a rejection to
the DLQ and wait for the broker to confirm, publish the outbox, and only then commit the
record's offset. A crash at any point before the commit means the record is read again,
and the receipt makes that second read a no-op. If the DLQ cannot be written, the loop
stops without committing, so nothing is acknowledged without being handled (S01-08).

Retries with backoff and alerting are S03-05; here a failure stops the loop.
"""
import time

from . import handlers, store
from .handlers import events

FLUSH_SECONDS = 30
QUIET = {'log_level': 3}


class DeadLetterUnavailable(RuntimeError):
    pass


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
        from_beginning=False, log=print):
    """Consume until no record arrives for `idle_seconds` after every group has its partitions
    (None: forever). Returns how many records ended in each outcome."""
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
                outcome = handlers.handle(conn, group, message.key(), message.value(),
                                          partition=message.partition(), offset=message.offset())
                if outcome.kind == 'rejected':
                    rejected = outcome.dlq
                    if not send(p, [(rejected.dlq_topic, None, events.compact(rejected.dlq_event))]):
                        raise DeadLetterUnavailable(f'{group}: DLQ {rejected.dlq_topic} not confirmed; '
                                                    f'offset {message.offset()} left uncommitted')
                publish_outbox(p, conn)
                c.commit(message=message, asynchronous=False)
                stats[outcome.kind] += 1
                code = f' code={outcome.dlq.failure_code}' if outcome.dlq else ''
                log(f'group={group} partition={message.partition()} offset={message.offset()} '
                    f'outcome={outcome.kind}{code}')
            if idle_seconds is not None and not got_any and len(assigned) == len(consumers) \
                    and time.monotonic() - last_record >= idle_seconds:
                return stats
    finally:
        for c in consumers.values():
            c.close()
        p.flush(FLUSH_SECONDS)
