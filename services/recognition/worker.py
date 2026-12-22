"""S02-12 asynchronous recognition worker boundary.

S03-05: `process_message` retries a storage failure with the shared policy
(scripts/kafka/retry.py) before the DLQ, so the DLQ record carries the real attempt count
and an event ID derived from the source coordinates. Only a storage failure is retried
this way: an isolated inference error goes to the DLQ at once, as before. A same-photo
conflict goes to the DLQ as `schema_invalid`.
"""

from dataclasses import dataclass
from hashlib import md5, sha256
import random
import time
from typing import Callable, Protocol
from time import sleep

from infrastructure.swift.local_adapter import AccessDenied, InvalidObject, RetentionExpired, SwiftAdapterError
from infrastructure.swift.errors import ServiceAuthenticationRequired
from infrastructure.swift.http_adapter import SwiftObjectMissing, SwiftObjectTooLarge
from services.recognition.image_policy import InvalidPhoto, decode_photo
from services.recognition.api import APIError
from scripts.kafka import events, retry

# Storage failures another attempt cannot fix: the object is over the limit, the reference
# or object is invalid, its retention expired, or access is refused. They go to the DLQ without retries. A missing
# object stays retryable: Swift is eventually consistent, so a read soon after the upload can
# briefly return 404.
PERMANENT_STORAGE_ERRORS = (SwiftObjectTooLarge, InvalidObject, RetentionExpired, AccessDenied, PermissionError,
                            ValueError)


PHOTO_TOPIC = "photo.stored"
RESULT_TOPIC = "recognition.completed"
CONSUMER_GROUP = events.topic_entry(PHOTO_TOPIC)["consumer_group"]
DLQ_TOPIC = events.topic_entry(PHOTO_TOPIC)["dlq"]
WORKER_ACTOR = "recognition-worker"
OUTCOMES = frozenset(("completed", "incomplete", "failed"))


def _stable_id(kind: str, photo_id: str) -> str:
    """Keep one logical job/result identity across process restarts."""
    return sha256(f"{kind}:{photo_id}".encode("utf-8")).hexdigest()[:32]


class ImageAdapter(Protocol):
    def resolve(self, object_ref: dict) -> object:
        ...

    def fetch(self, object_ref: object, *, actor: str) -> bytes:
        ...


class BrokerDelivery(Protocol):
    def publish(self, records: list[tuple[str, bytes | None, bytes]]) -> bool:
        ...

    def commit(self, message: object) -> None:
        ...


class DeliveryNotConfirmed(RuntimeError):
    """The output/DLQ was not confirmed, so the source offset stays open."""


@dataclass(frozen=True)
class RecognitionOutput:
    outcome: str
    detections: list
    error_code: str | None = None


@dataclass(frozen=True)
class WorkerDecision:
    records: tuple[tuple[str, bytes | None, bytes], ...]
    failure_code: str | None = None
    kind: str = "completed"
    photo_id: str | None = None
    digest: str | None = None
    transient: bool = False  # Storage was not readable: decide() may try again.


class RecognitionWorker:
    """Validate, fetch and recognize one stored-photo event."""

    def __init__(self, storage: ImageAdapter, recognize: Callable[[object], str], *,
                 now=events.utc_now, make_id=events.new_id, actor=WORKER_ACTOR,
                 decoder=decode_photo, retry_delays=(), isolate_inference_errors=False, result_store=None):
        self.result_store = result_store
        self.storage = storage
        self.recognize = recognize
        self.now = now
        self.make_id = make_id
        self.actor = actor
        self.decode = decoder
        self.retry_delays = retry_delays
        self.isolate_inference_errors = isolate_inference_errors
        self.jobs = {}  # Local receipt adapter; a durable shared store is required for multi-replica use.

    def handle(self, key, value, *, partition: int, offset: int, attempt: int = 1) -> WorkerDecision:
        """Return a result, DLQ record, or known duplicate/conflict decision."""
        checked = events.check_record(
            PHOTO_TOPIC, key, value, partition=partition, offset=offset,
            attempt=attempt, now=self.now, make_id=self.make_id,
        )
        if isinstance(checked, events.Rejected):
            return WorkerDecision(((checked.dlq_topic, None, events.compact(checked.dlq_event)),),
                                  checked.failure_code, kind="rejected")

        event = checked.event
        payload = event["payload"]
        photo_id = payload["photo_id"]
        digest = sha256(events.compact(payload)).hexdigest()
        if photo_id in self.jobs:
            kind = "duplicate" if self.jobs[photo_id] == digest else "conflict"
            if kind == "duplicate":
                return WorkerDecision((), kind=kind, photo_id=photo_id)
            failed = events.dlq_event(PHOTO_TOPIC, event, "schema_invalid", partition=partition,
                                      offset=offset, attempt=attempt, now=self.now, make_id=self.make_id)
            return WorkerDecision(((DLQ_TOPIC, None, events.compact(failed)),),
                                  "schema_invalid", kind="conflict", photo_id=photo_id)
        try:
            ref = self.storage.resolve(payload["object_ref"])
            image = self.fetch_with_retry(ref)
        except ServiceAuthenticationRequired:
            # Authentication loss is not a photo-specific failure. Stop the
            # consumer for supervised credential recovery; do not DLQ or commit.
            raise
        except (SwiftAdapterError, OSError, ValueError) as error:
            # A transient storage failure is retried (decide), and any letter may be sent again
            # for the same record after a replay: a stable event ID lets a DLQ reader deduplicate it.
            letter_id = _stable_id("dlq-exhausted", f"{CONSUMER_GROUP}:{PHOTO_TOPIC}:{partition}:{offset}")
            failed = events.dlq_event(
                PHOTO_TOPIC, event, "dependency_unavailable", partition=partition,
                offset=offset, attempt=attempt, now=self.now, make_id=lambda: letter_id,
            )
            return WorkerDecision(((DLQ_TOPIC, None, events.compact(failed)),),
                                  "dependency_unavailable", kind="rejected",
                                  transient=not isinstance(error, PERMANENT_STORAGE_ERRORS))
        if not isinstance(image, bytes) or not image:
            failed = events.dlq_event(PHOTO_TOPIC, event, "schema_invalid", partition=partition,
                                      offset=offset, attempt=attempt, now=self.now, make_id=self.make_id)
            return WorkerDecision(((DLQ_TOPIC, None, events.compact(failed)),), "schema_invalid", "rejected")
        if md5(image, usedforsecurity=False).hexdigest() != payload["object_ref"]["etag"]:
            failed = events.dlq_event(PHOTO_TOPIC, event, "schema_invalid", partition=partition,
                                      offset=offset, attempt=attempt, now=self.now, make_id=self.make_id)
            return WorkerDecision(((DLQ_TOPIC, None, events.compact(failed)),), "schema_invalid", "rejected")
        try:
            frame = self.decode(image)
        except InvalidPhoto:
            failed = events.dlq_event(PHOTO_TOPIC, event, "schema_invalid", partition=partition,
                                      offset=offset, attempt=attempt, now=self.now, make_id=self.make_id)
            return WorkerDecision(((DLQ_TOPIC, None, events.compact(failed)),), "schema_invalid", "rejected")
        try:
            outcome = self.recognize(frame)
        except Exception:
            if not self.isolate_inference_errors:
                raise
            failed = events.dlq_event(
                PHOTO_TOPIC, event, "dependency_unavailable", partition=partition,
                offset=offset, attempt=attempt, now=self.now, make_id=self.make_id,
            )
            return WorkerDecision(((DLQ_TOPIC, None, events.compact(failed)),),
                                  "dependency_unavailable", kind="rejected")
        output = outcome if isinstance(outcome, RecognitionOutput) else None
        if output is not None:
            outcome = output.outcome
        if outcome not in OUTCOMES:
            raise ValueError("recognizer returned an unsupported outcome")
        if self.result_store is not None:
            if output is None:
                raise ValueError("Persisted results require structured recognition output")
            # Persist before announcing terminal state or committing the source.
            try:
                saved = self.result_store.save(event, output)
            except APIError as error:
                if error.status != 409:
                    raise
                failed = events.dlq_event(PHOTO_TOPIC, event, "schema_invalid", partition=partition,
                                          offset=offset, attempt=attempt, now=self.now, make_id=self.make_id)
                return WorkerDecision(((DLQ_TOPIC, None, events.compact(failed)),),
                                      "schema_invalid", kind="conflict", photo_id=photo_id)
            if isinstance(saved, tuple):
                # A prior write may have reached PostgreSQL before Kafka failed.
                # Republish its immutable result; downstream uses stable result_id.
                _inserted, document = saved
                event = dict(event, correlation_id=document['correlation_id'])
                outcome = document['outcome']
        result = self._result(event, outcome)
        result_key, result_value = events.encode(RESULT_TOPIC, result)
        return WorkerDecision(((RESULT_TOPIC, result_key, result_value),),
                              photo_id=photo_id, digest=digest)

    def fetch_with_retry(self, ref):
        for delay in self.retry_delays:
            try:
                return self.storage.fetch(ref, actor=self.actor)
            except (ServiceAuthenticationRequired, SwiftObjectMissing, SwiftObjectTooLarge,
                    PermissionError):
                raise
            except OSError:
                sleep(delay)
        return self.storage.fetch(ref, actor=self.actor)

    def remember(self, decision: WorkerDecision) -> None:
        if decision.kind == "completed":
            self.jobs[decision.photo_id] = decision.digest

    def _result(self, source: dict, outcome: str) -> dict:
        payload = source["payload"]
        return {
            "event_id": self.make_id(),
            "event_type": RESULT_TOPIC,
            "schema_version": "1.0.0",
            "correlation_id": source["correlation_id"],
            "occurred_at": self.now(),
            "payload": {
                "result_id": _stable_id("result", payload["photo_id"]),
                "job_id": _stable_id("job", payload["photo_id"]),
                "session_id": payload["session_id"],
                "snapshot_id": payload["snapshot_id"],
                "roster_version": payload["roster_version"],
                "outcome": outcome,
            },
        }


def decide(worker: RecognitionWorker, message: object, *, policy=retry.DEFAULT, sleep=time.sleep,
           rand=random.random) -> WorkerDecision:
    """worker.handle, tried again after a storage failure with the shared backoff. The last
    attempt's decision (its DLQ record says attempt=N) is returned if storage never answers."""
    for attempt in range(1, policy.max_attempts + 1):
        decision = worker.handle(message.key(), message.value(), partition=message.partition(),
                                 offset=message.offset(), attempt=attempt)
        if not decision.transient or attempt == policy.max_attempts:
            return decision
        sleep(policy.delay(attempt, rand))
    raise AssertionError("unreachable")  # pragma: no cover


def process_message(worker: RecognitionWorker, broker: BrokerDelivery, message: object, *,
                    policy=retry.DEFAULT, sleep=time.sleep, rand=random.random) -> WorkerDecision:
    """Publish the decision before committing the source offset."""
    if hasattr(message, "error") and message.error():
        raise RuntimeError("broker delivered an error record")
    decision = decide(worker, message, policy=policy, sleep=sleep, rand=rand)
    if decision.records and not broker.publish(list(decision.records)):
        raise DeliveryNotConfirmed("worker output was not confirmed; source remains uncommitted")
    worker.remember(decision)
    broker.commit(message)
    return decision
