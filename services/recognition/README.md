# services/recognition

[Synthetic reference enrollment](../../docs/operations/reference-enrollment.md)
implements the S02-10 local consent and deletion lifecycle.

[CPU baseline](../../docs/operations/recognition-baseline.md) provides S02-09
synthetic detection, alignment, embedding extraction and provenance reports.
Both are runnable local components for synthetic tests. The [S02-12 worker](worker.py)
consumes validated stored-photo records through an injected image adapter; the
[S02-14 replay](../../tests/integration/storage_kafka_ai.py) runs it with local
Swift storage and the pinned broker. Since S03-05, `process_message` retries a storage
failure with the shared backoff (scripts/kafka/retry.py) before the DLQ, with an event ID
derived from the source coordinates so a replayed letter can be deduplicated. A same-photo
conflict still goes to the DLQ as `schema_invalid`. The job receipts are still in memory, one per worker
process: durable shared receipts (needed before running several replicas) and final model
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
