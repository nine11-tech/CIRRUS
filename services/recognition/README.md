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
python3 -m pip install --require-hashes -r tests/kafka/requirements.lock
```

After the shared Sprint 2 Swift reader factory is available, configure the
process with `CIRRUS_KAFKA_BOOTSTRAP_SERVERS`,
`CIRRUS_MAX_PHOTO_BYTES=10485760`, and
`CIRRUS_RECOGNITION_FACTORY=package.module:factory`, then run:

```sh
python3 -m services.recognition.consumer
```

The trusted deployment factory is called as `factory(max_photo_bytes=10485760)`
and must return `(reader, recognize)`;
the reader must use its protected reader credential, verified HTTPS/CA settings,
and enforce the encoded-byte cap while streaming (at most limit + 1 bytes) before
returning. The application limit is an R4 handoff proposal awaiting R1/R2/R3
confirmation on #148. Do not put credentials in the environment, repository,
command line, or logs; use the protected credential-file mechanism agreed by R2/R5.
No factory or live Swift endpoint is included here yet, so this command becomes
operational only after that adapter handoff lands.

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
