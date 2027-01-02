"""Offline tests for #188. No database or broker is contacted."""
from copy import deepcopy
import json
import unittest
from unittest.mock import Mock, patch

from scripts.kafka import events, retry
from services.attendance import recognition_consumer as consumer


def event():
    return {
        'event_id': 'synthetic-event', 'event_type': consumer.TOPIC, 'schema_version': '1.0.0',
        'correlation_id': 'synthetic-trace', 'occurred_at': '2026-01-01T00:00:00Z',
        'payload': {'result_id': 'synthetic-result', 'job_id': 'synthetic-job', 'session_id': 'synthetic-session',
                    'snapshot_id': 'synthetic-roster', 'roster_version': 1, 'outcome': 'completed'},
    }


def result(doc):
    return dict(doc['payload'], photo_id='synthetic-photo', correlation_id=doc['correlation_id'], detections=[])


def message(doc=None, raw=None):
    msg = Mock()
    msg.error.return_value = None
    msg.topic.return_value = consumer.TOPIC
    msg.partition.return_value = 0
    msg.offset.return_value = 9
    msg.key.return_value = b'synthetic-session'
    msg.value.return_value = events.compact(doc or event()) if raw is None else raw
    return msg


class BoundaryTests(unittest.TestCase):
    def test_ack_follows_successful_transaction(self):
        order = []
        with patch.object(consumer, 'consume_event', side_effect=lambda *_a, **_kw: order.append('db') or 'applied'):
            outcome = consumer.process_message(message(), None, None, Mock(),
                                               lambda _: order.append('commit'))
        self.assertEqual((outcome, order), ('applied', ['db', 'commit']))

    def test_db_failure_never_acks_or_publishes(self):
        publish, commit = Mock(), Mock()
        with patch.object(consumer, 'consume_event', side_effect=OSError('synthetic')):
            with self.assertRaises(OSError):
                consumer.process_message(message(), None, None, publish, commit)
        publish.assert_not_called()
        commit.assert_not_called()

    def test_invalid_record_dlq_then_ack(self):
        order = []

        def publish(topic, key, value):
            order.append('dlq')
            self.assertEqual(topic, consumer.DLQ)
            letter = json.loads(value)
            self.assertEqual(letter['payload']['failure_code'], 'malformed')
            self.assertNotIn(b'PRIVATE-MARKER', value)
            return True

        outcome = consumer.process_message(message(raw=b'PRIVATE-MARKER'), None, None, publish,
                                           lambda _: order.append('commit'))
        self.assertEqual((outcome, order), ('dlq', ['dlq', 'commit']))

    def test_failed_dlq_leaves_offset_open(self):
        commit = Mock()
        with self.assertRaises(RuntimeError):
            consumer.process_message(message(raw=b'broken'), None, None, Mock(return_value=False), commit)
        commit.assert_not_called()

    def test_conflict_dlq_id_stable_on_replay(self):
        publish, commit = Mock(return_value=True), Mock()
        with patch.object(consumer, 'consume_event', side_effect=consumer.Rejected('conflict')):
            for _ in range(2):
                consumer.process_message(message(), None, None, publish, commit)
        letters = [json.loads(call.args[2]) for call in publish.call_args_list]
        self.assertEqual(letters[0]['event_id'], letters[1]['event_id'])
        self.assertEqual(letters[0]['payload']['failure_code'], 'schema_invalid')
        self.assertEqual(commit.call_count, 2)

    def test_result_binding_mismatch_rejected(self):
        doc = event()
        for field in ('result_id', 'job_id', 'session_id', 'snapshot_id', 'photo_id', 'correlation_id'):
            fetched = result(doc)
            fetched[field] = 'different'
            if field == 'photo_id':  # checked only after taking the DB session lock
                continue
            with self.subTest(field=field), self.assertRaises(consumer.Rejected):
                consumer.prepared_result(lambda *_: fetched, doc, policy=retry.NO_RETRY, sleep=lambda _: None)

    def test_retry_is_bounded(self):
        fetch = Mock(side_effect=OSError('unavailable'))
        tries = consumer.prepared_result(fetch, event(), policy=retry.RetryPolicy(max_attempts=2),
                                         sleep=lambda _: None)
        self.assertIsInstance(tries, retry.Exhausted)
        self.assertEqual(fetch.call_count, 2)

    def test_same_event_replay_does_not_fetch(self):
        connect = Mock()
        db = Mock()
        connect.return_value.__enter__ = Mock(return_value=db)
        connect.return_value.__exit__ = Mock(return_value=False)
        contact = Mock()
        doc = event()
        db.execute.return_value.fetchone.return_value = {'event_digest': consumer.digest(doc), 'outcome': 'applied'}
        self.assertEqual(consumer.consume_event(connect, contact, doc), 'duplicate')
        contact.assert_not_called()
        changed = deepcopy(doc)
        changed['payload']['outcome'] = 'failed'
        with self.assertRaises(consumer.Rejected):
            consumer.consume_event(connect, contact, changed)
        contact.assert_not_called()

    def test_protected_state_never_reconciles(self):
        doc = event()
        s = dict(doc['payload'], current_photo_id='synthetic-photo', revision=4, current_result_id='synthetic-result')
        for state in ('reviewed', 'finalized', 'review_required'):
            s['state'] = state
            db = Mock()
            db.execute.return_value.fetchone.return_value = {'human_work': True}
            with patch.object(consumer.store, 'session', return_value=s), patch.object(
                    consumer.store, 'reconciliation') as reconcile:
                self.assertEqual(consumer.apply_result(db, doc, result(doc)), 'protected')
                reconcile.assert_not_called()

    def test_replaced_photo_refused(self):
        doc = event()
        s = dict(doc['payload'], current_photo_id='new-photo', state='draft')
        with patch.object(consumer.store, 'session', return_value=s), patch.object(
                consumer.store, 'reconciliation') as reconcile:
            with self.assertRaises(consumer.Rejected):
                consumer.apply_result(Mock(), doc, result(doc))
            reconcile.assert_not_called()

    def test_disabled_by_default(self):
        with patch.dict('os.environ', {}, clear=True), self.assertRaises(SystemExit):
            consumer.main()


if __name__ == '__main__':
    unittest.main()
