"""S03-15 notification content: replaying the terminal event gives one notification with the
same content every time, and no biometric or recognition data reaches the inbox, the
outbox, the database or the logs.

Offline, on the S02-13 fixtures (tests/test_notifications.py): SQLite in a temporary
directory and the fake Kafka. `make notifications-check` repeats the replay and the
privacy check against a real broker.
"""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
import test_notifications as base  # noqa: E402
from notifications import content, handlers, runner, store  # noqa: E402
from notifications.handlers import events  # noqa: E402

RECIPIENT = 'synthetic-reviewer'
EXPECTED = {'title': 'Attendance finalized',
            'body': 'Attendance for session synthetic-session (module synthetic-module) '
                    'was finalized on 2026-01-01 at 10:01 UTC.'}

# 1.x metadata the consumer privacy profile admits (and the service must ignore), named
# after recognition and storage details. Values are unique markers, so finding one
# anywhere proves it leaked.
ADMITTED = {
    'similarity': 918273,
    'landmark_count': 918274,
    'crop_count': 918275,
    'match_distance': 918276,
    'object_etag': 'etag-zqmarker',
    'swift_container': 'store-zqmarker',
}
# 1.x fields the profile refuses: the record goes to the DLQ with no effect.
REFUSED = {
    'face_embedding': [0.125, 0.25, 0.5],
    'photo_bytes': 'aGVsbG8gZmFjZQ',
    'face_crop': 'zqcropmarker',
    'similarity_score': 918277,
    'landmarks': [[1, 2], [3, 4]],
    'object_ref': {'container': 'zqcontainer', 'object': 'zqobject', 'etag': 'zqetag'},
}
MARKERS = [*ADMITTED, *(str(v) for v in ADMITTED.values()), *REFUSED,
           'zqcropmarker', 'aGVsbG8gZmFjZQ', '0.125', 'zqcontainer', 'zqobject', 'zqetag', '918277']


def with_extra(name, value, event_id):
    event = base.terminal_event()
    event['schema_version'] = '1.1.0'
    event['event_id'] = event_id
    event['payload'][name] = value
    return events.compact(event)


def snapshot(conn):
    """The recipient's notifications, as the bytes a client would get."""
    return json.dumps(store.inbox_for(conn, RECIPIENT), sort_keys=True).encode()


class RenderTests(unittest.TestCase):
    def source(self, **fields):
        return {'module_id': 'synthetic-module', 'session_id': 'synthetic-session',
                'finalized_at': '2026-01-01T10:01:00Z', **fields}

    def test_content_comes_from_the_allowlisted_fields(self):
        self.assertEqual(content.render(self.source()), EXPECTED)
        self.assertEqual(content.FIELDS, ('module_id', 'session_id', 'finalized_at'))

    def test_other_fields_never_reach_the_text(self):
        noisy = self.source(**ADMITTED, **REFUSED, title='zq-title', body='zq-body')
        self.assertEqual(content.render(noisy), EXPECTED)

    def test_a_suspicious_identifier_gives_the_generic_text(self):
        generic = {'title': 'Attendance finalized', 'body': 'Attendance for one of your sessions was finalized.'}
        for field in ('module_id', 'session_id'):
            for value in ('session-face-01', 'EMBEDDING-7', 'crop_3', 'landmarks', 'similarity-9',
                          'obj-etag', 'swift-object', 'not an id', 'x' * 65, '', None, 7, b'session'):
                with self.subTest(field=field, value=value):
                    self.assertEqual(content.render(self.source(**{field: value})), generic)

    def test_an_unexpected_time_is_left_out(self):
        for value in (None, '2026-01-01 10:01:00', '2026-01-01T10:01:00+02:00', '२०२६-01-01T10:01:00Z', 5):
            with self.subTest(value=value):
                self.assertEqual(content.render(self.source(finalized_at=value))['body'],
                                 'Attendance for session synthetic-session (module synthetic-module) was finalized.')

    def test_fractional_seconds_give_the_same_text(self):
        self.assertEqual(content.render(self.source(finalized_at='2026-01-01T10:01:59.123456Z')), EXPECTED)


class ReplayTests(base.StoreCase):
    def both(self, event):
        outcome = self.dispatch(event)
        return outcome, self.deliver_outbox()

    def assert_one_notification(self):
        counts = self.counts()
        self.assertEqual((counts['requests'], counts['inbox'], counts['outbox']), (1, 1, 1))
        (item,) = store.inbox_for(self.conn, RECIPIENT)
        self.assertEqual({k: item[k] for k in ('title', 'body')}, EXPECTED)

    def test_repeated_delivery_gives_one_notification_with_identical_bytes(self):
        self.both(base.terminal_event())
        first, outbox = snapshot(self.conn), [bytes(r['value']) for r in self.conn.execute('SELECT value FROM outbox')]
        for _ in range(3):
            outcome, delivered = self.both(base.terminal_event())
            self.assertEqual(outcome.kind, 'duplicate')
            # Delivery replays the outbox row, which is still there (never marked published here).
            self.assertEqual([o.kind for o in delivered], ['duplicate'])
            self.assertEqual(snapshot(self.conn), first)
        self.assertEqual([bytes(r['value']) for r in self.conn.execute('SELECT value FROM outbox')], outbox)
        self.assert_one_notification()

    def test_a_second_event_id_first_gives_the_same_content(self):
        second = base.terminal_event()
        second['event_id'] = 'synthetic-attendance-generated-2'
        self.assertEqual(self.both(second)[0].kind, 'created')
        self.assertEqual(self.both(base.terminal_event())[0].kind, 'duplicate')
        self.assert_one_notification()

    def test_delivery_before_dispatch_waits_for_the_genuine_request(self):
        # The notification.requested record arrives at a database that has not seen the
        # terminal event yet (for example restored from a backup): it is quarantined with
        # no receipt, so the redelivery after dispatch is not taken for a duplicate.
        with tempfile.TemporaryDirectory() as tmp:
            other = store.connect(str(Path(tmp) / 'other.db'))
            handlers.handle(other, handlers.DISPATCH, *base.record(base.terminal_event()),
                            partition=0, offset=1, now=lambda: base.NOW)
            (row,) = store.unpublished(other)
            other.close()
        early = self.handle(handlers.DELIVERY, row['record_key'], row['value'])
        self.assertEqual(early.kind, 'conflict')
        self.assertEqual(self.counts()['inbox'], 0)
        self.dispatch(base.terminal_event())
        self.assertEqual(self.handle(handlers.DELIVERY, row['record_key'], row['value']).kind, 'created')
        self.assert_one_notification()

    def test_a_restart_and_a_replay_change_nothing(self):
        self.both(base.terminal_event())
        before = snapshot(self.conn)
        self.conn.close()
        self.conn = store.connect(self.path)
        self.addCleanup(self.conn.close)
        outcome, delivered = self.both(base.terminal_event())
        self.assertEqual((outcome.kind, [o.kind for o in delivered]), ('duplicate', ['duplicate']))
        self.assertEqual(snapshot(self.conn), before)
        self.assert_one_notification()

    def test_a_changed_body_is_quarantined_and_the_content_keeps_the_first_time(self):
        self.both(base.terminal_event())
        before = snapshot(self.conn)
        changed = base.terminal_event()
        changed['payload']['finalized_at'] = '2026-01-01T10:05:00Z'
        self.assertEqual(self.dispatch(changed).kind, 'conflict')
        self.assertEqual(self.conn.execute('SELECT reason FROM quarantine').fetchone()['reason'], 'content_changed')
        # Under a new event ID the same finalization is a duplicate: the first event fixed the time.
        changed['event_id'] = 'synthetic-attendance-generated-later'
        self.assertEqual(self.dispatch(changed).kind, 'duplicate')
        self.assertEqual(snapshot(self.conn), before)
        self.assert_one_notification()

    def test_a_request_from_before_s03_15_reads_without_a_time(self):
        self.both(base.terminal_event())
        self.conn.execute('UPDATE requests SET finalized_at = NULL')
        (item,) = store.inbox_for(self.conn, RECIPIENT)
        self.assertEqual(item['body'], 'Attendance for session synthetic-session (module synthetic-module) was finalized.')

    def test_the_inbox_item_has_ids_and_content_only(self):
        self.both(base.terminal_event())
        (item,) = store.inbox_for(self.conn, RECIPIENT)
        self.assertEqual(set(item), {'notification_id', 'recipient_id', 'session_id', 'module_id',
                                     'finalization_id', 'created_at', 'title', 'body'})


class ContentMigrationTests(unittest.TestCase):
    """A database from S02-13, whose requests had no finalized_at."""

    def test_old_requests_are_kept_and_new_ones_get_the_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'notifications.db')
            old = store.connect(path)
            old.close()
            raw = sqlite3.connect(path)
            raw.execute('ALTER TABLE requests DROP COLUMN finalized_at')
            raw.execute("INSERT INTO requests VALUES ('ntf-old', 'fin-old', ?, 'in_app', 'session-old', "
                        "'module-old', 'corr-old', 'sent', ?)", (RECIPIENT, base.NOW))
            raw.execute("INSERT INTO inbox VALUES ('ntf-old', ?, 'session-old', 'module-old', 'fin-old', ?)",
                        (RECIPIENT, base.NOW))
            raw.commit()
            raw.close()
            conn = store.connect(path)
            store.connect(path).close()  # Opening again changes nothing.
            try:
                handlers.handle(conn, handlers.DISPATCH, *base.record(base.terminal_event()),
                                partition=0, offset=1, now=lambda: base.NOW)
                rows = {r['notification_id']: r['finalized_at'] for r in conn.execute('SELECT * FROM requests')}
                self.assertEqual(rows.pop('ntf-old'), None)
                self.assertEqual(list(rows.values()), ['2026-01-01T10:01:00Z'])
                (item,) = store.inbox_for(conn, RECIPIENT)
                self.assertEqual(item['body'], 'Attendance for session session-old (module module-old) was finalized.')
            finally:
                conn.close()


def load_broker_check():
    """services/notifications/broker_check.py under its own name (scripts/kafka has one too)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        'notifications_broker_check', ROOT / 'services/notifications/broker_check.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeMessage:
    def __init__(self, value=None, error=None):
        self._value, self._error = value, error

    def value(self):
        return self._value

    def error(self):
        return self._error


class FakeKafka:
    """Just enough of confluent_kafka for read_all: a topic whose watermarks say `held`
    records exist, of which the consumer delivers `messages` (FakeMessage or None)."""

    def __init__(self, held, messages):
        self.held, self.messages = held, list(messages)
        fake = self

        class Consumer:
            def __init__(self, config):
                pass

            def list_topics(self, topic, timeout=None):
                return type('Metadata', (), {'topics': {topic: type('Topic', (), {'partitions': {0: None}})()}})()

            def get_watermark_offsets(self, partition, timeout=None):
                return 0, fake.held

            def subscribe(self, topics):
                pass

            def poll(self, timeout):
                return fake.messages.pop(0) if fake.messages else None

            def close(self):
                pass

        self.Consumer = Consumer
        self.TopicPartition = lambda topic, partition: (topic, partition)


class ReadAllTests(unittest.TestCase):
    """The real-broker privacy check reads every record or fails (S03-15 review)."""

    def setUp(self):
        self.check = load_broker_check()

    def test_every_record_is_returned(self):
        kafka = FakeKafka(2, [FakeMessage(b'one'), None, FakeMessage(b'two')])
        self.assertEqual(self.check.read_all(kafka, 'unused', 'notification.requested', timeout=5), ['one', 'two'])

    def test_a_partial_read_fails_instead_of_passing(self):
        kafka = FakeKafka(3, [FakeMessage(b'one')])
        with self.assertRaisesRegex(self.check.IncompleteRead, r'read 1 of 3 records'):
            self.check.read_all(kafka, 'unused', 'notification.requested', timeout=1)

    def test_a_consumer_error_fails(self):
        kafka = FakeKafka(2, [FakeMessage(b'one'), FakeMessage(error='synthetic broker error')])
        with self.assertRaisesRegex(self.check.IncompleteRead, r'consumer error after 1 of 2'):
            self.check.read_all(kafka, 'unused', 'notification.requested', timeout=5)

    def test_an_empty_topic_reads_as_empty(self):
        self.assertEqual(self.check.read_all(FakeKafka(0, []), 'unused', 'notification.requested', timeout=1), [])


class IdentifierBoundaryTests(base.StoreCase):
    """Which identifiers leave the service, and where (S03-15 review): exactly the contract IDs,
    as given; an ID outside the contract pattern never gets in."""

    INBOX_FIELDS = {'notification_id', 'recipient_id', 'session_id', 'module_id', 'finalization_id',
                    'created_at', 'title', 'body'}

    def finalize(self, **payload):
        """Dispatch and deliver a terminal event with payload overrides. The record is encoded
        without the producer-side check, as a broken or hostile producer could send it."""
        event = base.terminal_event()
        event['payload'].update(payload)
        key = str(event['payload']['session_id']).encode()   # the record key is the session ID
        outcome = self.handle(handlers.DISPATCH, key, events.compact(event))
        self.deliver_outbox()
        return event, outcome

    def requested_payloads(self):
        return [json.loads(bytes(row['value']))['payload']
                for row in self.conn.execute("SELECT value FROM outbox WHERE topic = 'notification.requested'")]

    def test_the_complete_inbox_item_holds_only_allowlisted_ids_and_text(self):
        event, _ = self.finalize()
        (item,) = store.inbox_for(self.conn, RECIPIENT)
        self.assertEqual(set(item), self.INBOX_FIELDS)
        payload = event['payload']
        for field in ('session_id', 'module_id', 'finalization_id'):
            self.assertEqual(item[field], payload[field])
        self.assertEqual(item['recipient_id'], RECIPIENT)
        self.assertEqual({k: item[k] for k in ('title', 'body')}, EXPECTED)

    def test_notification_requested_carries_exactly_the_contract_fields(self):
        event, _ = self.finalize()
        schema = json.loads((ROOT / 'contracts/kafka/v1/notification.requested.schema.json').read_text())
        (payload,) = self.requested_payloads()
        self.assertEqual(set(payload), set(schema['properties']['payload']['properties']))
        for field in ('session_id', 'module_id', 'finalization_id'):
            self.assertEqual(payload[field], event['payload'][field])

    def test_a_contract_valid_id_is_trusted_as_given_and_only_hidden_from_the_text(self):
        generic = 'Attendance for one of your sessions was finalized.'
        self.finalize(session_id='session-face-01')
        (item,) = store.inbox_for(self.conn, RECIPIENT)
        self.assertEqual(item['body'], generic)
        self.assertEqual(item['session_id'], 'session-face-01')
        self.assertEqual([p['session_id'] for p in self.requested_payloads()], ['session-face-01'])

    def test_an_id_outside_the_contract_pattern_is_refused_before_anything_is_kept(self):
        for n, value in enumerate(('not an id', 'x' * 65, '-leading-dash', 'a/b'), start=1):
            with self.subTest(value=value):
                _, outcome = self.finalize(session_id=value)
                self.assertEqual((outcome.kind, outcome.dlq.failure_code), ('rejected', 'schema_invalid'))
                # Only the DLQ letter is kept (S03-05 dead_letters), and it carries no body.
                counts = self.counts()
                self.assertEqual(counts.pop('dead_letters'), n)
                self.assertEqual(set(counts.values()), {0})
                self.assertNotIn(value, '\n'.join(self.conn.iterdump()))


class PrivacyTests(base.StoreCase):
    def assert_nowhere(self, *texts):
        dump = '\n'.join(self.conn.iterdump())
        for marker in MARKERS:
            for name, text in (('database', dump), *texts):
                with self.subTest(marker=marker, where=name):
                    self.assertNotIn(marker, text)

    def test_admitted_metadata_is_ignored_and_stored_nowhere(self):
        for i, (name, value) in enumerate(ADMITTED.items()):
            with self.subTest(name):
                outcome = self.handle(handlers.DISPATCH, b'synthetic-session', with_extra(name, value, f'synthetic-extra-{i}'))
                self.assertEqual(outcome.kind, 'created' if i == 0 else 'duplicate')
        self.deliver_outbox()
        outbox = b''.join(bytes(r['value']) for r in self.conn.execute('SELECT value FROM outbox')).decode()
        self.assert_nowhere(('outbox', outbox), ('inbox', snapshot(self.conn).decode()))
        self.assertEqual(self.counts()['inbox'], 1)
        (item,) = store.inbox_for(self.conn, RECIPIENT)
        self.assertEqual({k: item[k] for k in ('title', 'body')}, EXPECTED)

    def test_refused_fields_go_to_the_dlq_without_effect_or_trace(self):
        dlq = []
        for i, (name, value) in enumerate(REFUSED.items()):
            with self.subTest(name):
                outcome = self.handle(handlers.DISPATCH, b'synthetic-session', with_extra(name, value, f'synthetic-bad-{i}'))
                self.assertEqual((outcome.kind, outcome.dlq.failure_code), ('rejected', 'schema_invalid'))
                # The exact bytes sent to the DLQ and stored in dead_letters (S03-05).
                dlq.append(outcome.dlq.value.decode())
        counts = self.counts()
        self.assertEqual(counts.pop('dead_letters'), len(REFUSED))
        self.assertEqual(set(counts.values()), {0})
        self.assert_nowhere(('dlq', '\n'.join(dlq)))

    def test_runner_logs_and_produced_records_carry_no_biometric_data(self):
        values = [with_extra(n, v, f'synthetic-extra-{i}') for i, (n, v) in enumerate({**ADMITTED, **REFUSED}.items())]
        kafka = base.FakeKafka({'attendance.generated': [
            base.FakeMessage('attendance.generated', b'synthetic-session', v, i) for i, v in enumerate(values)]})
        lines = []
        stats = runner.run(kafka, 'fake:9092', self.conn, groups=(handlers.DISPATCH,), idle_seconds=0, log=lines.append)
        self.assertEqual((stats['created'], stats['duplicate'], stats['rejected']),
                         (1, len(ADMITTED) - 1, len(REFUSED)))
        requested = [(k, v) for t, k, v in kafka.produced if t == 'notification.requested']
        delivery = base.FakeKafka({'notification.requested': [
            base.FakeMessage('notification.requested', k, v, i) for i, (k, v) in enumerate(requested * 2)]})
        runner.run(delivery, 'fake:9092', self.conn, groups=(handlers.DELIVERY,), idle_seconds=0, log=lines.append)
        produced = '\n'.join(bytes(v).decode() for _, _, v in kafka.produced + delivery.produced)
        self.assert_nowhere(('logs', '\n'.join(lines)), ('produced', produced), ('inbox', snapshot(self.conn).decode()))
        self.assertEqual(self.counts()['inbox'], 1)


if __name__ == '__main__':
    unittest.main()
