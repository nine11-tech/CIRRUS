import unittest
from hashlib import md5
import struct
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
import zlib

from infrastructure.swift.errors import ServiceAuthenticationRequired
from services.recognition.consumer import (
    KafkaDelivery,
    consumer_config,
    configured_photo_limit,
    load_factory,
    main,
    producer_config,
    run_consumer,
)
from services.recognition.worker import CONSUMER_GROUP, PHOTO_TOPIC, RecognitionWorker


class Message:
    def topic(self):
        return PHOTO_TOPIC

    def key(self):
        return b"synthetic-photo"

    def value(self):
        return b"synthetic-event"

    def partition(self):
        return 0

    def offset(self):
        return 1


def png_chunk(kind, data):
    return (struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))


def synthetic_png():
    return (b"\x89PNG\r\n\x1a\n"
            + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + png_chunk(b"IDAT", zlib.compress(b"\0\x22\x66\xaa"))
            + png_chunk(b"IEND", b""))


class FakeProducer:
    def __init__(self, *, error=None, remaining=0):
        self.callbacks = []
        self.error = error
        self.remaining = remaining
        self.order = []

    def produce(self, topic, *, key, value, on_delivery):
        self.order.append(("produce", topic, key, value))
        self.callbacks.append(on_delivery)

    def flush(self, _timeout):
        self.order.append(("flush",))
        for callback in self.callbacks:
            callback(self.error, object())
        return self.remaining


class FakeConsumer:
    def __init__(self):
        self.subscriptions = []
        self.commits = []
        self.messages = [Message()]

    def subscribe(self, topics):
        self.subscriptions.append(topics)

    def poll(self, _timeout):
        return self.messages.pop(0) if self.messages else None

    def assignment(self):
        return [SimpleNamespace(topic=PHOTO_TOPIC, partition=0)]

    def commit(self, *, message, asynchronous):
        self.commits.append((message, asynchronous))
        return [SimpleNamespace(topic=PHOTO_TOPIC, partition=0, offset=2, error=None)]


class ConsumerTests(unittest.TestCase):
    def test_config_disables_both_automatic_commit_paths(self):
        result = consumer_config("127.0.0.1:9092")
        self.assertEqual(result["group.id"], CONSUMER_GROUP)
        self.assertFalse(result["enable.auto.commit"])
        self.assertFalse(result["enable.auto.offset.store"])
        self.assertEqual(result["auto.offset.reset"], "earliest")

    def test_config_sets_the_poll_interval_from_the_one_retry_budget(self):
        import math
        from scripts.kafka import retry
        from services.recognition import consumer
        # 4 attempts that may each block 40 s on a Swift read, 37.2 s of waits at the top of the
        # jitter, then the 10 s publish and a 30 s inference allowance, with 50 % headroom.
        worst = 4 * 40 + 37.2 + 10 + 30
        self.assertEqual(consumer_config("127.0.0.1:9092")["max.poll.interval.ms"], math.ceil(worst * 1.5 * 1000))
        # The longest policy RetryPolicy allows (10 attempts, waits up to its 120 s cap) still
        # fits under the 30 min limit, so no valid policy is refused here.
        slow = retry.RetryPolicy(max_attempts=10, base_seconds=1, factor=2, max_seconds=12)
        longest = 10 * 40 + slow.worst_case_wait() + 10 + 30
        self.assertEqual(consumer.poll_interval_ms(slow), math.ceil(longest * 1.5 * 1000))
        self.assertLessEqual(consumer.poll_interval_ms(slow), retry.MAX_POLL_INTERVAL_MS)

    def test_main_builds_the_worker_without_inner_storage_retries(self):
        import sys
        from unittest.mock import patch
        from services.recognition import consumer
        seen = {}
        fake_kafka = SimpleNamespace(Consumer=lambda config: SimpleNamespace(close=lambda: None),
                                     Producer=lambda config: SimpleNamespace(flush=lambda timeout: 0))
        env = {consumer.BOOTSTRAP_NAME: "127.0.0.1:9092", consumer.PHOTO_LIMIT_NAME: str(consumer.MAX_PHOTO_BYTES)}
        with patch.dict(sys.modules, {"confluent_kafka": fake_kafka}), patch.dict("os.environ", env), \
                patch.object(consumer, "load_factory", lambda spec: lambda **_: (object(), lambda image: "completed")), \
                patch.object(consumer, "run_consumer", lambda c, d, worker: seen.setdefault("worker", worker)):
            consumer.main()
        self.assertEqual(seen["worker"].retry_delays, ())
        self.assertTrue(seen["worker"].isolate_inference_errors)

    def test_config_requires_explicit_bootstrap_servers(self):
        for value in (None, "", " broker:9092"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                consumer_config(value)

    def test_producer_requires_all_replica_ack_and_idempotence(self):
        self.assertEqual(producer_config("127.0.0.1:9092"), {
            "bootstrap.servers": "127.0.0.1:9092",
            "acks": "all",
            "enable.idempotence": True,
        })

    def test_photo_limit_must_be_explicit_and_match_handoff(self):
        self.assertEqual(configured_photo_limit("10485760"), 10 * 1024 * 1024)
        for value in (None, "", "1048576", "010485760", "+10485760", "10MiB"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                configured_photo_limit(value)

    def test_delivery_confirms_output_before_synchronous_source_commit(self):
        consumer = FakeConsumer()
        producer = FakeProducer()
        delivery = KafkaDelivery(producer, consumer)
        worker = RecognitionWorker(
            storage=SimpleNamespace(resolve=lambda ref: ref, fetch=lambda ref, *, actor: b"x"),
            recognize=lambda _image: "completed",
            now=lambda: "2027-01-01T00:00:01Z",
            decoder=lambda image: image,
        )
        from scripts.kafka import events

        image = synthetic_png()
        event = {
            "event_id": "synthetic-photo-event",
            "event_type": PHOTO_TOPIC,
            "schema_version": "1.0.0",
            "correlation_id": "synthetic-correlation",
            "occurred_at": "2027-01-01T00:00:00Z",
            "payload": {
                "session_id": "synthetic-session",
                "module_id": "synthetic-module",
                "snapshot_id": "synthetic-roster",
                "roster_version": 1,
                "photo_id": "synthetic-photo",
                "object_ref": {
                    "container": "synthetic-private",
                    "object_id": "synthetic-photo",
                    "etag": md5(image, usedforsecurity=False).hexdigest(),
                },
            },
        }
        key, value = events.encode(PHOTO_TOPIC, event)
        consumer.messages = [SimpleNamespace(
            key=lambda: key, value=lambda: value, topic=lambda: PHOTO_TOPIC,
            partition=lambda: 0, offset=lambda: 1,
        )]
        worker.storage.fetch = lambda ref, *, actor: image

        with self.assertLogs("services.recognition.consumer", level="INFO") as captured:
            run_consumer(consumer, delivery, worker,
                         should_stop=lambda: bool(consumer.commits), poll_seconds=0.01)

        self.assertEqual(consumer.subscriptions, [[PHOTO_TOPIC]])
        self.assertEqual(len(captured.output), 1)
        self.assertIn("joined its group", captured.output[0])
        self.assertEqual(len(consumer.commits), 1)
        self.assertFalse(consumer.commits[0][1])
        self.assertEqual(producer.order[-1], ("flush",))
        self.assertEqual(producer.order[0][0], "produce")

    def test_publish_returns_false_if_delivery_fails_or_remains_pending(self):
        for producer in (FakeProducer(error=RuntimeError("opaque")), FakeProducer(remaining=1)):
            with self.subTest(producer=producer):
                delivery = KafkaDelivery(producer, FakeConsumer())
                self.assertFalse(delivery.publish([("topic", b"key", b"value")]))

    def test_commit_requires_exact_sync_ack_for_source_partition_and_next_offset(self):
        for result in (
            [],
            [SimpleNamespace(topic=PHOTO_TOPIC, partition=1, offset=2, error=None)],
            [SimpleNamespace(topic=PHOTO_TOPIC, partition=0, offset=1, error=None)],
            [SimpleNamespace(topic=PHOTO_TOPIC, partition=0, offset=2, error=RuntimeError())],
        ):
            with self.subTest(result=result):
                class BadCommitConsumer:
                    def commit(self, *, message, asynchronous):
                        self.call = (message, asynchronous)
                        return result

                message = Message()
                consumer = BadCommitConsumer()
                delivery = KafkaDelivery(FakeProducer(), consumer)
                with self.assertRaises(RuntimeError):
                    delivery.commit(message)
                self.assertEqual(consumer.call, (message, False))

    def test_timeouts_reject_nan_infinity_and_boolean_values(self):
        for timeout in (float("nan"), float("inf"), True):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                KafkaDelivery(FakeProducer(), FakeConsumer(), timeout=timeout)
        for poll_seconds in (float("nan"), float("inf"), True):
            with self.subTest(poll_seconds=poll_seconds), self.assertRaises(ValueError):
                run_consumer(FakeConsumer(), KafkaDelivery(FakeProducer(), FakeConsumer()),
                             object(), poll_seconds=poll_seconds)

    def test_factory_path_is_validated_before_import(self):
        for spec in ("", "tests.test_recognition_consumer", "bad-name:factory"):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                load_factory(spec)

    def test_fatal_service_authentication_exits_two_and_closes_consumer(self):
        consumer = Mock()
        producer = Mock()
        kafka = SimpleNamespace(Consumer=Mock(return_value=consumer),
                                Producer=Mock(return_value=producer))

        with (patch.dict(sys.modules, {"confluent_kafka": kafka}),
              patch.dict("os.environ", {
                  "KAFKA_BOOTSTRAP_SERVERS": "127.0.0.1:9092",
                  "CIRRUS_MAX_PHOTO_BYTES": str(10 * 1024 * 1024),
              }),
              patch("services.recognition.consumer.load_factory",
                    return_value=lambda **_kwargs: (object(), lambda _image: "completed")),
              patch("services.recognition.consumer.run_consumer",
                    side_effect=ServiceAuthenticationRequired("synthetic auth failure"))):
            with self.assertRaises(SystemExit) as raised:
                main()

        self.assertEqual(raised.exception.code, 2)
        consumer.close.assert_called_once_with()
        producer.flush.assert_called_once_with(10.0)


if __name__ == "__main__":
    unittest.main()
