# services/recognition

[Synthetic reference enrollment](../../docs/operations/reference-enrollment.md)
implements the S02-10 local consent and deletion lifecycle.

[CPU baseline](../../docs/operations/recognition-baseline.md) provides S02-09
synthetic detection, alignment, embedding extraction and provenance reports.
Both are runnable local components for synthetic tests. The [S02-12 worker](worker.py)
consumes validated stored-photo records through an injected image adapter; the
[S02-14 replay](../../tests/integration/storage_kafka_ai.py) runs it with local
Swift storage and the pinned broker. Since S03-05, `process_message` retries a transient
storage failure with the shared backoff (scripts/kafka/retry.py) before the DLQ, with an event ID
derived from the source coordinates so a replayed letter can be deduplicated. A missing object
counts as transient, because Swift is eventually consistent. Permanent failures (an object over
the limit, an invalid reference, an expired retention, access refused) go to the DLQ after one
attempt. The consumer has no inner storage retries, and `consumer_config` sizes
`max.poll.interval.ms` for the shared policy. A same-photo
conflict still goes to the DLQ as `schema_invalid`. Since S04-03 it logs each retry and each DLQ
hand-off with its trace, and raises an `ALERT` when storage recovers after failed reads, when
storage outlasts every retry, when the broker confirms a DLQ record (never before), or when a
broker hand-off takes 5 s or more ([evidence](../../docs/evidence/sprint-4/S04-03.md)). The job receipts are still in memory, one per worker
process (a crash after publishing a result and before the commit recognizes the photo again,
with the same `result_id` and `job_id`): durable shared receipts (needed before running several replicas) and final model
selection remain planned; YuNet and SFace are
provisional CPU baseline candidates.

## S02-19 consumer process

The runnable Kafka loop is [`consumer.py`](consumer.py). It subscribes to the
catalogue `photo.stored` topic, disables automatic offset storage and commits,
fetches each private object through the injected Swift reader, validates its
ETag and bounded JPEG/PNG decode, publishes a result or minimized DLQ record,
and synchronously confirms the source offset only after the output acknowledgement.
One storage HTTP 401 triggers one Keystone re-authentication and one retry; a
second 401 or any 403 terminates the consumer (exit code 2) without publishing
or committing that record. The consumer closes on this fatal exception, so the
same adapter is not reused in-process.

Install the hash-pinned recognition and Kafka dependencies:

```sh
python3 -m pip install --require-hashes -r services/recognition/experiments/requirements.lock
python3 -m pip install --require-hashes -r tests/contracts/requirements.lock
python3 -m pip install --require-hashes -r tests/kafka/requirements.lock
```

Configure the process with `KAFKA_BOOTSTRAP_SERVERS`,
`CIRRUS_MAX_PHOTO_BYTES=10485760`, `CIRRUS_RECOGNITION_MODEL_CACHE` and
`CIRRUS_RECOGNITION_SIMILARITY_THRESHOLD`, then run:

```sh
python3 -m services.recognition.consumer
```

The default runtime factory builds the real HTTPS Swift reader and pinned CPU
baseline. It reads its protected reader credential from
`CIRRUS_SWIFT_CREDENTIAL_FILE` and uses `CIRRUS_SWIFT_STORAGE_URL`,
`CIRRUS_SWIFT_PROJECT_ID`, `CIRRUS_SWIFT_CONTAINER` and `CIRRUS_SWIFT_CA_FILE`.
The reader stops at limit + 1 before decoding and verifies TLS/CA and object
integrity. Do not put credentials in the environment, repository, command line
or logs. Model files must already be present in the verified cache; startup
never downloads weights.

The checkpoint runner supplies the broker under `KAFKA_BOOTSTRAP_SERVERS`.
The 10 MiB encoded limit is also applied by the uploader; the decoder rejects
images above 4096 × 4096 and the consumer processes one image at a time.
The process logs `Recognition consumer joined its group and received a partition assignment`
only after Kafka reports an assignment; the runner can use this line as its
consumer readiness signal.

## Scoped cloud-reader path

The consumer's default runtime factory builds the shared
`SwiftObjectAdapter.from_credential_file` with actor `recognition-worker`; this
maps to the exact `cirrus-swift-reader` role and the configured project. Keep
that adapter as the single reader implementation: do not introduce a parallel
client with different failure or retry semantics. A 401 causes one
re-authentication and retry; a second 401 or any 403 raises the shared
`ServiceAuthenticationRequired`, which exits the consumer with code 2 and no
publish or input commit. A Keystone token with the wrong project, role or
method, or an unparseable token body, raises the same error; a Keystone reply
that is not 200/201 or has no `X-Subject-Token` stays retryable. Transient
transport failures use the worker's bounded retry delays. See the
[least-privilege runbook](../../docs/operations/least-privilege-swift.md) for
credential and response-trace requirements, and the [S02-19
handoff](../../docs/operations/swift-worker-handoff.md) for live checkpoint
boundaries.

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
The runnable [HTTP read API and durable terminal result store](HTTP.md) supply the
S03-24 job discovery/status/result interface. Their deployment prerequisites and
limitations are documented there.

## S03-14 instrumentation

RecognitionWorker accepts optional Telemetry. It records processing attempts and
confirmed publication separately, preserves envelope correlation and supports an
optional header-capable broker without changing business event bytes. See the
[runbook](../../docs/operations/observability.md) and
[evidence](../../docs/evidence/sprint-3/S03-14.md).
