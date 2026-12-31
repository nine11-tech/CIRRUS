# Kafka topics and event checks (S02-11)

The topics the services use, and the check every consumer runs on a record before
any effect. The event contracts themselves are S01-08: see
[contracts/README.md](../../contracts/README.md#kafka-producers-consumers-and-dlq).

## Topic catalogue

[topics.json](topics.json) lists the four business topics and one DLQ per topic.
`make validate` (and `tests/test_kafka_events.py`) check it against the contracts: the same four topics, the
record key from each schema's `x-kafka-key`, the consumer group and the
`<topic>.<consumer>.dlq` name from the `delivery.failed` schema.

| Topic | Partitions | Record key | Consumer group | DLQ |
| --- | --- | --- | --- | --- |
| `photo.stored` | 6 | `payload.photo_id` | recognition | `photo.stored.recognition.dlq` |
| `recognition.completed` | 3 | `payload.session_id` | attendance | `recognition.completed.attendance.dlq` |
| `attendance.generated` | 3 | `payload.session_id` | notifications-dispatch | `attendance.generated.notifications-dispatch.dlq` |
| `notification.requested` | 3 | `payload.session_id` | notifications-delivery | `notification.requested.notifications-delivery.dlq` |

DLQs have 1 partition. All topics: replication factor 1 (one broker), `min.insync.replicas=1`,
`cleanup.policy=delete`, `retention.ms=604800000` (7 days).

The catalogue must set exactly these three settings, since each one is compared with the
broker: `cleanup.policy` must be `delete` (keys repeat, so compaction would drop events),
`retention.ms` whole milliseconds from one minute to 365 days, and `min.insync.replicas`
from 1 to the replication factor. `make validate` refuses anything else.

These numbers are **R5 proposals, not measured sizing**:
- `photo.stored` keeps the S01-08 proposal of 6 partitions, so up to six recognition
  workers can run in parallel. S03-13 measures the real need.
- The session-keyed topics get 3 so that more than one consumer can run, while each
  session stays ordered within its partition.
- Adding partitions later moves keys to other partitions, which breaks per-session
  ordering during the change. S01-08 requires a coordinated plan for that, so change
  these before real data exists.
- 7 days matches the S01-08 idempotency-receipt proposal (receipts must be kept at
  least as long as the source topic). Retention is still to be agreed with R3/R4.

The broker must have `auto.create.topics.enable=false`, so a typo in a topic name fails
instead of silently creating a new one-partition topic.

## Consumer-side check

[scripts/kafka/events.py](../../scripts/kafka/events.py) `check_record(topic, key, value, partition=…, offset=…)`
returns `Accepted` or `Rejected`. The topic is the one the consumer subscribed to; the
event's own `event_type` never chooses the schema.

| Record | Result | DLQ `failure_code` |
| --- | --- | --- |
| Not UTF-8 JSON, not an object, a duplicate JSON key, `NaN`/`Infinity`, an empty or missing value, over 64 KiB, nested more than 32 levels | rejected | `malformed` |
| `schema_version` is `X.Y.Z` with a major other than 1 | rejected | `unsupported_version` |
| Does not match the subscribed topic's consumer schema (missing or invalid `correlation_id`, a version that is not `X.Y.Z`, an unsafe extension field, an event of another type) | rejected | `schema_invalid` |
| Record key is not the payload field named by the contract | rejected | `schema_invalid` |
| Valid `1.x.y` event with the right key | accepted | |

A rejection carries a `delivery.failed` event for the consumer's DLQ, validated against
its schema. It holds the source topic, partition, offset, consumer, attempt and failure
code. The source `event_id` and `correlation_id` are kept only when they are valid IDs;
otherwise the event ID is `null` and a new correlation ID is generated. The rejected body,
validator messages and exception text are never copied.

Producers call `encode(topic, event)`: strict producer schema, the contract key, and
the same compact bytes on every retry.

Retries live next to this check, in [retry.py](../../scripts/kafka/retry.py) (S03-05): a
shared policy of bounded attempts with exponential backoff and jitter. The first delivery
plus up to three retries, about 1 s, 5 s and 25 s apart (each moved by up to ±20 %), so a
DLQ record after exhaustion says `attempt: 4`. Only transient failures are retried; a
record this check rejects is poison and goes to the DLQ at once. Idempotency receipts and
committing offsets only after the effect is durable belong to each consumer (see the
[notifications service](../../services/notifications/README.md)). Kafka headers remain an
S01-08 proposal.

## Broker check

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install --require-hashes -r tests/contracts/requirements.lock -r tests/kafka/requirements.lock
make kafka-check
```

`make kafka-check` starts a throwaway single-node KRaft broker from the pinned
`images.kafka` in [versions.toml](../versions.toml), on a free port bound to 127.0.0.1
only, and removes it at the end. It needs Docker and about 1 GiB of memory. Then it:

1. creates the eight catalogue topics, and refuses any that already exist with a
   different partition count, replication factor or config (it never alters or deletes
   a topic);
2. produces 20 records with `acks=all` and idempotence on: each topic's valid example,
   its missing-correlation and unsupported-version examples and the valid event under a
   wrong record key, plus a compatible 1.1.0 `photo.stored`, the malformed example, a
   duplicate-key object and a `photo.stored` event on `attendance.generated`;
3. reads every record back from the broker by its partition and offset, runs
   `check_record` on it and compares the result with the expected one;
4. sends each rejection's `delivery.failed` event to its DLQ, reads it back, and checks
   that it has the exact key and bytes that were sent, matches the schema and points at
   the rejected record.

It prints one line per case, then `status=ok cases=20 accepted=5 rejected=15`, and exits 1
on any difference. The Foundation workflow runs it in the `kafka-broker` job.

To run it against a broker you already have, for example the S01-14 `make up-events`
profile once it is merged:

```sh
python3 scripts/kafka/broker_check.py --bootstrap localhost:9092 --write-synthetic-records
```

This also creates the catalogue topics there, and the 20 synthetic records and 15 DLQ
records stay in them, so use it only on a disposable broker. Without
`--write-synthetic-records` it refuses to run.

The client is `confluent-kafka` 2.16.1, hash-locked in
[tests/kafka/requirements.lock](../../tests/kafka/requirements.lock).
# S03-19 isolated replica rehearsal

`make ha-kafka` starts a unique three-broker KRaft Compose project from
`infrastructure/compose/ha-kafka.yaml`. It uses a single synthetic topic with
replication factor 3 and minimum ISR 2, checks leader and ISR state, publishes
two deterministic messages with `acks=all` and idempotence, stops the current
leader, verifies exact consumption, then restarts that broker and waits for ISR
restoration. Only that unique project's volumes are removed. Each broker logs
to `/var/lib/kafka/data/kraft` on its named volume. Without `KAFKA_LOG_DIRS` a
broker configured from the environment writes to `/tmp/kafka-logs` in its
container layer, and the volume stays empty. The runner refuses such a file
before it starts (`check_storage`). See
[`S03-19.md`](../../docs/evidence/sprint-3/S03-19.md) for actual results and
blockers. Multiple local brokers do not provide physical-host fault tolerance.
