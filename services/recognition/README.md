# services/recognition

[Synthetic reference enrollment](../../docs/operations/reference-enrollment.md)
implements the S02-10 local consent and deletion lifecycle.

[CPU baseline](../../docs/operations/recognition-baseline.md) provides S02-09
synthetic detection, alignment, embedding extraction and provenance reports.
Both are runnable local components for synthetic tests. The [S02-12 worker](worker.py)
consumes validated stored-photo records through an injected image adapter; the
[S02-14 replay](../../tests/integration/storage_kafka_ai.py) runs it with local
Swift storage and the pinned broker. Durable shared job receipts and final model
selection remain planned; YuNet and SFace are
provisional CPU baseline candidates.

Cloud callers construct the worker with `RecognitionWorker.from_service_credential`
instead of injecting local storage. This validates the protected application
credential, authenticates the expected project/reader role over HTTPS and installs
a read-only Swift adapter. See the [least-privilege runbook](../../docs/operations/least-privilege-swift.md)
for required endpoint, CA and byte-limit inputs and the remaining live acceptance.
The [S02-19 handoff](../../docs/operations/swift-worker-handoff.md) records the
stable reader signature, current host observations and the separate Sprint 2
adapter proposal; it does not make the frozen Sprint 3 PR a checkpoint dependency.
The cloud reader raises `ServiceAuthenticationRequired` on token expiry or HTTP
401. Let it escape the consumer loop for supervised restart; `process_message`
does not publish or commit the affected input. Do not catch-and-continue.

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
