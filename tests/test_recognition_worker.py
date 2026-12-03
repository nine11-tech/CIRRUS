import json
import unittest
from hashlib import md5

from scripts.kafka import events
from services.recognition.worker import (
    DeliveryNotConfirmed,
    PHOTO_TOPIC,
    RESULT_TOPIC,
    RecognitionWorker,
    process_message,
)


BINDING = {"session_id": "synthetic-session", "module_id": "synthetic-module",
           "snapshot_id": "synthetic-roster", "roster_version": 1}
CONTENT = b"synthetic local image bytes"


def ids():
    count = {"n": 0}
    def make_id():
        count["n"] += 1
        return f"synthetic-id-{count['n']}"
    return make_id


def photo_event(*, correlation="synthetic-correlation", object_id="synthetic-photo"):
    return {"event_id": "synthetic-photo-event", "event_type": PHOTO_TOPIC,
            "schema_version": "1.0.0", "correlation_id": correlation,
            "occurred_at": "2027-01-01T00:00:00Z", "payload": {
                **BINDING, "photo_id": object_id,
                "object_ref": {"container": "synthetic-private", "object_id": object_id,
                                "etag": md5(CONTENT, usedforsecurity=False).hexdigest()}}}


class Adapter:
    def __init__(self, content=CONTENT, error=None):
        self.content, self.error, self.calls = content, error, []
    def fetch(self, object_ref, *, actor):
        self.calls.append((object_ref, actor))
        if self.error:
            raise self.error
        return self.content


class Message:
    def __init__(self, key, value, partition=2, offset=7):
        self._key, self._value, self._partition, self._offset = key, value, partition, offset
    def key(self): return self._key
    def value(self): return self._value
    def partition(self): return self._partition
    def offset(self): return self._offset


class Broker:
    def __init__(self, confirmed=True):
        self.confirmed, self.published, self.committed = confirmed, [], []
    def publish(self, records):
        self.published.extend(records)
        return self.confirmed
    def commit(self, message): self.committed.append(message)


class RecognitionWorkerTests(unittest.TestCase):
    def record(self, event=None): return events.encode(PHOTO_TOPIC, event or photo_event())

    def test_valid_photo_is_fetched_and_result_preserves_binding(self):
        adapter = Adapter()
        worker = RecognitionWorker(adapter, lambda image: "completed", make_id=ids(),
                                   now=lambda: "2027-01-01T00:00:01Z")
        key, value = self.record()
        decision = worker.handle(key, value, partition=2, offset=7)
        topic, result_key, result_value = decision.records[0]
        self.assertEqual(topic, RESULT_TOPIC)
        result = json.loads(result_value)
        events.contracts.validate_producer_event(RESULT_TOPIC, result)
        self.assertEqual(result_key, b"synthetic-session")
        self.assertEqual(result["correlation_id"], "synthetic-correlation")
        self.assertEqual(result["payload"]["snapshot_id"], BINDING["snapshot_id"])
        self.assertEqual(adapter.calls[0][1], "recognition-worker")
        self.assertNotIn(CONTENT, result_value)

    def test_outcomes_are_contract_limited(self):
        for outcome in ("completed", "incomplete", "failed"):
            with self.subTest(outcome=outcome):
                worker = RecognitionWorker(Adapter(), lambda image, value=outcome: value, make_id=ids())
                key, value = self.record()
                decision = worker.handle(key, value, partition=0, offset=0)
                self.assertEqual(json.loads(decision.records[0][2])["payload"]["outcome"], outcome)

    def test_malformed_record_goes_to_minimized_dlq(self):
        worker = RecognitionWorker(Adapter(), lambda image: "completed", make_id=ids())
        decision = worker.handle(b"wrong-photo", b"not-json", partition=1, offset=3)
        topic, key, value = decision.records[0]
        self.assertEqual(topic, "photo.stored.recognition.dlq")
        self.assertIsNone(key)
        dlq = json.loads(value)
        events.contracts.validate_producer_event("delivery.failed", dlq)
        self.assertEqual(dlq["payload"]["failure_code"], "malformed")
        self.assertNotIn(b"not-json", value)

    def test_storage_failure_goes_to_dlq_with_original_correlation(self):
        worker = RecognitionWorker(Adapter(error=TimeoutError()), lambda image: "completed", make_id=ids())
        key, value = self.record()
        decision = worker.handle(key, value, partition=1, offset=3)
        dlq = json.loads(decision.records[0][2])
        self.assertEqual(dlq["correlation_id"], "synthetic-correlation")
        self.assertEqual(dlq["payload"]["failure_code"], "dependency_unavailable")

    def test_invalid_recognizer_outcome_goes_to_dlq(self):
        worker = RecognitionWorker(Adapter(), lambda image: "unknown", make_id=ids())
        key, value = self.record()
        decision = worker.handle(key, value, partition=1, offset=3)
        self.assertEqual(decision.failure_code, "dependency_unavailable")
        self.assertEqual(json.loads(decision.records[0][2])["payload"]["failure_code"],
                         "dependency_unavailable")

    def test_output_not_confirmed_never_commits(self):
        worker = RecognitionWorker(Adapter(), lambda image: "completed", make_id=ids())
        key, value = self.record()
        broker, message = Broker(confirmed=False), Message(key, value)
        with self.assertRaises(DeliveryNotConfirmed):
            process_message(worker, broker, message)
        self.assertEqual(broker.committed, [])

    def test_confirmed_output_commits_once(self):
        worker = RecognitionWorker(Adapter(), lambda image: "completed", make_id=ids())
        key, value = self.record()
        broker, message = Broker(), Message(key, value)
        decision = process_message(worker, broker, message)
        self.assertEqual(len(decision.records), 1)
        self.assertEqual(broker.committed, [message])
