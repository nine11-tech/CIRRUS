import json
import struct
import unittest
from types import SimpleNamespace
from hashlib import md5
import zlib

from scripts.kafka import events
from infrastructure.swift.local_adapter import ObjectNotFound, SwiftAdapterError
from infrastructure.swift.errors import ServiceAuthenticationRequired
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


def png_chunk(kind, data):
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


CONTENT = (b"\x89PNG\r\n\x1a\n"
           + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
           + png_chunk(b"IDAT", zlib.compress(b"\0\x22\x66\xaa"))
           + png_chunk(b"IEND", b""))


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
    def worker(self, *args, **kwargs):
        return RecognitionWorker(*args, decoder=lambda image: image, **kwargs)

    def record(self, event=None): return events.encode(PHOTO_TOPIC, event or photo_event())

    def test_existing_upload_replay_uses_local_swift_and_worker(self):
        self.assertEqual(replay(FakeBroker(), log=lambda _: None,
                                worker_factory=recognition_worker_factory), [])

    def test_valid_photo_is_fetched_and_result_preserves_binding(self):
        adapter = Adapter()
        worker = self.worker(adapter, lambda image: "completed", make_id=ids(),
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

    def test_recognizer_receives_decoded_frame_from_the_image_decoder(self):
        decoded_frame = object()
        decoded = []
        recognized = []
        worker = RecognitionWorker(
            Adapter(), lambda frame: recognized.append(frame) or "completed",
            make_id=ids(), decoder=lambda content: decoded.append(content) or decoded_frame,
        )
        key, value = self.record()
        decision = worker.handle(key, value, partition=2, offset=7)
        self.assertEqual(decoded, [CONTENT])
        self.assertEqual(recognized, [decoded_frame])
        self.assertEqual(decision.kind, "completed")

    def test_outcomes_are_contract_limited(self):
        for outcome in ("completed", "incomplete", "failed"):
            with self.subTest(outcome=outcome):
                worker = self.worker(Adapter(), lambda image, value=outcome: value, make_id=ids())
                key, value = self.record()
                decision = worker.handle(key, value, partition=0, offset=0)
                self.assertEqual(json.loads(decision.records[0][2])["payload"]["outcome"], outcome)

    def test_malformed_record_goes_to_minimized_dlq(self):
        worker = self.worker(Adapter(), lambda image: "completed", make_id=ids())
        decision = worker.handle(b"wrong-photo", b"not-json", partition=1, offset=3)
        topic, key, value = decision.records[0]
        self.assertEqual(topic, "photo.stored.recognition.dlq")
        self.assertIsNone(key)
        dlq = json.loads(value)
        events.contracts.validate_producer_event("delivery.failed", dlq)
        self.assertEqual(dlq["payload"]["failure_code"], "malformed")
        self.assertNotIn(b"not-json", value)

    def test_storage_failure_goes_to_dlq_with_original_correlation(self):
        worker = self.worker(Adapter(error=ObjectNotFound()), lambda image: "completed", make_id=ids())
        key, value = self.record()
        decision = worker.handle(key, value, partition=1, offset=3)
        dlq = json.loads(decision.records[0][2])
        self.assertEqual(dlq["correlation_id"], "synthetic-correlation")
        self.assertEqual(dlq["payload"]["failure_code"], "dependency_unavailable")

    def test_swift_authentication_failure_stops_without_dlq_or_offset_commit(self):
        self.assertTrue(issubclass(ServiceAuthenticationRequired, RuntimeError))
        self.assertFalse(issubclass(ServiceAuthenticationRequired, (SwiftAdapterError, OSError)))
        worker = self.worker(Adapter(error=ServiceAuthenticationRequired()),
                                   lambda image: "completed", make_id=ids())
        key, value = self.record()
        broker, message = Broker(), Message(key, value)
        with self.assertRaises(ServiceAuthenticationRequired):
            process_message(worker, broker, message)
        self.assertEqual(broker.published, [])
        self.assertEqual(broker.committed, [])

    def test_invalid_recognizer_outcome_stays_uncommitted(self):
        worker = self.worker(Adapter(), lambda image: "unknown", make_id=ids())
        key, value = self.record()
        broker, message = Broker(), Message(key, value)
        with self.assertRaises(ValueError):
            process_message(worker, broker, message)
        self.assertEqual(broker.committed, [])

    def test_corrupt_fetched_bytes_are_not_recognized(self):
        seen = []
        worker = self.worker(Adapter(content=b"other bytes"),
                                   lambda image: seen.append(image) or "completed", make_id=ids())
        key, value = self.record()
        decision = worker.handle(key, value, partition=1, offset=3)
        self.assertEqual(decision.failure_code, "schema_invalid")
        self.assertEqual(seen, [])

    def test_over_limit_fetched_object_is_rejected_before_recognition(self):
        seen = []
        worker = self.worker(Adapter(content=b"x" * (10 * 1024 * 1024 + 1)),
                                   lambda image: seen.append(image) or "completed", make_id=ids())
        key, value = self.record()
        decision = worker.handle(key, value, partition=1, offset=3)
        self.assertEqual(decision.failure_code, "schema_invalid")
        self.assertEqual(seen, [])

    def test_redelivery_and_conflicting_photo_do_not_create_jobs(self):
        worker = self.worker(Adapter(), lambda image: "completed", make_id=ids())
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
        self.assertEqual(failed["payload"]["failure_code"], "schema_invalid")

    def test_restart_keeps_logical_job_and_result_ids(self):
        key, value = self.record()
        first = self.worker(Adapter(), lambda image: "completed", make_id=ids())
        restarted = self.worker(Adapter(), lambda image: "completed",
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
        worker = self.worker(Adapter(), lambda image: "completed", make_id=ids())
        key, value = self.record()
        process_message(worker, Broker(), Message(key, value))
        changed = photo_event()
        changed["payload"]["roster_version"] = 2
        changed_key, changed_value = self.record(changed)
        broker = Broker(confirmed=False)
        with self.assertRaises(DeliveryNotConfirmed):
            process_message(worker, broker, Message(changed_key, changed_value))
        self.assertEqual(broker.committed, [])

    def test_runtime_retries_transient_read_and_isolates_inference_failure(self):
        from unittest.mock import Mock, patch

        adapter = Adapter()
        adapter.fetch = Mock(side_effect=[OSError("temporary"), CONTENT])
        worker = self.worker(adapter, Mock(side_effect=RuntimeError("inference failed")),
                             retry_delays=(0.25, 0.5), isolate_inference_errors=True)
        broker = Broker()
        message = Message(*self.record())
        with patch("services.recognition.worker.sleep") as pause:
            decision = process_message(worker, broker, message)
        pause.assert_called_once_with(0.25)
        self.assertEqual(adapter.fetch.call_count, 2)
        self.assertEqual(decision.failure_code, "dependency_unavailable")
        self.assertEqual(broker.committed, [message])

    def test_recognizer_bug_does_not_commit(self):
        def broken(_image):
            raise TypeError("recognizer bug")
        worker = self.worker(Adapter(), broken)
        key, value = self.record()
        broker = Broker()
        with self.assertRaises(TypeError):
            process_message(worker, broker, Message(key, value))
        self.assertEqual(broker.committed, [])

    def test_output_not_confirmed_never_commits(self):
        worker = self.worker(Adapter(), lambda image: "completed", make_id=ids())
        key, value = self.record()
        broker, message = Broker(confirmed=False), Message(key, value)
        with self.assertRaises(DeliveryNotConfirmed):
            process_message(worker, broker, message)
        self.assertEqual(broker.committed, [])

    def test_confirmed_output_commits_once(self):
        worker = self.worker(Adapter(), lambda image: "completed", make_id=ids())
        key, value = self.record()
        broker, message = Broker(), Message(key, value)
        decision = process_message(worker, broker, message)
        self.assertEqual(len(decision.records), 1)
        self.assertEqual(broker.committed, [message])
