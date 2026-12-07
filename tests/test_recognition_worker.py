import json
import unittest
from types import SimpleNamespace
from hashlib import md5

from scripts.kafka import events
from infrastructure.swift.local_adapter import ObjectNotFound
from services.recognition.worker import (
    DeliveryNotConfirmed,
    PHOTO_TOPIC,
    RESULT_TOPIC,
    RecognitionWorker,
    process_message,
)
from tests.integration.storage_kafka_ai import FakeBroker, recognition_worker_factory, replay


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
    def resolve(self, object_ref):
        return SimpleNamespace(**object_ref)
    def fetch(self, object_ref, *, actor):
        self.calls.append((object_ref, actor))
        if self.error:
            raise self.error
        return self.content


class FlakyAdapter(Adapter):
    """Storage that raises ConnectionError for the first `failures` reads (None: always)."""
    def __init__(self, failures):
        super().__init__()
        self.failures = failures
    def fetch(self, object_ref, *, actor):
        self.calls.append((object_ref, actor))
        if self.failures is None or self.failures > 0:
            if self.failures is not None:
                self.failures -= 1
            raise ConnectionError("synthetic storage outage")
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

    def test_existing_upload_replay_uses_local_swift_and_worker(self):
        self.assertEqual(replay(FakeBroker(), log=lambda _: None,
                                worker_factory=recognition_worker_factory), [])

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
        worker = RecognitionWorker(Adapter(error=ObjectNotFound()), lambda image: "completed", make_id=ids())
        key, value = self.record()
        decision = worker.handle(key, value, partition=1, offset=3)
        dlq = json.loads(decision.records[0][2])
        self.assertEqual(dlq["correlation_id"], "synthetic-correlation")
        self.assertEqual(dlq["payload"]["failure_code"], "dependency_unavailable")

    def test_storage_failure_is_retried_with_backoff_then_recognized(self):
        adapter = FlakyAdapter(failures=2)
        worker = RecognitionWorker(adapter, lambda image: "completed", make_id=ids())
        key, value = self.record()
        broker, waits = Broker(), []
        decision = process_message(worker, broker, Message(key, value), sleep=waits.append, rand=lambda: 0.5)
        self.assertEqual((decision.kind, decision.failure_code), ("completed", None))
        self.assertEqual(waits, [1.0, 5.0])
        self.assertEqual(len(adapter.calls), 3)
        self.assertEqual([r[0] for r in broker.published], [RESULT_TOPIC])
        self.assertEqual(len(broker.committed), 1)

    def test_storage_failure_after_every_retry_reaches_the_dlq_with_the_real_attempt_count(self):
        worker = RecognitionWorker(FlakyAdapter(failures=None), lambda image: "completed", make_id=ids())
        key, value = self.record()
        broker, waits = Broker(), []
        decision = process_message(worker, broker, Message(key, value), sleep=waits.append, rand=lambda: 0.5)
        (topic, _, dlq_value), = broker.published
        failed = json.loads(dlq_value)
        events.contracts.validate_producer_event("delivery.failed", failed)
        self.assertEqual((topic, decision.kind), ("photo.stored.recognition.dlq", "rejected"))
        self.assertEqual((failed["payload"]["failure_code"], failed["payload"]["attempt"]),
                         ("dependency_unavailable", 4))
        self.assertEqual(failed["correlation_id"], "synthetic-correlation")
        self.assertEqual(waits, [1.0, 5.0, 25.0])
        self.assertEqual(worker.jobs, {})  # Not remembered: a replay after the fix is recognized.
        replayed = process_message(RecognitionWorker(Adapter(), lambda image: "completed", make_id=ids()),
                                   Broker(), Message(key, value), sleep=waits.append)
        self.assertEqual(replayed.kind, "completed")

    def test_retries_are_logged_and_exhaustion_alerts_with_the_trace(self):
        worker = RecognitionWorker(FlakyAdapter(failures=None), lambda image: "completed", make_id=ids())
        key, value = self.record()
        lines, alerts = [], []
        process_message(worker, Broker(), Message(key, value), sleep=lambda s: None, rand=lambda: 0.5,
                        log=lines.append, alert=alerts.append)
        self.assertEqual([line.split(" retry after ")[1] for line in lines[:3]],
                         ["attempt 1 (dependency_unavailable) in 1.00 s",
                          "attempt 2 (dependency_unavailable) in 5.00 s",
                          "attempt 3 (dependency_unavailable) in 25.00 s"])
        self.assertEqual(alerts, ["group=recognition partition=2 offset=7: 4 attempts failed (storage not "
                                  "readable); retries exhausted correlation=synthetic-correlation",
                                  "group=recognition partition=2 offset=7: sent to the DLQ "
                                  "code=dependency_unavailable attempt=4 correlation=synthetic-correlation"])
        self.assertTrue(lines[3].endswith("outcome=rejected code=dependency_unavailable attempt=4 "
                                          "correlation=synthetic-correlation"))
        self.assertNotIn(CONTENT.decode(), " ".join(lines + alerts))

    def test_an_unconfirmed_dlq_publish_never_alerts_a_dlq_send(self):
        worker = RecognitionWorker(FlakyAdapter(failures=None), lambda image: "completed", make_id=ids())
        key, value = self.record()
        alerts, broker = [], Broker(confirmed=False)
        with self.assertRaises(DeliveryNotConfirmed):
            process_message(worker, broker, Message(key, value), sleep=lambda s: None, rand=lambda: 0.5,
                            log=lambda line: None, alert=alerts.append)
        self.assertEqual(broker.committed, [])
        self.assertEqual(len(alerts), 1)
        self.assertIn("retries exhausted", alerts[0])
        self.assertNotIn("DLQ", alerts[0])
        # Redelivered with the broker back: the DLQ send is reported once it is confirmed.
        alerts.clear()
        process_message(worker, Broker(), Message(key, value), sleep=lambda s: None, rand=lambda: 0.5,
                        log=lambda line: None, alert=alerts.append)
        self.assertTrue(alerts[-1].endswith("sent to the DLQ code=dependency_unavailable attempt=4 "
                                            "correlation=synthetic-correlation"))

    def test_a_recovery_after_retries_alerts_once(self):
        worker = RecognitionWorker(FlakyAdapter(failures=2), lambda image: "completed", make_id=ids())
        key, value = self.record()
        alerts = []
        decision = process_message(worker, Broker(), Message(key, value), sleep=lambda s: None,
                                   rand=lambda: 0.5, log=lambda line: None, alert=alerts.append)
        self.assertEqual(decision.kind, "completed")
        self.assertEqual(alerts, ["group=recognition partition=2 offset=7: storage recovered after 3 attempts "
                                  "(2 failed, dependency_unavailable) correlation=synthetic-correlation"])
        alerts.clear()
        process_message(RecognitionWorker(Adapter(), lambda image: "completed", make_id=ids()), Broker(),
                        Message(key, value), alert=alerts.append)
        self.assertEqual(alerts, [])  # A first-attempt success raises nothing.

    def test_a_slow_broker_hand_off_alerts(self):
        key, value = self.record()
        for took, expected in ((4.9, 0), (5.0, 1)):
            with self.subTest(took=took):
                ticks, alerts = iter((100.0, 100.0 + took)), []
                worker = RecognitionWorker(Adapter(), lambda image: "completed", make_id=ids())
                process_message(worker, Broker(), Message(key, value), clock=lambda: next(ticks),
                                log=lambda line: None, alert=alerts.append)
                self.assertEqual(len(alerts), expected)

    def test_poison_records_are_not_retried(self):
        worker = RecognitionWorker(Adapter(), lambda image: "completed", make_id=ids())
        waits = []
        decision = process_message(worker, Broker(), Message(b"wrong-photo", b"not-json"), sleep=waits.append)
        self.assertEqual((decision.failure_code, waits), ("malformed", []))

    def test_invalid_recognizer_outcome_stays_uncommitted(self):
        worker = RecognitionWorker(Adapter(), lambda image: "unknown", make_id=ids())
        key, value = self.record()
        broker, message = Broker(), Message(key, value)
        with self.assertRaises(ValueError):
            process_message(worker, broker, message)
        self.assertEqual(broker.committed, [])

    def test_corrupt_fetched_bytes_are_not_recognized(self):
        seen = []
        worker = RecognitionWorker(Adapter(content=b"other bytes"),
                                   lambda image: seen.append(image) or "completed", make_id=ids())
        key, value = self.record()
        decision = worker.handle(key, value, partition=1, offset=3)
        self.assertEqual(decision.failure_code, "schema_invalid")
        self.assertEqual(seen, [])

    def test_redelivery_and_conflicting_photo_do_not_create_jobs(self):
        worker = RecognitionWorker(Adapter(), lambda image: "completed", make_id=ids())
        key, value = self.record()
        broker = Broker()
        first = process_message(worker, broker, Message(key, value))
        duplicate = process_message(worker, broker, Message(key, value))
        changed = photo_event()
        changed["payload"]["session_id"] = "other-session"
        changed_key, changed_value = self.record(changed)
        conflict = process_message(worker, broker, Message(changed_key, changed_value))
        self.assertEqual((duplicate.kind, conflict.kind), ("duplicate", "conflict"))
        self.assertEqual(broker.published, [*first.records, *conflict.records])
        self.assertEqual(conflict.records[0][0], "photo.stored.recognition.dlq")
        failed = json.loads(conflict.records[0][2])
        events.contracts.validate_producer_event("delivery.failed", failed)
        self.assertEqual(failed["correlation_id"], "synthetic-correlation")
        self.assertEqual(failed["payload"]["failure_code"], "conflict")

    def test_restart_keeps_logical_job_and_result_ids(self):
        key, value = self.record()
        first = RecognitionWorker(Adapter(), lambda image: "completed", make_id=ids())
        restarted = RecognitionWorker(Adapter(), lambda image: "completed",
                                      make_id=lambda: "different-generated-id")
        class CommitFails(Broker):
            def commit(self, message):
                raise OSError("simulated crash before offset commit")

        broker = CommitFails()
        with self.assertRaises(OSError):
            process_message(first, broker, Message(key, value))
        self.assertEqual(len(broker.published), 1)
        before = json.loads(broker.published[0][2])
        after = json.loads(process_message(restarted, Broker(), Message(key, value)).records[0][2])
        for field in ("job_id", "result_id"):
            self.assertEqual(before["payload"][field], after["payload"][field])

    def test_unconfirmed_conflict_dlq_does_not_commit(self):
        worker = RecognitionWorker(Adapter(), lambda image: "completed", make_id=ids())
        key, value = self.record()
        process_message(worker, Broker(), Message(key, value))
        changed = photo_event()
        changed["payload"]["roster_version"] = 2
        changed_key, changed_value = self.record(changed)
        broker = Broker(confirmed=False)
        with self.assertRaises(DeliveryNotConfirmed):
            process_message(worker, broker, Message(changed_key, changed_value))
        self.assertEqual(broker.committed, [])

    def test_recognizer_bug_does_not_commit(self):
        def broken(_image):
            raise TypeError("recognizer bug")
        worker = RecognitionWorker(Adapter(), broken)
        key, value = self.record()
        broker = Broker()
        with self.assertRaises(TypeError):
            process_message(worker, broker, Message(key, value))
        self.assertEqual(broker.committed, [])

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
