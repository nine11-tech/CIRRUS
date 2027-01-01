"""Runnable Kafka shell for the S02-19 recognition consumer.

The Swift reader and recognizer are supplied by a trusted deployment factory;
the service never derives storage endpoints or identity from Kafka events.
"""

from importlib import import_module
import logging
import math
import os
import re

from infrastructure.swift.errors import ServiceAuthenticationRequired
from services.recognition.image_policy import MAX_PHOTO_BYTES
from scripts.kafka import retry
from services import kafka_tls
from services.recognition.worker import (
    CONSUMER_GROUP,
    PHOTO_TOPIC,
    RecognitionWorker,
    process_message,
)


LOGGER = logging.getLogger(__name__)
FACTORY_NAME = "CIRRUS_RECOGNITION_FACTORY"
BOOTSTRAP_NAME = "KAFKA_BOOTSTRAP_SERVERS"
PHOTO_LIMIT_NAME = "CIRRUS_MAX_PHOTO_BYTES"
_FACTORY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")


# One photo's worst case for max.poll.interval.ms. Each attempt of the retry policy may block
# on one Swift read: authentication, then the GET, and the same again after a 401, each
# request with the adapter's 10 s socket timeout. After the last attempt come the confirmed
# publish (KafkaDelivery's 10 s) and an inference allowance; inference itself has no timeout.
SWIFT_READ_SECONDS = 40
PUBLISH_SECONDS = 10
INFERENCE_ALLOWANCE_SECONDS = 30


def poll_interval_ms(policy=retry.DEFAULT):
    return retry.poll_interval_ms((policy, SWIFT_READ_SECONDS),
                                  fixed_seconds=PUBLISH_SECONDS + INFERENCE_ALLOWANCE_SECONDS)


def consumer_config(bootstrap_servers):
    if (not isinstance(bootstrap_servers, str) or not bootstrap_servers.strip()
            or bootstrap_servers != bootstrap_servers.strip()):
        raise ValueError("Kafka bootstrap servers are required")
    return {
        "bootstrap.servers": bootstrap_servers,
        "group.id": CONSUMER_GROUP,
        "auto.offset.reset": "earliest",
        "enable.auto.commit": False,
        "enable.auto.offset.store": False,
        "max.poll.interval.ms": poll_interval_ms(),
        **kafka_tls.client_settings(),
    }


def producer_config(bootstrap_servers):
    # Validate with the same strict rule and use broker-confirmed, idempotent writes.
    consumer_config(bootstrap_servers)
    return {
        "bootstrap.servers": bootstrap_servers,
        "acks": "all",
        "enable.idempotence": True,
        **kafka_tls.client_settings(),
    }


def configured_photo_limit(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise ValueError("CIRRUS_MAX_PHOTO_BYTES must be set to the approved byte limit")
    if value != str(MAX_PHOTO_BYTES):
        raise ValueError("CIRRUS_MAX_PHOTO_BYTES does not match the approved limit")
    return MAX_PHOTO_BYTES


def load_factory(spec):
    if not isinstance(spec, str) or not _FACTORY.fullmatch(spec):
        raise ValueError("A trusted module:factory path is required")
    module_name, factory_name = spec.split(":", 1)
    factory = getattr(import_module(module_name), factory_name, None)
    if not callable(factory):
        raise ValueError("Configured recognition factory is unavailable")
    return factory


class KafkaDelivery:
    """Synchronous producer confirmation and explicit source-offset commit."""

    def __init__(self, producer, consumer, *, timeout=10.0):
        if (not isinstance(timeout, (int, float)) or isinstance(timeout, bool)
                or not math.isfinite(timeout) or timeout <= 0):
            raise ValueError("Delivery timeout must be positive")
        self.producer = producer
        self.consumer = consumer
        self.timeout = float(timeout)

    def publish(self, records):
        if not records:
            return True
        delivered = []
        failed = []

        def callback(error, _message):
            if error is None:
                delivered.append(True)
            else:
                failed.append(True)

        try:
            for topic, key, value in records:
                self.producer.produce(topic, key=key, value=value, on_delivery=callback)
            remaining = self.producer.flush(self.timeout)
        except Exception:
            # Do not log broker exceptions or message payloads; the offset stays open.
            return False
        return remaining == 0 and not failed and len(delivered) == len(records)

    def commit(self, message):
        try:
            partitions = self.consumer.commit(message=message, asynchronous=False)
        except Exception:
            raise RuntimeError("source offset commit was not confirmed") from None
        expected = (message.topic(), message.partition(), message.offset() + 1)
        if (not isinstance(partitions, (list, tuple)) or len(partitions) != 1
                or any(partition.error is not None for partition in partitions)):
            raise RuntimeError("source offset commit was not confirmed")
        committed = partitions[0]
        if ((committed.topic, committed.partition, committed.offset) != expected
                or committed.error is not None):
            raise RuntimeError("source offset commit was not confirmed")


def run_consumer(consumer, delivery, worker, *, should_stop=lambda: False, poll_seconds=1.0):
    if (not callable(should_stop) or not isinstance(poll_seconds, (int, float))
            or isinstance(poll_seconds, bool) or not math.isfinite(poll_seconds)
            or poll_seconds <= 0):
        raise ValueError("A stop predicate and positive poll interval are required")
    consumer.subscribe([PHOTO_TOPIC])
    ready = False
    while not should_stop():
        message = consumer.poll(float(poll_seconds))
        assignment = getattr(consumer, "assignment", None)
        if not ready and callable(assignment) and assignment():
            LOGGER.info("Recognition consumer joined its group and received a partition assignment")
            ready = True
        if message is None:
            continue
        process_message(worker, delivery, message)


def main():
    from confluent_kafka import Consumer, Producer

    bootstrap = os.environ.get(BOOTSTRAP_NAME, "")
    config = consumer_config(bootstrap)
    photo_limit = configured_photo_limit(os.environ.get(PHOTO_LIMIT_NAME))
    factory_spec = os.environ.get(FACTORY_NAME, "services.recognition.runtime:build")
    factory = load_factory(factory_spec)
    storage, recognize = factory(max_photo_bytes=photo_limit)
    store = None
    if os.environ.get("CIRRUS_RECOGNITION_PERSIST_RESULTS") == "1":
        from services.recognition.__main__ import results_store
        store = results_store()
    # No inner storage retries: process_message's shared policy is the one retry budget, and
    # poll_interval_ms() sizes the consumer for it.
    worker = RecognitionWorker(storage, recognize, result_store=store, isolate_inference_errors=True)
    consumer = Consumer(config)
    producer = Producer(producer_config(bootstrap))
    delivery = KafkaDelivery(producer, consumer)
    try:
        run_consumer(consumer, delivery, worker)
    except ServiceAuthenticationRequired:
        LOGGER.error("Swift authentication expired or was rejected; consumer stopped")
        raise SystemExit(2) from None
    finally:
        consumer.close()
        producer.flush(10.0)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
