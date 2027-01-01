"""S02-12 asynchronous recognition worker boundary.

S03-05: `process_message` retries a storage failure with the shared policy
(scripts/kafka/retry.py) before the DLQ, so the DLQ record carries the real attempt count
and an event ID derived from the source coordinates. Only a storage failure is retried
this way: an isolated inference error goes to the DLQ at once, as before. A same-photo
conflict goes to the DLQ as `schema_invalid`.

S04-03: every retry is logged with its wait, and every injected failure raises an alert
(`ALERT ...` on stderr by default, as in the notifications runner), with the correlation ID
and source coordinates, never the body:
- storage that failed and then answered on a later attempt (recovered after N attempts);
- storage that outlasts every retry (retries exhausted);
- a DLQ hand-off, only once the broker has confirmed the DLQ record (with its trace: code,
  attempt and correlation ID); an unconfirmed publish raises DeliveryNotConfirmed instead;
- a broker hand-off (publish and offset commit) that takes BROKER_STALL_SECONDS or more: the
  Kafka client rides out a short broker outage silently.
"""

from dataclasses import dataclass, replace
from hashlib import md5, sha256
import json
import random
import sys
import time
from typing import Callable, Protocol
from time import sleep

from infrastructure.swift.local_adapter import AccessDenied, InvalidObject, RetentionExpired, SwiftAdapterError
from infrastructure.swift.errors import ServiceAuthenticationRequired
from infrastructure.swift.http_adapter import SwiftObjectMissing, SwiftObjectTooLarge
from services.recognition.image_policy import InvalidPhoto, decode_photo
from services.recognition.api import APIError
from scripts.kafka import events, retry
from services.observability.context import bind, carrier_headers, kafka_context, reference
from services.observability.telemetry import safe_drop, safe_record

# Storage failures another attempt cannot fix: the object is over the limit, the reference
# or object is invalid, its retention expired, or access is refused. They go to the DLQ without retries. A missing
# object stays retryable: Swift is eventually consistent, so a read soon after the upload can
# briefly return 404.
PERMANENT_STORAGE_ERRORS = (SwiftObjectTooLarge, InvalidObject, RetentionExpired, AccessDenied, PermissionError,
                            ValueError)


PHOTO_TOPIC = "photo.stored"
RESULT_TOPIC = "recognition.completed"
CONSUMER_GROUP = events.topic_entry(PHOTO_TOPIC)["consumer_group"]
BROKER_STALL_SECONDS = 5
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
    telemetry_context: object | None = None
    telemetry_category: str | None = None
    transient: bool = False  # Storage was not readable: decide() may try again.


class RecognitionWorker:
    """Validate, fetch and recognize one stored-photo event."""

    def __init__(self, storage: ImageAdapter, recognize: Callable[[object], str], *,
                 now=events.utc_now, make_id=events.new_id, actor=WORKER_ACTOR,
                 decoder=decode_photo, retry_delays=(), isolate_inference_errors=False, result_store=None,
                 telemetry=None):
        self.result_store = result_store
        self.storage = storage
        self.recognize = recognize
        self.now = now
        self.make_id = make_id
        self.actor = actor
        self.decode = decoder
        self.retry_delays = retry_delays
        self.isolate_inference_errors = isolate_inference_errors
        self.telemetry = telemetry
        self.jobs = {}  # Local receipt adapter; a durable shared store is required for multi-replica use.

    def handle(self, key, value, *, partition: int, offset: int, attempt: int = 1, trace_headers=()) -> WorkerDecision:
        if self.telemetry is None:
            return self._handle(key, value, partition=partition, offset=offset, attempt=attempt)
        context, attributes, started = None, {}, 0
        try:
            checked = events.check_record(PHOTO_TOPIC, key, value, partition=partition, offset=offset, attempt=attempt)
            if isinstance(checked, events.Accepted):
                source = checked.event
                context = kafka_context(source, trace_headers, make_id=self.telemetry.make_id)
                attributes = {'photo_ref': reference('photo', source['payload']['photo_id']),
                              'session_ref': reference('session', source['payload']['session_id']),
                              'result_ref': reference('result', _stable_id('result', source['payload']['photo_id'])),
                              'event_id': source['event_id'], 'attempt': attempt}
            else:
                context = self.telemetry.context(self.telemetry.make_id())
            started = self.telemetry.monotonic()
        except Exception:
            safe_drop(self.telemetry, 'recognition')
        with bind(context):
            try:
                decision = self._handle(key, value, partition=partition, offset=offset, attempt=attempt)
            except Exception as error:
                safe_record(self.telemetry, 'service.error', 'recognition.process', 'failure',
                                           context=context, error_category='authorization' if isinstance(error, (ServiceAuthenticationRequired, PermissionError)) else 'processing', attributes=attributes,
                                           duration_ns=elapsed(self.telemetry, started))
                raise
        outcome, category = 'success', 'none'
        if decision.kind == 'duplicate':
            outcome = 'duplicate'
        elif decision.kind in ('rejected', 'conflict'):
            outcome, category = 'failure', decision.telemetry_category or ('dependency' if decision.failure_code == 'dependency_unavailable' else 'validation')
        elif decision.records:
            # Output is produced by our existing strict result builder, not untrusted JSON.
            try:
                result = json.loads(decision.records[0][2])
                result_outcome = result['payload'].get('outcome')
                if result_outcome in ('failed', 'incomplete'):
                    outcome, category = ('failure' if result_outcome == 'failed' else 'incomplete'), 'processing'
            except Exception:
                safe_drop(self.telemetry, 'recognition')
        duration = elapsed(self.telemetry, started)
        safe_record(self.telemetry, 'recognition.processed', 'recognition.process', outcome,
                                  context=context, error_category=category, duration_ns=duration, attributes=attributes)
        return replace(decision, telemetry_context=context)

    def _handle(self, key, value, *, partition: int, offset: int, attempt: int = 1) -> WorkerDecision:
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
                                  telemetry_category='authorization' if isinstance(error, PermissionError) else 'dependency',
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
                                  "dependency_unavailable", kind="rejected", telemetry_category='processing')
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


TRANSIENT = "dependency_unavailable"  # The one decision worth trying again: storage was not readable.


def stderr_line(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def stderr_alert(line: str) -> None:
    print(f"ALERT {line}", file=sys.stderr, flush=True)


def _where(message: object) -> str:
    return f"group={CONSUMER_GROUP} partition={message.partition()} offset={message.offset()}"


def _correlation(decision: WorkerDecision) -> str:
    """The correlation ID of the decision's first record, for an alert line (never the body)."""
    for _topic, _key, value in decision.records:
        try:
            return f" correlation={json.loads(value)['correlation_id']}"
        except (ValueError, KeyError, TypeError):
            return ""
    return ""


def decide(worker: RecognitionWorker, message: object, *, policy=retry.DEFAULT, sleep=time.sleep,
           rand=random.random, log=stderr_line, alert=stderr_alert, trace_headers=()) -> WorkerDecision:
    """worker.handle, tried again after a storage failure with the shared backoff. The last
    attempt's decision (its DLQ record says attempt=N) is returned if storage never answers.
    Both a recovery after failed attempts and the exhaustion of every retry raise an alert;
    the DLQ hand-off is reported by process_message, once the broker has confirmed it."""
    for attempt in range(1, policy.max_attempts + 1):
        decision = worker.handle(message.key(), message.value(), partition=message.partition(),
                                 offset=message.offset(), attempt=attempt,
                                 trace_headers=trace_headers)
        if not decision.transient:
            # A permanent storage failure is not retried; "recovered" means storage answered.
            if attempt > 1 and decision.failure_code != TRANSIENT:
                alert(f"{_where(message)}: storage recovered after {attempt} attempts "
                      f"({attempt - 1} failed, {TRANSIENT}){_correlation(decision)}")
            return decision
        if attempt == policy.max_attempts:
            alert(f"{_where(message)}: {attempt} attempts failed (storage not readable); "
                  f"retries exhausted{_correlation(decision)}")
            return decision
        wait = policy.delay(attempt, rand)
        log(f"{_where(message)} retry after attempt {attempt} ({TRANSIENT}) in {wait:.2f} s")
        sleep(wait)
    raise AssertionError("unreachable")  # pragma: no cover


def _trace(decision: WorkerDecision) -> str:
    """The DLQ trace for a log line: code, attempt and correlation, never the body."""
    for topic, _key, value in decision.records:
        if topic == DLQ_TOPIC:
            failed = json.loads(value)
            return (f" code={failed['payload']['failure_code']} attempt={failed['payload']['attempt']} "
                    f"correlation={failed['correlation_id']}")
    return ""


def process_message(worker: RecognitionWorker, broker: BrokerDelivery, message: object, *,
                    policy=retry.DEFAULT, sleep=time.sleep, rand=random.random,
                    log=stderr_line, alert=stderr_alert, clock=time.monotonic) -> WorkerDecision:
    """Publish the decision before committing the source offset."""
    if hasattr(message, "error") and message.error():
        raise RuntimeError("broker delivered an error record")
    try:
        trace_headers = carrier_headers(message) if worker.telemetry is not None else ()
    except Exception:
        safe_drop(worker.telemetry, 'recognition')
        trace_headers = ()
    decision = decide(worker, message, policy=policy, sleep=sleep, rand=rand, log=log, alert=alert,
                      trace_headers=trace_headers)
    handed_off = clock()
    publication_context = None
    if worker.telemetry is not None and decision.telemetry_context is not None:
        try:
            publication_context = decision.telemetry_context.child(make_id=worker.telemetry.make_id)
        except Exception:
            safe_drop(worker.telemetry, 'recognition')
    if decision.records:
        publish_headers, headers = None, None
        if publication_context is not None:
            try:
                publish_headers = getattr(broker, 'publish_with_headers', None)
                if callable(publish_headers):
                    headers = publication_context.kafka_headers()
            except Exception:
                safe_drop(worker.telemetry, 'recognition')
                publish_headers = None
        try:
            if callable(publish_headers):
                confirmed = publish_headers(list(decision.records), headers)
            else:
                confirmed = broker.publish(list(decision.records))
        except Exception:
            observe_publish_failure(worker, decision)
            raise
        if not confirmed:
            observe_publish_failure(worker, decision)
            raise DeliveryNotConfirmed("worker output was not confirmed; source remains uncommitted")
    trace = _trace(decision)
    if trace:  # Only now is the DLQ record on the broker.
        alert(f"{_where(message)}: sent to the DLQ{trace}")
    if worker.telemetry is not None and decision.records and decision.records[0][0] == RESULT_TOPIC:
        try:
            source = json.loads(message.value())
            result = json.loads(decision.records[0][2])
            context = publication_context
            safe_record(worker.telemetry, 'recognition.published', 'kafka.publish', 'success', context=context,
                                         attributes={'photo_ref': reference('photo', source['payload']['photo_id']),
                                                     'session_ref': reference('session', source['payload']['session_id']),
                                                     'result_ref': reference('result', result['payload']['result_id']),
                                                     'event_id': result['event_id']})
        except Exception:
            safe_drop(worker.telemetry, 'recognition')
    worker.remember(decision)
    broker.commit(message)
    took = clock() - handed_off
    if took >= BROKER_STALL_SECONDS:
        alert(f"{_where(message)}: broker hand-off (publish, commit) took {took:.1f} s")
    if decision.kind != "completed":
        log(f"{_where(message)} outcome={decision.kind}{trace}")
    return decision


def observe_publish_failure(worker, decision):
    if worker.telemetry is not None:
        try:
            context = decision.telemetry_context.child(make_id=worker.telemetry.make_id)
            safe_record(worker.telemetry, 'service.error', 'kafka.publish', 'failure', context=context,
                                         error_category='delivery')
        except Exception:
            safe_drop(worker.telemetry, 'recognition')


def elapsed(telemetry, started):
    try:
        return max(0, telemetry.monotonic() - started)
    except Exception:
        return 0
