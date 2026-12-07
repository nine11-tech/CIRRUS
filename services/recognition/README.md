# services/recognition

[Synthetic reference enrollment](../../docs/operations/reference-enrollment.md)
implements the S02-10 local consent and deletion lifecycle.

[CPU baseline](../../docs/operations/recognition-baseline.md) provides S02-09
synthetic detection, alignment, embedding extraction and provenance reports.
Both are runnable local components for synthetic tests. The [S02-12 worker](worker.py)
consumes validated stored-photo records through an injected image adapter; the
[S02-14 replay](../../tests/integration/storage_kafka_ai.py) runs it with local
Swift storage and the pinned broker. Since S03-05, `process_message` retries a storage
failure with the shared backoff (scripts/kafka/retry.py) before the DLQ, and a same-photo
conflict goes to the DLQ as `conflict`. Since S04-03 it logs each retry and each DLQ
hand-off with its trace, and raises an `ALERT` when storage recovers after failed reads, when
storage outlasts every retry, when the broker confirms a DLQ record (never before), or when a
broker hand-off takes 5 s or more ([evidence](../../docs/evidence/sprint-4/S04-03.md)). It retries
every storage error, a deleted object and a denied read included, before the DLQ. The job
receipts are still in memory, one per worker process (a crash after publishing a result and
before the commit recognizes the photo again, with the same `result_id` and `job_id`): durable shared receipts (needed before running several replicas) and final model
selection remain planned; YuNet and SFace are
provisional CPU baseline candidates.

S01-08 [OpenAPI v1](../../contracts/http/v1/recognition.openapi.json) describes jobs
and protected identity proposals. See [event ownership and pending team decisions](../../contracts/README.md).
Kafka carries result references, never images or embeddings. Recognition cannot finalize attendance.

[Sprint 1 experiments](experiments/README.md) provide a synthetic privacy adapter
and a separately invoked, pinned CPU feasibility run. See
[S01-03 evidence](../../docs/evidence/sprint-1/S01-03.md) and
[S01-04 evidence](../../docs/evidence/sprint-1/S01-04.md). These do not implement the service.

Teachers discover a job with GET `/jobs?session_id=…&photo_id=…`; an empty list
means asynchronous creation is still pending. GET `/jobs/{job_id}` exposes a
nullable result reference until terminal status. POST `/jobs` is service-only.
Result/event/job bindings and detection IDs must validate before attendance
consumption. See the [workflow](../../contracts/README.md#frontend-workflow-and-refresh-recovery).
