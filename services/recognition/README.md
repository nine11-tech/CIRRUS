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

## S02-19 consumer process

The runnable Kafka loop is [`consumer.py`](consumer.py). It subscribes to the
catalogue `photo.stored` topic, disables automatic offset storage and commits,
fetches each private object through the injected Swift reader, validates its
ETag and bounded JPEG/PNG decode, publishes a result or minimized DLQ record,
and synchronously confirms the source offset only after the output acknowledgement.
Swift authentication rejection/expiry terminates the process without publishing
or committing that record.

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

## Scoped cloud-reader construction

`RecognitionWorker.from_service_credential` is an explicit construction path
for the strict read-only reader. It validates a protected application
credential, authenticates the expected project and reader role over HTTPS, and
requires an explicit storage endpoint, CA and byte limit. The default S02-19
runtime remains the independently tested `SwiftObjectAdapter` factory above;
the alternative constructor does not replace or weaken its decoding, ETag,
retry, delivery-confirmation or offset-commit behavior. See the
[least-privilege runbook](../../docs/operations/least-privilege-swift.md) and
[S02-19 handoff](../../docs/operations/swift-worker-handoff.md) for scope and
remaining live acceptance. Authentication expiry or HTTP 401 raises the shared
`ServiceAuthenticationRequired` exception; let it escape so the consumer stops
without publishing or committing the affected input.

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
