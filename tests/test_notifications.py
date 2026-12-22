"""S02-13 notifications MVP: a duplicate event never creates a duplicate notification.

Offline: SQLite in a temporary directory and a fake Kafka for the runner. The same
scenario runs against a real broker in `make notifications-check`.
"""
import json
import math
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/notifications'))
from notifications import handlers, runner, store  # noqa: E402
from notifications.handlers import events  # noqa: E402

FIXTURES = ROOT / 'tests/fixtures/contracts/kafka'
NOW = '2026-01-01T10:02:00Z'


def terminal_event():
    return json.loads((FIXTURES / 'valid/attendance.generated.json').read_text())


def record(event, topic='attendance.generated'):
    return events.encode(topic, event)


class StoreCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / 'notifications.db')
        self.conn = store.connect(self.path)
        self.addCleanup(self.conn.close)
        self.offset = 0

    def handle(self, group, key, value):
        self.offset += 1
        return handlers.handle(self.conn, group, key, value, partition=0, offset=self.offset, now=lambda: NOW)

    def dispatch(self, event):
        return self.handle(handlers.DISPATCH, *record(event))

    def deliver_outbox(self):
        outcomes = []
        for row in store.unpublished(self.conn):
            outcomes.append(self.handle(handlers.DELIVERY, row['record_key'], row['value']))
        return outcomes

    def counts(self):
        return store.counts(self.conn)


class DispatchTests(StoreCase):
    def test_the_same_terminal_event_twice_gives_one_notification(self):
        first = self.dispatch(terminal_event())
        second = self.dispatch(terminal_event())
        self.assertEqual((first.kind, second.kind), ('created', 'duplicate'))
        self.assertEqual(first.notification_id, second.notification_id)
        self.deliver_outbox()
        self.deliver_outbox()
        counts = self.counts()
        self.assertEqual((counts['requests'], counts['inbox'], counts['outbox']), (1, 1, 1))
        self.assertEqual(len(store.inbox_for(self.conn, 'synthetic-reviewer')), 1)

    def test_a_second_event_for_the_same_finalization_gives_no_second_notification(self):
        again = terminal_event()
        again['event_id'] = 'synthetic-attendance-generated-2'
        self.assertEqual(self.dispatch(terminal_event()).kind, 'created')
        outcome = self.dispatch(again)
        self.assertEqual(outcome.kind, 'duplicate')
        self.assertEqual(self.counts()['requests'], 1)
        self.assertEqual(self.counts()['receipts'], 2)

    def test_a_different_finalization_is_a_different_notification(self):
        other = terminal_event()
        other['event_id'] = 'synthetic-attendance-generated-2'
        other['payload']['finalization_id'] = 'synthetic-finalization-2'
        first, second = self.dispatch(terminal_event()), self.dispatch(other)
        self.assertEqual((first.kind, second.kind), ('created', 'created'))
        self.assertNotEqual(first.notification_id, second.notification_id)

    def test_same_event_id_with_other_content_is_quarantined_without_effect(self):
        self.dispatch(terminal_event())
        changed = terminal_event()
        changed['payload']['finalization_id'] = 'synthetic-finalization-2'
        outcome = self.dispatch(changed)
        self.assertEqual(outcome.kind, 'conflict')
        counts = self.counts()
        self.assertEqual((counts['requests'], counts['quarantine'], counts['receipts']), (1, 1, 1))
        row = self.conn.execute('SELECT * FROM quarantine').fetchone()
        self.assertEqual((row['event_id'], row['source_topic'], row['source_offset'], row['reason']),
                         ('synthetic-attendance-generated', 'attendance.generated', 2, 'content_changed'))

    def test_a_second_event_that_contradicts_the_request_is_quarantined(self):
        # Same finalization and teacher under a new event ID, but another session or module.
        self.dispatch(terminal_event())
        for field in ('session_id', 'module_id'):
            with self.subTest(field):
                other = terminal_event()
                other['event_id'] = f'synthetic-contradiction-{field}'
                other['payload'][field] = f'synthetic-other-{field}'
                self.assertEqual(self.dispatch(other).kind, 'conflict')
        counts = self.counts()
        self.assertEqual((counts['requests'], counts['outbox'], counts['receipts'], counts['quarantine']),
                         (1, 1, 1, 2))
        reasons = {r['reason'] for r in self.conn.execute('SELECT reason FROM quarantine')}
        self.assertEqual(reasons, {'binding_mismatch'})

    def test_a_second_event_for_the_same_finalization_by_another_teacher_is_quarantined(self):
        # A finalization is made by one teacher: another finalized_by is a contradiction,
        # not a second recipient.
        self.dispatch(terminal_event())
        other = terminal_event()
        other['event_id'] = 'synthetic-other-teacher-event'
        other['payload']['finalized_by'] = 'synthetic-other-teacher'
        self.assertEqual(self.dispatch(other).kind, 'conflict')
        counts = self.counts()
        self.assertEqual((counts['requests'], counts['outbox'], counts['receipts'], counts['quarantine']),
                         (1, 1, 1, 1))
        self.assertEqual([r['recipient_id'] for r in self.conn.execute('SELECT recipient_id FROM requests')],
                         ['synthetic-reviewer'])
        self.assertEqual(self.conn.execute('SELECT reason FROM quarantine').fetchone()['reason'],
                         'binding_mismatch')

    def test_invalid_records_have_no_effect_and_go_to_the_dlq(self):
        invalid = (FIXTURES / 'invalid/attendance.generated.missing-correlation.json').read_bytes()
        cases = {'schema_invalid': invalid, 'malformed': b'{not json'}
        for code, value in cases.items():
            with self.subTest(code):
                outcome = self.handle(handlers.DISPATCH, b'synthetic-session', value)
                self.assertEqual(outcome.kind, 'rejected')
                self.assertEqual(outcome.dlq.failure_code, code)
                self.assertEqual(outcome.dlq.dlq_topic, 'attendance.generated.notifications-dispatch.dlq')
        counts = self.counts()
        self.assertEqual(counts.pop('dead_letters'), 2)  # S03-05: the DLQ letters, nothing else.
        self.assertEqual(set(counts.values()), {0})

    def test_requested_event_is_a_valid_contract_event_with_known_fields_only(self):
        event = json.loads((FIXTURES / 'consumer/compatible.json').read_text())[0]['event']
        compatible = terminal_event()
        compatible['schema_version'] = '1.1.0'
        compatible['payload']['processing_mode'] = event['payload']['processing_mode']
        self.handle(handlers.DISPATCH, b'synthetic-session', events.compact(compatible))
        (row,) = store.unpublished(self.conn)
        requested = json.loads(row['value'])
        events.contracts.validate_producer_event('notification.requested', requested)
        self.assertEqual(row['record_key'], b'synthetic-session')
        self.assertEqual(requested['correlation_id'], 'synthetic-correlation')
        self.assertEqual(requested['payload']['recipient_id'], 'synthetic-reviewer')
        self.assertNotIn('processing_mode', row['value'].decode())
        self.assertEqual(requested['event_id'], handlers.stable_id('nreq', requested['payload']['notification_id']))

    def test_notification_ids_do_not_depend_on_time_or_event_id(self):
        a = handlers.stable_id('ntf', 'synthetic-finalization', 'synthetic-reviewer', 'in_app')
        self.assertEqual(self.dispatch(terminal_event()).notification_id, a)
        self.assertRegex(a, r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')

    def test_a_failure_before_the_receipt_rolls_back_the_effect(self):
        with mock.patch.object(handlers, 'record_receipt', side_effect=sqlite3.OperationalError('disk full')):
            with self.assertRaises(sqlite3.OperationalError):
                self.dispatch(terminal_event())
        self.assertEqual(set(self.counts().values()), {0})
        self.assertEqual(self.dispatch(terminal_event()).kind, 'created')  # The redelivery.
        self.assertEqual(self.counts()['requests'], 1)

    def test_two_consumers_handling_the_same_event_at_once_make_one_notification(self):
        key, value = record(terminal_event())
        barrier, outcomes, errors = threading.Barrier(4), [], []

        def worker(offset):
            conn = store.connect(self.path)
            try:
                barrier.wait()
                outcomes.append(handlers.handle(conn, handlers.DISPATCH, key, value, partition=0, offset=offset).kind)
            except Exception as error:  # pragma: no cover - reported below
                errors.append(error)
            finally:
                conn.close()
        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(outcomes), ['created', 'duplicate', 'duplicate', 'duplicate'])
        self.assertEqual(self.counts()['requests'], 1)


class DeliveryTests(StoreCase):
    def test_delivery_marks_the_request_sent_once(self):
        self.dispatch(terminal_event())
        (nid,) = [r['notification_id'] for r in self.conn.execute('SELECT notification_id FROM requests')]
        self.assertEqual(store.request_status(self.conn, nid)['status'], 'queued')
        self.assertEqual([o.kind for o in self.deliver_outbox()], ['created'])
        self.assertEqual([o.kind for o in self.deliver_outbox()], ['duplicate'])
        body = store.request_status(self.conn, nid)
        self.assertEqual(body['status'], 'sent')
        schema = events.contracts.http_spec('notifications')['paths']['/requests/{notification_id}']['get']
        events.contracts.validator(schema['responses']['200']['content']['application/json']['schema']).validate(body)

    def test_a_request_with_another_id_for_the_same_target_is_not_delivered_twice(self):
        # Same finalization, teacher, session and module, but a notification ID dispatch never
        # recorded: not a second delivery, and no receipt.
        self.dispatch(terminal_event())
        self.deliver_outbox()
        other = json.loads((FIXTURES / 'valid/notification.requested.json').read_text())
        other['payload'].update(finalization_id='synthetic-finalization', notification_id='synthetic-other')
        outcome = self.handle(handlers.DELIVERY, *record(other, 'notification.requested'))
        self.assertEqual(outcome.kind, 'conflict')
        self.assertEqual(self.counts()['inbox'], 1)
        self.assertEqual(self.counts()['requests'], 1)

    def test_a_request_with_another_id_that_contradicts_the_finalization_is_quarantined(self):
        # Another notification ID for the same finalization, with another teacher, session or
        # module: not a duplicate of the delivered request, and nothing is written.
        self.dispatch(terminal_event())
        self.deliver_outbox()
        stored = [dict(r) for r in self.conn.execute('SELECT * FROM requests')]
        for field in ('recipient_id', 'session_id', 'module_id'):
            with self.subTest(field):
                other = json.loads((FIXTURES / 'valid/notification.requested.json').read_text())
                other['event_id'] = f'synthetic-other-{field}'
                other['payload'].update({'notification_id': f'synthetic-other-{field}',
                                         field: f'synthetic-other-{field}'})
                outcome = self.handle(handlers.DELIVERY, *record(other, 'notification.requested'))
                self.assertEqual(outcome.kind, 'conflict')
                self.assertEqual([dict(r) for r in self.conn.execute('SELECT * FROM requests')], stored)
                self.assertEqual(self.counts()['inbox'], 1)
        receipts = self.conn.execute('SELECT COUNT(*) FROM receipts WHERE consumer = ?',
                                     (handlers.DELIVERY,)).fetchone()[0]
        self.assertEqual(receipts, 1)  # Only the genuine delivery.
        reasons = [r['reason'] for r in self.conn.execute('SELECT reason FROM quarantine')]
        self.assertEqual(reasons, ['binding_mismatch'] * 3)

    def test_a_request_dispatch_never_recorded_is_quarantined(self):
        # S01-08: only notifications-dispatch produces notification.requested, and it records
        # the request before the event can be published. An event without one is not trusted.
        event = json.loads((FIXTURES / 'valid/notification.requested.json').read_text())
        kinds = [self.handle(handlers.DELIVERY, *record(event, 'notification.requested')).kind for _ in range(2)]
        self.assertEqual(kinds, ['conflict', 'conflict'])
        counts = self.counts()
        self.assertEqual((counts['requests'], counts['inbox'], counts['receipts']), (0, 0, 0))
        self.assertIsNone(store.request_status(self.conn, 'synthetic-notification'))

    def test_a_forged_request_first_cannot_block_the_genuine_one(self):
        # A schema-valid request arrives before the genuine one, with the genuine event ID and
        # business binding but another notification ID. It must not take the event ID's
        # receipt: the genuine event, arriving next (also after reopening the database),
        # still delivers.
        for reopen in (False, True):
            with self.subTest(reopen=reopen):
                self.conn.close()
                self.path = str(Path(self.path).with_name(f'reopen-{reopen}.db'))
                self.conn = store.connect(self.path)
                self.dispatch(terminal_event())
                (row,) = store.unpublished(self.conn)
                genuine = json.loads(row['value'])
                forged = json.loads(row['value'])
                forged['payload']['notification_id'] = 'synthetic-forged-notification'
                self.assertEqual(self.handle(handlers.DELIVERY, *record(forged, 'notification.requested')).kind,
                                 'conflict')
                if reopen:
                    self.conn.close()
                    self.conn = store.connect(self.path)
                outcome = self.handle(handlers.DELIVERY, row['record_key'], row['value'])
                self.assertEqual(outcome.kind, 'created')
                self.assertEqual(store.request_status(self.conn, genuine['payload']['notification_id'])['status'],
                                 'sent')
                self.assertEqual(self.counts()['inbox'], 1)
                reasons = [r['reason'] for r in self.conn.execute('SELECT reason FROM quarantine')]
                self.assertEqual(reasons, ['binding_mismatch'])
        self.addCleanup(self.conn.close)

    def test_an_event_id_not_derived_from_the_notification_is_quarantined(self):
        self.dispatch(terminal_event())
        (row,) = store.unpublished(self.conn)
        other = json.loads(row['value'])
        other['event_id'] = 'synthetic-other-event-id'
        self.assertEqual(self.handle(handlers.DELIVERY, *record(other, 'notification.requested')).kind, 'conflict')
        self.assertEqual((self.counts()['inbox'], self.counts()['receipts']), (0, 1))  # Dispatch's only.
        self.assertEqual(self.handle(handlers.DELIVERY, row['record_key'], row['value']).kind, 'created')

    def test_legacy_requests_that_disagree_on_a_finalization_are_never_delivered(self):
        # An earlier version could record two requests for one finalization with different
        # teachers. Neither is delivered: both are quarantined until resolved by hand.
        event = terminal_event()
        payload = event['payload']
        values = []
        for recipient in ('synthetic-reviewer', 'synthetic-other-teacher'):
            nid = handlers.stable_id('ntf', payload['finalization_id'], recipient, handlers.CHANNEL)
            self.conn.execute('INSERT INTO requests (notification_id, finalization_id, recipient_id, channel, '
                              "session_id, module_id, correlation_id, status, created_at) "
                              "VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?)",
                              (nid, payload['finalization_id'], recipient, handlers.CHANNEL, payload['session_id'],
                               payload['module_id'], event['correlation_id'], NOW))
            requested = json.loads((FIXTURES / 'valid/notification.requested.json').read_text())
            requested['event_id'] = handlers.stable_id('nreq', nid)
            requested['payload'].update(notification_id=nid, recipient_id=recipient,
                                        finalization_id=payload['finalization_id'],
                                        session_id=payload['session_id'], module_id=payload['module_id'])
            values.append(requested)
        for requested in values:
            with self.subTest(recipient=requested['payload']['recipient_id']):
                outcome = self.handle(handlers.DELIVERY, *record(requested, 'notification.requested'))
                self.assertEqual(outcome.kind, 'conflict')
        statuses = {r['status'] for r in self.conn.execute('SELECT status FROM requests')}
        self.assertEqual((statuses, self.counts()['inbox']), ({'queued'}, 0))

    def test_a_request_that_does_not_match_the_stored_one_changes_nothing(self):
        # Same notification ID as the queued request, but other references: not delivered, the
        # request stays queued with its own references, and the right event still delivers.
        self.dispatch(terminal_event())
        (row,) = store.unpublished(self.conn)
        genuine = json.loads(row['value'])
        stored = dict(self.conn.execute('SELECT * FROM requests').fetchone())
        for field in ('session_id', 'module_id', 'finalization_id', 'recipient_id'):
            with self.subTest(field):
                forged = json.loads(row['value'])  # Keeps the genuine event ID.
                forged['payload'][field] = f'synthetic-other-{field}'
                key, value = record(forged, 'notification.requested')
                self.assertEqual(self.handle(handlers.DELIVERY, key, value).kind, 'conflict')
                self.assertEqual(dict(self.conn.execute('SELECT * FROM requests').fetchone()), stored)
                self.assertEqual(self.counts()['inbox'], 0)
        receipts = self.conn.execute('SELECT COUNT(*) FROM receipts WHERE consumer = ?',
                                     (handlers.DELIVERY,)).fetchone()[0]
        self.assertEqual(receipts, 0)
        reasons = [r['reason'] for r in self.conn.execute('SELECT reason FROM quarantine')]
        self.assertEqual(reasons, ['binding_mismatch'] * 4)
        self.assertEqual(self.handle(handlers.DELIVERY, *record(genuine, 'notification.requested')).kind, 'created')
        self.assertEqual(store.request_status(self.conn, genuine['payload']['notification_id'])['status'], 'sent')

    def test_invalid_request_is_rejected_to_the_delivery_dlq(self):
        invalid = (FIXTURES / 'invalid/notification.requested.unsupported-version.json').read_bytes()
        outcome = self.handle(handlers.DELIVERY, b'synthetic-session', invalid)
        self.assertEqual((outcome.kind, outcome.dlq.failure_code), ('rejected', 'unsupported_version'))
        self.assertEqual(outcome.dlq.dlq_topic, 'notification.requested.notifications-delivery.dlq')


REASON_COLUMN = ("    reason           TEXT NOT NULL CHECK (reason IN ('content_changed', "
                 "'binding_mismatch')),\n")


class MigrationTests(StoreCase):
    """A database written by the first S02-13 version, whose quarantine had no reason column."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / 'notifications.db')
        self.assertIn(REASON_COLUMN, store.SCHEMA)
        old = sqlite3.connect(self.path)
        old.executescript(store.SCHEMA.replace(REASON_COLUMN, ''))
        old.execute('INSERT INTO quarantine VALUES (?, ?, ?, ?, ?, ?, ?)',
                    (handlers.DISPATCH, 'synthetic-old-event', '0' * 64, 'attendance.generated', 0, 7, NOW))
        old.commit()
        old.close()
        self.conn = store.connect(self.path)
        self.addCleanup(self.conn.close)
        self.offset = 100

    def test_the_old_quarantine_row_is_kept_as_content_changed(self):
        store.connect(self.path).close()  # Opening again changes nothing.
        rows = [dict(r) for r in self.conn.execute('SELECT * FROM quarantine')]
        self.assertEqual(rows, [{'consumer': handlers.DISPATCH, 'event_id': 'synthetic-old-event',
                                 'content_hash': '0' * 64, 'source_topic': 'attendance.generated',
                                 'source_partition': 0, 'source_offset': 7, 'received_at': NOW,
                                 'reason': 'content_changed'}])

    def test_a_new_conflict_is_quarantined_after_the_upgrade(self):
        self.dispatch(terminal_event())
        other = terminal_event()
        other['event_id'] = 'synthetic-contradiction'
        other['payload']['session_id'] = 'synthetic-other-session'
        self.assertEqual(self.dispatch(other).kind, 'conflict')
        reasons = [r['reason'] for r in self.conn.execute('SELECT reason FROM quarantine ORDER BY source_offset')]
        self.assertEqual(reasons, ['content_changed', 'binding_mismatch'])
        with self.assertRaises(sqlite3.IntegrityError):  # The added column keeps its CHECK.
            self.conn.execute("UPDATE quarantine SET reason = 'synthetic-other'")


class IncompatibleQuarantineTests(unittest.TestCase):
    """A quarantine table whose reason column exists but is nullable and has no CHECK."""
    LOOSE = "    reason           TEXT,\n"

    def make(self, *reasons):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'notifications.db'
        self.assertIn(REASON_COLUMN, store.SCHEMA)
        db = sqlite3.connect(path)
        db.executescript(store.SCHEMA.replace(REASON_COLUMN, self.LOOSE))
        for offset, reason in enumerate(reasons):
            db.execute('INSERT INTO quarantine (consumer, event_id, content_hash, source_topic, source_partition, '
                       'source_offset, reason, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                       (handlers.DISPATCH, f'synthetic-{offset}', '0' * 64, 'attendance.generated', 0, offset,
                        reason, NOW))
        db.commit()
        db.close()
        return path

    def test_valid_rows_are_kept_and_the_constraints_restored(self):
        path = self.make('content_changed', 'binding_mismatch')
        conn = store.connect(path)
        self.addCleanup(conn.close)
        rows = [(r['event_id'], r['reason']) for r in conn.execute('SELECT * FROM quarantine ORDER BY source_offset')]
        self.assertEqual(rows, [('synthetic-0', 'content_changed'), ('synthetic-1', 'binding_mismatch')])
        for reason in (None, 'synthetic-unknown'):
            with self.subTest(reason=reason), self.assertRaises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO quarantine VALUES ('c', 'e', 'h', 't', 0, 99, ?, 'now')", (reason,))
        store.connect(path).close()  # Opening again changes nothing.
        self.assertEqual(conn.execute('SELECT COUNT(*) FROM quarantine').fetchone()[0], 2)

    def test_rows_without_a_valid_reason_stop_the_service_unchanged(self):
        for reasons in ((None,), ('content_changed', 'synthetic-unknown')):
            with self.subTest(reasons=reasons):
                path = self.make(*reasons)
                with self.assertRaisesRegex(store.IncompatibleDatabase, 'Nothing was changed'):
                    store.connect(path)
                check = sqlite3.connect(path)
                self.assertEqual(len(check.execute('SELECT * FROM quarantine').fetchall()), len(reasons))
                self.assertIn('reason           TEXT,', check.execute(
                    "SELECT sql FROM sqlite_master WHERE name = 'quarantine'").fetchone()[0])
                check.close()


class FakeMessage:
    def __init__(self, topic, key, value, offset):
        self._args = (topic, key, value, offset)

    def topic(self):
        return self._args[0]

    def key(self):
        return self._args[1]

    def value(self):
        return self._args[2]

    def partition(self):
        return 0

    def offset(self):
        return self._args[3]

    def error(self):
        return None


class FakeKafka:
    """Just enough of confluent_kafka for runner.run: queued messages, recorded produces and commits."""
    OFFSET_BEGINNING = -2

    def __init__(self, messages, fail_topics=(), failures_before_recovery=None, commit_result=None):
        self.queues = {topic: list(items) for topic, items in messages.items()}
        self.produced, self.commits, self.fail_topics = [], [], set(fail_topics)
        # How many deliveries to fail_topics fail before the broker is back (None: never back).
        self.failures_left = failures_before_recovery
        # What commit returns: by default one TopicPartition-like result without error.
        self.commit_result = commit_result
        kafka = self

        class Producer:
            def __init__(self, config):
                self.pending = []

            def produce(self, topic, key=None, value=None, on_delivery=None):
                self.pending.append((topic, key, value, on_delivery))

            def flush(self, timeout=None):
                for topic, key, value, callback in self.pending:
                    failed = topic in kafka.fail_topics and kafka.failures_left != 0
                    if failed and kafka.failures_left is not None:
                        kafka.failures_left -= 1
                    if not failed:
                        kafka.produced.append((topic, key, value))
                    if callback:
                        callback(object() if failed else None, None)
                self.pending = []
                return 0

        class Consumer:
            def __init__(self, config):
                self.group = config['group.id']

            def subscribe(self, topics, on_assign=None):
                self.topic = topics[0]
                on_assign(self, [])

            def assign(self, partitions):
                pass

            def poll(self, timeout):
                queue = kafka.queues.get(self.topic, [])
                return queue.pop(0) if queue else None

            def commit(self, message=None, asynchronous=True):
                kafka.commits.append((self.group, message.offset()))
                if kafka.commit_result is not None:
                    return kafka.commit_result(message)
                return [mock.Mock(topic=message.topic(), partition=0, offset=message.offset() + 1, error=None)]

            def close(self):
                pass
        self.Producer, self.Consumer = Producer, Consumer


class RunnerTests(StoreCase):
    def run_once(self, kafka, groups=(handlers.DISPATCH,), **options):
        options = {'sleep': lambda seconds: None, 'alert': lambda line: None, 'log': lambda line: None, **options}
        return runner.run(kafka, 'fake:9092', self.conn, groups=groups, idle_seconds=0, **options)

    def messages(self, *values):
        key, value = record(terminal_event())
        return {'attendance.generated': [FakeMessage('attendance.generated', key, v or value, i)
                                         for i, v in enumerate(values)]}

    def test_duplicate_records_commit_and_publish_one_request(self):
        kafka = FakeKafka(self.messages(None, None))
        stats = self.run_once(kafka)
        self.assertEqual((stats['created'], stats['duplicate']), (1, 1))
        self.assertEqual(kafka.commits, [(handlers.DISPATCH, 0), (handlers.DISPATCH, 1)])
        self.assertEqual([p[0] for p in kafka.produced], ['notification.requested'])
        self.assertEqual(store.unpublished(self.conn), [])

    def test_rejection_is_in_the_dlq_before_its_offset_is_committed(self):
        kafka = FakeKafka(self.messages(b'{broken'))
        self.assertEqual(self.run_once(kafka)['rejected'], 1)
        (topic, key, value), = kafka.produced
        self.assertEqual(topic, 'attendance.generated.notifications-dispatch.dlq')
        events.contracts.validate_producer_event('delivery.failed', json.loads(value))
        self.assertEqual(kafka.commits, [(handlers.DISPATCH, 0)])

    def test_unconfirmed_dlq_stops_without_committing(self):
        kafka = FakeKafka(self.messages(b'{broken'), fail_topics={'attendance.generated.notifications-dispatch.dlq'})
        with self.assertRaises(runner.DeadLetterUnavailable):
            self.run_once(kafka)
        self.assertEqual(kafka.commits, [])

    def test_unpublished_outbox_is_kept_and_sent_with_the_same_bytes_later(self):
        kafka = FakeKafka(self.messages(None), fail_topics={'notification.requested'})
        self.run_once(kafka)
        self.assertEqual(kafka.commits, [(handlers.DISPATCH, 0)])  # The effect and its outbox row are durable.
        (row,) = store.unpublished(self.conn)
        retry = FakeKafka({})
        self.run_once(retry)
        self.assertEqual(retry.produced, [('notification.requested', row['record_key'], row['value'])])
        self.assertEqual(store.unpublished(self.conn), [])

    def test_unsent_outbox_is_retried_while_no_record_arrives(self):
        # The broker refuses the first publish, then comes back. No other input record arrives,
        # yet the notification.requested event is sent while the runner idles.
        kafka = FakeKafka(self.messages(None), fail_topics={'notification.requested'}, failures_before_recovery=1)
        lines = []
        runner.run(kafka, 'fake:9092', self.conn, groups=(handlers.DISPATCH,), idle_seconds=1,
                   outbox_retry_seconds=0.05, log=lines.append)
        self.assertEqual(kafka.commits, [(handlers.DISPATCH, 0)])
        self.assertEqual([p[0] for p in kafka.produced], ['notification.requested'])
        self.assertEqual(store.unpublished(self.conn), [])
        self.assertIn('outbox retry: sent=1', lines)

    def test_a_broker_still_down_at_idle_stop_leaves_the_row_for_the_next_start(self):
        kafka = FakeKafka(self.messages(None), fail_topics={'notification.requested'})
        lines = []
        runner.run(kafka, 'fake:9092', self.conn, groups=(handlers.DISPATCH,), idle_seconds=0.3,
                   outbox_retry_seconds=0.05, log=lines.append)
        self.assertEqual(len(store.unpublished(self.conn)), 1)
        self.assertTrue(any('1 outbox rows unsent' in line for line in lines), lines)

    def test_outbox_retry_interval_must_be_finite_and_above_zero(self):
        # 0 or less would resend on every empty poll; NaN or infinity would never resend.
        # 10**400 overflows math.isfinite(); 10**5000 cannot even be printed with repr().
        for value in (0, -1, 0.0, float('nan'), float('inf'), True, '5', None, 3601, 3600.5,
                      10 ** 400, -(10 ** 400), 10 ** 5000):
            with self.subTest(value=value):
                kafka = FakeKafka(self.messages(None))
                with self.assertRaisesRegex(ValueError, 'outbox_retry_seconds must be'):
                    runner.run(kafka, 'fake:9092', self.conn, groups=(handlers.DISPATCH,), idle_seconds=0,
                               outbox_retry_seconds=value, log=lambda line: None)
                self.assertEqual((kafka.commits, kafka.produced), ([], []))

    def test_an_unconfirmed_offset_commit_stops_processing(self):
        results = {
            'partition error': lambda m: [mock.Mock(topic=m.topic(), partition=0, error='NOT_COORDINATOR')],
            'no result': lambda m: None,
            'exception': lambda m: (_ for _ in ()).throw(RuntimeError('broker gone')),
            # Only one result for this record's topic and partition at offset + 1 confirms it.
            'empty result': lambda m: [],
            'another partition': lambda m: [mock.Mock(topic=m.topic(), partition=1,
                                                      offset=m.offset() + 1, error=None)],
            'another topic': lambda m: [mock.Mock(topic='notification.requested', partition=0,
                                                  offset=m.offset() + 1, error=None)],
            'the same offset, not the next': lambda m: [mock.Mock(topic=m.topic(), partition=0,
                                                                  offset=m.offset(), error=None)],
            'an extra result': lambda m: [mock.Mock(topic=m.topic(), partition=0, offset=m.offset() + 1,
                                                    error=None)] * 2,
        }
        for name, result in results.items():
            with self.subTest(name):
                self.conn.execute('DELETE FROM receipts')
                kafka = FakeKafka(self.messages(None, None), commit_result=result)
                with self.assertRaises(runner.CommitFailed):
                    self.run_once(kafka)
                self.assertEqual(kafka.commits, [(handlers.DISPATCH, 0)])  # Only the first was tried.
                self.assertEqual(len(kafka.queues['attendance.generated']), 1)  # The second was not read.

    def test_dispatch_and_delivery_together_make_one_inbox_entry(self):
        kafka = FakeKafka(self.messages(None, None))
        self.run_once(kafka)
        delivered = FakeKafka({'notification.requested': [
            FakeMessage('notification.requested', k, v, i) for i, (_, k, v) in enumerate(kafka.produced * 2)]})
        stats = self.run_once(delivered, groups=(handlers.DELIVERY,))
        self.assertEqual((stats['created'], stats['duplicate']), (1, 1))
        self.assertEqual(len(store.inbox_for(self.conn, 'synthetic-reviewer')), 1)


DISPATCH_DLQ = 'attendance.generated.notifications-dispatch.dlq'


def flaky(failures, error=None):
    """handlers.handle that raises `error` (a locked database by default) for the first
    `failures` calls, then handles normally. failures=None: never recovers."""
    state = {'left': failures, 'attempts': []}

    def handle(conn, group, key, value, **position):
        state['attempts'].append(position['attempt'])
        if state['left'] is None or state['left'] > 0:
            if state['left'] is not None:
                state['left'] -= 1
            raise error or sqlite3.OperationalError('database is locked')
        return handlers.handle(conn, group, key, value, **position)
    return handle, state


class ReliabilityTests(StoreCase):
    """S03-05: retries with backoff, poison records in the DLQ once, with a trace."""
    run_once = RunnerTests.run_once
    messages = RunnerTests.messages

    def dlq_records(self, kafka):
        return [json.loads(value) for topic, _, value in kafka.produced if topic == DISPATCH_DLQ]

    def test_a_conflict_is_quarantined_and_committed_without_a_dlq_event(self):
        # delivery.failed v1 has no code for a conflict, and a new enum value would break older
        # DLQ readers, so a conflict stays in the local quarantine table, as before S03-05.
        changed = terminal_event()
        changed['payload']['finalized_at'] = '2026-01-01T10:05:00Z'
        kafka = FakeKafka({'attendance.generated': [
            FakeMessage('attendance.generated', *record(terminal_event()), 0),
            FakeMessage('attendance.generated', *record(changed), 1)]})
        stats = self.run_once(kafka)
        self.assertEqual((stats['created'], stats['conflict']), (1, 1))
        self.assertEqual(self.dlq_records(kafka), [])
        self.assertEqual(kafka.commits, [(handlers.DISPATCH, 0), (handlers.DISPATCH, 1)])
        row = self.conn.execute('SELECT event_id, source_offset, reason FROM quarantine').fetchone()
        self.assertEqual(tuple(row), (changed['event_id'], 1, 'content_changed'))
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM dead_letters').fetchone()[0], 0)

    def test_a_replayed_poison_record_reaches_the_dlq_once(self):
        first = FakeKafka(self.messages(b'{broken'))
        self.run_once(first)
        lines = []
        replay = FakeKafka(self.messages(b'{broken'))  # The same record at the same coordinates.
        stats = self.run_once(replay, log=lines.append)
        self.assertEqual(stats['rejected'], 1)
        self.assertEqual(len(self.dlq_records(first)), 1)
        self.assertEqual(self.dlq_records(replay), [])
        self.assertEqual(replay.commits, [(handlers.DISPATCH, 0)])
        self.assertTrue(any('dlq=already' in line and 'code=malformed' in line for line in lines), lines)

    def test_a_letter_whose_send_was_not_confirmed_is_sent_again_with_the_same_bytes(self):
        down = FakeKafka(self.messages(b'{broken'), fail_topics={DISPATCH_DLQ})
        with self.assertRaises(runner.DeadLetterUnavailable):
            self.run_once(down)
        (letter,) = self.conn.execute('SELECT value, sent_at FROM dead_letters').fetchall()
        self.assertIsNone(letter['sent_at'])
        back = FakeKafka(self.messages(b'{broken'))
        self.run_once(back)
        self.assertEqual(back.produced, [(DISPATCH_DLQ, None, bytes(letter['value']))])
        self.assertIsNotNone(self.conn.execute('SELECT sent_at FROM dead_letters').fetchone()['sent_at'])

    def test_a_crash_between_dlq_confirmation_and_record_resends_the_same_letter(self):
        # At least once: the broker confirmed the letter, then the process stopped before
        # sent_at was written. The next read sends it again with the same event ID.
        first = FakeKafka(self.messages(b'{broken'))
        with mock.patch.object(store, 'mark_dead_letter_sent', side_effect=SystemExit('synthetic crash')):
            with self.assertRaises(SystemExit):
                self.run_once(first)
        self.assertEqual(first.commits, [])  # Stopped before the commit: the record is read again.
        restart = FakeKafka(self.messages(b'{broken'))
        self.run_once(restart)
        (sent_before,), (sent_again,) = self.dlq_records(first), self.dlq_records(restart)
        self.assertEqual(sent_before, sent_again)
        self.assertEqual(sent_before['event_id'], sent_again['event_id'])  # The deduplication key.
        self.assertIsNotNone(self.conn.execute('SELECT sent_at FROM dead_letters').fetchone()['sent_at'])
        replay = FakeKafka(self.messages(b'{broken'))
        self.run_once(replay)
        self.assertEqual(self.dlq_records(replay), [])  # Recorded now: no third copy.

    def test_a_busy_database_when_recording_the_letter_is_retried(self):
        original = store.mark_dead_letter_sent
        calls = []

        def busy_once(conn, letter, now):
            calls.append(now)
            if len(calls) == 1:
                raise sqlite3.OperationalError('database is locked')
            return original(conn, letter, now)
        kafka = FakeKafka(self.messages(b'{broken'))
        with mock.patch.object(store, 'mark_dead_letter_sent', side_effect=busy_once):
            self.run_once(kafka)
        self.assertEqual(len(calls), 2)
        self.assertIsNotNone(self.conn.execute('SELECT sent_at FROM dead_letters').fetchone()['sent_at'])

    def test_a_letter_that_cannot_be_recorded_alerts_and_still_commits(self):
        alerts = []
        kafka = FakeKafka(self.messages(b'{broken'))
        with mock.patch.object(store, 'mark_dead_letter_sent',
                               side_effect=sqlite3.OperationalError('database is locked')):
            self.run_once(kafka, alert=alerts.append)
        self.assertEqual(kafka.commits, [(handlers.DISPATCH, 0)])  # The DLQ handoff is durable.
        self.assertEqual(len(self.dlq_records(kafka)), 1)
        self.assertEqual(len(alerts), 1)
        self.assertIn('a replay sends it again', alerts[0])

    def test_consumers_poll_within_the_whole_retry_budget(self):
        configs = []
        kafka = FakeKafka(self.messages(None))
        original = kafka.Consumer

        def capturing(config):
            configs.append(config)
            return original(config)
        kafka.Consumer = capturing
        self.run_once(kafka, groups=(handlers.DISPATCH, handlers.DELIVERY))
        # Handle, DLQ send and record each retried with the default policy (4 attempts of up
        # to 30 s plus 37.2 s of waits), then one flush and the commit: one record. The loop
        # handles a record from each of the two groups before it polls either again.
        record = 3 * (4 * 30 + 37.2) + 2 * 30
        expected = math.ceil(2 * record * 1.5 * 1000)
        self.assertEqual(runner.poll_interval_ms(runner.retry.DEFAULT), math.ceil(record * 1.5 * 1000))
        self.assertEqual(runner.poll_interval_ms(runner.retry.DEFAULT, 2), expected)
        self.assertEqual(len(configs), 2)
        self.assertTrue(all(c['max.poll.interval.ms'] == expected for c in configs), configs)
        for groups in (0, -1, True, 1.5):
            with self.subTest(groups=groups), self.assertRaises(ValueError):
                runner.poll_interval_ms(runner.retry.DEFAULT, groups)

    def test_worst_case_records_in_both_groups_fit_each_consumers_poll_interval(self):
        # Every record takes the whole one-record budget (the clock jumps by it in handle), and
        # both groups have records. A consumer's next poll then waits for the other group's
        # record too: the gap between two polls of one consumer must stay within its interval.
        policy = runner.retry.DEFAULT
        budget = sum(policy.worst_case_seconds(s) for s in
                     (store.BUSY_TIMEOUT_SECONDS, runner.FLUSH_SECONDS, store.BUSY_TIMEOUT_SECONDS))
        budget += 2 * runner.FLUSH_SECONDS
        clock, polls, configs = [0.0], {}, []
        k, v = record(terminal_event())
        kafka = FakeKafka({'attendance.generated': [FakeMessage('attendance.generated', k, v, i) for i in range(2)],
                           'notification.requested': [FakeMessage('notification.requested', b'synthetic', b'{}', i)
                                                      for i in range(2)]})
        consumer_class = kafka.Consumer

        def capturing(config):
            configs.append(config)
            consumer = consumer_class(config)
            poll = consumer.poll

            def timed_poll(timeout):
                polls.setdefault(config['group.id'], []).append(clock[0])
                return poll(timeout)
            consumer.poll = timed_poll
            return consumer
        kafka.Consumer = capturing

        def slow_handle(conn, group, key, value, **position):
            clock[0] += budget
            return handlers.handle(conn, group, key, value, **position)
        self.run_once(kafka, groups=(handlers.DISPATCH, handlers.DELIVERY), handle=slow_handle)
        interval = {c['group.id']: c['max.poll.interval.ms'] / 1000 for c in configs}
        self.assertEqual(set(polls), {handlers.DISPATCH, handlers.DELIVERY})
        for group, times in polls.items():
            gaps = [later - earlier for earlier, later in zip(times, times[1:])]
            with self.subTest(group=group):
                self.assertGreaterEqual(max(gaps), 2 * budget)  # Both groups were under pressure.
                self.assertLessEqual(max(gaps), interval[group])

    def test_a_policy_that_cannot_fit_the_poll_interval_is_refused_before_reading(self):
        slow = runner.retry.RetryPolicy(max_attempts=10, base_seconds=1, factor=2, max_seconds=12)
        kafka = FakeKafka(self.messages(None))
        with self.assertRaisesRegex(ValueError, 'max.poll.interval.ms'):
            self.run_once(kafka, policy=slow)
        self.assertEqual((kafka.produced, kafka.commits), ([], []))
        self.assertEqual(self.counts()['requests'], 0)

    def test_a_transient_failure_is_retried_with_backoff_and_then_handled(self):
        handle, state = flaky(2)
        waits = []
        kafka = FakeKafka(self.messages(None))
        stats = self.run_once(kafka, handle=handle, sleep=waits.append, rand=lambda: 0.5)
        self.assertEqual(stats['created'], 1)
        self.assertEqual(state['attempts'], [1, 2, 3])
        self.assertEqual(waits, [1.0, 5.0])
        self.assertEqual(self.dlq_records(kafka), [])
        self.assertEqual(self.counts()['requests'], 1)

    def test_exhausted_retries_go_to_the_dlq_with_the_real_attempt_count_and_alert(self):
        handle, state = flaky(None)
        waits, alerts = [], []
        kafka = FakeKafka(self.messages(None))
        stats = self.run_once(kafka, handle=handle, sleep=waits.append, rand=lambda: 0.5, alert=alerts.append)
        self.assertEqual(stats['exhausted'], 1)
        self.assertEqual(state['attempts'], [1, 2, 3, 4])
        self.assertEqual(waits, [1.0, 5.0, 25.0])
        (failed,) = self.dlq_records(kafka)
        events.contracts.validate_producer_event('delivery.failed', failed)
        self.assertEqual((failed['payload']['failure_code'], failed['payload']['attempt']),
                         ('dependency_unavailable', 4))
        self.assertEqual(failed['correlation_id'], terminal_event()['correlation_id'])
        self.assertEqual(kafka.commits, [(handlers.DISPATCH, 0)])  # The DLQ handoff is durable.
        self.assertEqual(len(alerts), 1)
        self.assertIn('4 attempts failed', alerts[0])
        self.assertEqual(self.counts()['requests'], 0)
        # Once the cause is fixed, replaying the record handles it: it was not recorded as poison.
        replay = FakeKafka(self.messages(None))
        self.assertEqual(self.run_once(replay)['created'], 1)
        self.assertEqual(self.dlq_records(replay), [])

    def test_an_exhausted_record_replayed_before_the_fix_keeps_its_dlq_event_id(self):
        handle, _ = flaky(None)
        first, again = FakeKafka(self.messages(None)), FakeKafka(self.messages(None))
        self.run_once(first, handle=handle, rand=lambda: 0.5)
        self.run_once(again, handle=handle, rand=lambda: 0.5)  # Restart, cause not fixed.
        (before,), (after,) = self.dlq_records(first), self.dlq_records(again)
        self.assertEqual(before['event_id'], after['event_id'])  # The deduplication key.
        self.assertEqual(before['event_id'], handlers.exhausted_letter_id(
            handlers.DISPATCH, 'attendance.generated', 0, 0))

    def test_a_repeated_exhausted_letter_describes_the_latest_exhaustion(self):
        key, value = record(terminal_event())
        letters = [json.loads(handlers.exhausted(handlers.DISPATCH, key, value, partition=0, offset=5,
                                                 attempts=attempts, failure_code='dependency_unavailable',
                                                 now=lambda at=at: at).dlq.value)
                   for at, attempts in (('2026-01-01T10:00:00Z', 4), ('2026-01-01T11:00:00Z', 2))]
        self.assertEqual(letters[0]['event_id'], letters[1]['event_id'])
        self.assertEqual([(f['occurred_at'], f['payload']['attempt']) for f in letters],
                         [('2026-01-01T10:00:00Z', 4), ('2026-01-01T11:00:00Z', 2)])

    def test_exhausted_letters_of_other_records_or_groups_have_other_ids(self):
        ids = {handlers.exhausted_letter_id(handlers.DISPATCH, 'attendance.generated', 0, 0),
               handlers.exhausted_letter_id(handlers.DISPATCH, 'attendance.generated', 0, 1),
               handlers.exhausted_letter_id(handlers.DISPATCH, 'attendance.generated', 1, 0),
               handlers.exhausted_letter_id(handlers.DELIVERY, 'notification.requested', 0, 0)}
        self.assertEqual(len(ids), 4)
        self.assertTrue(all(events._valid_id(i) for i in ids), ids)

    def test_errors_that_are_not_transient_are_not_retried(self):
        for error in (sqlite3.OperationalError('no such table: requests'), KeyError('payload')):
            with self.subTest(error=error):
                handle, state = flaky(None, error)
                kafka = FakeKafka(self.messages(None))
                with self.assertRaises(type(error)):
                    self.run_once(kafka, handle=handle)
                self.assertEqual((state['attempts'], kafka.commits, kafka.produced), ([1], [], []))

    def test_an_unconfirmed_dlq_write_is_retried_before_giving_up(self):
        waits = []
        kafka = FakeKafka(self.messages(b'{broken'), fail_topics={DISPATCH_DLQ}, failures_before_recovery=2)
        self.assertEqual(self.run_once(kafka, sleep=waits.append, rand=lambda: 0.5)['rejected'], 1)
        self.assertEqual(waits, [1.0, 5.0])
        self.assertEqual(len(self.dlq_records(kafka)), 1)
        self.assertEqual(kafka.commits, [(handlers.DISPATCH, 0)])

    def test_a_dlq_still_down_after_every_attempt_alerts_and_stops_without_committing(self):
        waits, alerts = [], []
        kafka = FakeKafka(self.messages(b'{broken'), fail_topics={DISPATCH_DLQ})
        with self.assertRaises(runner.DeadLetterUnavailable):
            self.run_once(kafka, sleep=waits.append, alert=alerts.append)
        self.assertEqual(len(waits), 3)
        self.assertEqual(kafka.commits, [])
        self.assertEqual(len(alerts), 1)
        self.assertIn('not confirmed after 4 attempts', alerts[0])

    def test_a_database_from_s02_13_gets_the_dead_letters_table(self):
        self.conn.execute('DROP TABLE dead_letters')
        self.conn.close()
        self.conn = store.connect(self.path)
        self.addCleanup(self.conn.close)
        self.assertEqual(self.counts()['dead_letters'], 0)


if __name__ == '__main__':
    unittest.main()
