"""S02-12 asynchronous recognition worker boundary."""

from dataclasses import dataclass
from typing import Callable, Protocol

from scripts.kafka import events


PHOTO_TOPIC = "photo.stored"
RESULT_TOPIC = "recognition.completed"
CONSUMER_GROUP = events.topic_entry(PHOTO_TOPIC)["consumer_group"]
DLQ_TOPIC = events.topic_entry(PHOTO_TOPIC)["dlq"]
WORKER_ACTOR = "recognition-worker"
OUTCOMES = frozenset(("completed", "incomplete", "failed"))


class ImageAdapter(Protocol):
    def fetch(self, object_ref: dict, *, actor: str) -> bytes:
        ...


class BrokerDelivery(Protocol):
    def publish(self, records: list[tuple[str, bytes | None, bytes]]) -> bool:
        ...

    def commit(self, message: object) -> None:
        ...


class DeliveryNotConfirmed(RuntimeError):
    """The output/DLQ was not confirmed, so the source offset stays open."""


@dataclass(frozen=True)
class WorkerDecision:
    records: tuple[tuple[str, bytes | None, bytes], ...]
    failure_code: str | None = None


class RecognitionWorker:
    """Validate, fetch and recognize one stored-photo event."""

    def __init__(self, storage: ImageAdapter, recognize: Callable[[bytes], str], *,
                 now=events.utc_now, make_id=events.new_id, actor=WORKER_ACTOR):
        self.storage = storage
        self.recognize = recognize
        self.now = now
        self.make_id = make_id
        self.actor = actor

    def handle(self, key, value, *, partition: int, offset: int, attempt: int = 1) -> WorkerDecision:
        """Return exactly one result or DLQ record; never silently discard input."""
        checked = events.check_record(
            PHOTO_TOPIC, key, value, partition=partition, offset=offset,
            attempt=attempt, now=self.now, make_id=self.make_id,
        )
        if isinstance(checked, events.Rejected):
            return WorkerDecision(((checked.dlq_topic, None, events.compact(checked.dlq_event)),),
                                  checked.failure_code)

        event = checked.event
        payload = event["payload"]
        try:
            image = self.storage.fetch(payload["object_ref"], actor=self.actor)
            if not isinstance(image, bytes) or not image:
                raise ValueError("image adapter returned no bytes")
            outcome = self.recognize(image)
            if outcome not in OUTCOMES:
                raise ValueError("recognizer returned an unsupported outcome")
            result = self._result(event, outcome)
            result_key, result_value = events.encode(RESULT_TOPIC, result)
            return WorkerDecision(((RESULT_TOPIC, result_key, result_value),))
        except Exception:
            failed = events.dlq_event(
                PHOTO_TOPIC, event, "dependency_unavailable", partition=partition,
                offset=offset, attempt=attempt, now=self.now, make_id=self.make_id,
            )
            return WorkerDecision(((DLQ_TOPIC, None, events.compact(failed)),),
                                  "dependency_unavailable")

    def _result(self, source: dict, outcome: str) -> dict:
        payload = source["payload"]
        return {
            "event_id": self.make_id(),
            "event_type": RESULT_TOPIC,
            "schema_version": "1.0.0",
            "correlation_id": source["correlation_id"],
            "occurred_at": self.now(),
            "payload": {
                "result_id": self.make_id(),
                "job_id": self.make_id(),
                "session_id": payload["session_id"],
                "snapshot_id": payload["snapshot_id"],
                "roster_version": payload["roster_version"],
                "outcome": outcome,
            },
        }


def process_message(worker: RecognitionWorker, broker: BrokerDelivery, message: object) -> WorkerDecision:
    """Publish the decision before committing the source offset."""
    decision = worker.handle(
        message.key(), message.value(), partition=message.partition(), offset=message.offset(),
    )
    if not broker.publish(list(decision.records)):
        raise DeliveryNotConfirmed("worker output was not confirmed; source remains uncommitted")
    broker.commit(message)
    return decision
