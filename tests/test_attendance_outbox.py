import unittest
from threading import Event, Thread
from unittest.mock import patch

from services.attendance import outbox


class Producer:
    def __init__(self, *, failed=(), pending=0, raise_on=None):
        self.failed, self.pending, self.raise_on = set(failed), pending, raise_on
        self.records = []

    def produce(self, topic, *, key, value, on_delivery):
        index = len(self.records)
        self.records.append((topic, key, value))
        if self.raise_on == index:
            raise RuntimeError("synthetic broker failure")
        on_delivery(RuntimeError("not delivered") if index in self.failed else None, None)

    def flush(self, _timeout):
        return self.pending


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            {"event_id": "event-one", "topic": "photo.stored", "record_key": b"photo-one",
             "value": b'{"synthetic":1}'},
            {"event_id": "event-two", "topic": "photo.stored", "record_key": b"photo-two",
             "value": b'{"synthetic":2}'},
        ]

    def test_marks_only_records_with_confirmed_delivery(self):
        producer = Producer(failed={1})
        with patch.object(outbox.store, "unpublished", return_value=self.rows), \
             patch.object(outbox.store, "mark_published") as mark:
            self.assertEqual(outbox.publish_once(producer, lambda: None), 1)
        mark.assert_called_once_with(unittest.mock.ANY, ["event-one"])

    def test_failed_delivery_is_left_pending_while_other_ack_is_marked(self):
        producer = Producer(failed={0})
        with patch.object(outbox.store, "unpublished", return_value=self.rows), \
             patch.object(outbox.store, "mark_published") as mark:
            self.assertEqual(outbox.publish_once(producer, lambda: None), 1)
        mark.assert_called_once_with(unittest.mock.ANY, ["event-two"])

    def test_incomplete_flush_or_produce_exception_leaves_rows_pending(self):
        for producer in (Producer(pending=1), Producer(raise_on=1)):
            with self.subTest(producer=producer), \
                 patch.object(outbox.store, "unpublished", return_value=self.rows), \
                 patch.object(outbox.store, "mark_published") as mark:
                self.assertEqual(outbox.publish_once(producer, lambda: None), 0)
                mark.assert_not_called()

    def test_empty_outbox_skips_producer(self):
        producer = Producer()
        with patch.object(outbox.store, "unpublished", return_value=[]), \
             patch.object(outbox.store, "mark_published") as mark:
            self.assertEqual(outbox.publish_once(producer, lambda: None), 0)
        self.assertEqual(producer.records, [])
        mark.assert_not_called()

    def test_timeout_and_interval_must_be_finite_positive_numbers(self):
        for value in (0, -1, float("inf"), float("nan"), True):
            with self.subTest(timeout=value), self.assertRaises(ValueError):
                outbox.publish_once(Producer(), lambda: None, timeout=value)
            with self.subTest(interval=value), self.assertRaises(ValueError):
                outbox.run(Producer(), lambda: None, outbox.Event(), interval=value)

    def test_dispatcher_recovers_after_database_failure(self):
        stop, failed, release, published = Event(), Event(), Event(), Event()
        calls, marks = [], []
        def read(_connect):
            calls.append('read')
            if len(calls) == 1:
                failed.set()
                raise RuntimeError('synthetic database failure')
            if not release.wait(5):
                raise RuntimeError('test timed out')
            return self.rows[:1]
        def mark(_connect, event_ids):
            marks.extend(event_ids)
            published.set()
            stop.set()
        producer = Producer()
        with patch.object(outbox.store, 'unpublished', side_effect=read), \
                patch.object(outbox.store, 'mark_published', side_effect=mark):
            worker = Thread(target=outbox.run, args=(producer, lambda: None, stop), kwargs={'interval': 0.01})
            worker.start()
            try:
                self.assertTrue(failed.wait(5))
                self.assertEqual(marks, [])
                release.set()
                self.assertTrue(published.wait(5))
            finally:
                stop.set()
                release.set()
                worker.join(5)
            self.assertFalse(worker.is_alive())
        self.assertEqual(marks, ['event-one'])
        self.assertGreaterEqual(len(calls), 2)

    def test_dispatcher_recovers_from_broker_and_mark_failures(self):
        for failure in ('produce', 'unconfirmed', 'mark'):
            with self.subTest(failure=failure):
                stop, failed, release, published = Event(), Event(), Event(), Event()
                marks, deliveries = [], []
                class FlakyProducer:
                    def produce(self, topic, *, key, value, on_delivery):
                        deliveries.append((topic, key, value))
                        if len(deliveries) == 1 and failure in ('produce', 'unconfirmed'):
                            failed.set()
                            if failure == 'produce':
                                raise RuntimeError('synthetic broker failure')
                            on_delivery(RuntimeError('not confirmed'), None)
                            return
                        if len(deliveries) > 1 and not release.wait(5):
                            raise RuntimeError('test timed out')
                        on_delivery(None, None)
                    def flush(self, _timeout):
                        return 0
                def mark(_connect, event_ids):
                    if not event_ids:
                        return
                    if failure == 'mark' and not failed.is_set():
                        failed.set()
                        raise RuntimeError('synthetic database failure')
                    marks.extend(event_ids)
                    published.set()
                    stop.set()
                with patch.object(outbox.store, 'unpublished', return_value=self.rows[:1]), \
                        patch.object(outbox.store, 'mark_published', side_effect=mark):
                    worker = Thread(target=outbox.run, args=(FlakyProducer(), lambda: None, stop),
                                    kwargs={'interval': 0.01})
                    worker.start()
                    try:
                        self.assertTrue(failed.wait(5))
                        self.assertEqual(marks, [])
                        release.set()
                        self.assertTrue(published.wait(5))
                    finally:
                        stop.set()
                        release.set()
                        worker.join(5)
                    self.assertFalse(worker.is_alive())
                self.assertEqual(marks, ['event-one'])
                self.assertGreaterEqual(len(deliveries), 2)
                self.assertTrue(all(record == deliveries[0] for record in deliveries))


if __name__ == "__main__":
    unittest.main()
