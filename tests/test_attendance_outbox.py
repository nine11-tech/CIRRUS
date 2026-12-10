import unittest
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


if __name__ == "__main__":
    unittest.main()
