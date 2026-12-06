# services/notifications

S02-13 MVP: the event-driven part of the notifications service. It turns a finalized
attendance session into exactly one in-app notification for the teacher who finalized
it, however often the event is delivered. Contracts: [OpenAPI v1](../../contracts/http/v1/notifications.openapi.json),
[events, consumer groups and DLQs](../../contracts/README.md#kafka-producers-consumers-and-dlq).

Not yet: the HTTP API (it needs Keystone authorization, S02-04), the PostgreSQL schema
and role, a container image and deployment (S03-11), and notification content (S03-15).
Retries with backoff, alerts and the DLQ for conflicts were added by S03-05 (below).

## Flow

Dispatch and delivery are two consumer groups in this one service, not two services.

| Group | Reads | Does |
| --- | --- | --- |
| `notifications-dispatch` | `attendance.generated` (the terminal event, after human finalization) | Records one request for `payload.finalized_by` on channel `in_app`, status `queued`, and puts the `notification.requested` event in the outbox |
| `notifications-delivery` | `notification.requested` | Adds one entry to the recipient's in-app inbox and sets the request to `sent` |

Every record first goes through the S02-11 consumer-side check
([scripts/kafka/events.py](../../scripts/kafka/events.py)): a record that fails it has no
effect and goes to the group's DLQ as a minimized `delivery.failed` event, once (see
[Retries, alerts and the DLQ](#retries-alerts-and-the-dlq)).

## Why a duplicate never makes a second notification

Three unique keys in [store.py](notifications/store.py), each written in the same
transaction as the effect:

| Key | Stops |
| --- | --- |
| receipt `(consumer group, event_id)` | the same event handled twice: redelivery, a restart before the offset commit, a replay |
| request `(finalization_id, recipient_id, channel)` | a second event for the same finalization under a new event ID |
| inbox `notification_id` | a second inbox entry for one request |

- The notification ID and the `notification.requested` event ID are derived from
  `(finalization_id, recipient_id, channel)`, so every retry and replay produces the same IDs
  and the same outbox bytes.
- An event ID seen before with different content is not applied. It is recorded in the
  `quarantine` table (coordinates, content hash and reason, never the body), with reason
  `content_changed`.
- An event that contradicts the stored request is not applied either and is quarantined
  with reason `binding_mismatch`: in delivery, a `notification.requested` whose ID is
  stored with another finalization, recipient, channel, session or module; in dispatch, a
  second `attendance.generated` for the same finalization with another session or module.
  Nothing is written for it, not even a receipt.
- Both kinds of conflict also go to the DLQ with failure code `conflict` (added to the
  S01-08 `delivery.failed` schema by S03-05). The DLQ gets only the code; the detailed
  reason stays in the `quarantine` table.
- Content is compared by SHA-256 over sorted-key compact JSON, not RFC 8785 JCS, which is
  still an S01-08 proposal.
- Only known fields are copied from `attendance.generated` into `notification.requested`;
  unknown 1.x metadata does not travel on.

The [runner](notifications/runner.py) commits a record's offset only after its
transaction, after a rejection is confirmed in the DLQ, and after an attempt to publish
the outbox. If the DLQ write is not confirmed, it stops without committing. It also stops
if the broker does not confirm the offset commit for every partition. An outbox row whose
publish is not confirmed stays and is sent again with the same bytes: after the next
record, and every 5 seconds while no record arrives, so a notification goes out once the
broker is back even if nothing else comes in.

## Retries, alerts and the DLQ

S03-05. The runner uses the shared policy in
[scripts/kafka/retry.py](../../scripts/kafka/retry.py): the first delivery plus up to three
retries, about 1 s, 5 s and 25 s apart, each moved by up to ±20 % so consumers that failed
together do not retry together. Clock, sleep and randomness are injectable.

| Failure | What happens | Offset |
| --- | --- | --- |
| Poison: malformed, invalid, unsupported version, or a conflict | No retry: it would fail the same way. One `delivery.failed` to the group's DLQ, recorded in `dead_letters` | Committed after the DLQ confirms |
| Transient: the database is locked or busy, or the handler raises `retry.Transient` | Retried with backoff. If every attempt fails: an alert, and the DLQ with `dependency_unavailable` and `attempt` set to the number of attempts made | Committed after the effect, or after the DLQ confirms |
| The DLQ does not confirm | Retried with the same policy. Then an alert, and the service stops | Not committed: the record is read again on restart |
| Anything else (a bug) | The service stops; no retry | Not committed |
| The broker stops answering or restarts (S04-03) | The Kafka client queues and retries; the loop waits. An error the client reports (all brokers down, connection refused) raises one alert per error name until a record is committed again, and a hand-off (DLQ, outbox, commit) that takes `BROKER_STALL_SECONDS` (5 s) or more raises an alert. If the commit fails, the service stops and is restarted | Committed once the broker confirms |

Why a replay does not send poison to the DLQ again: `dead_letters` keys each one by its
source coordinates (topic, partition, offset), which Kafka never reuses for another record.
The DLQ event's exact bytes are stored with it, in the same transaction as the quarantine
row. Once the broker confirms the letter, `sent_at` is recorded (retried if the database
is busy), and a replay that finds it does not send the letter again.

The guarantee is **at least once, with a stable deduplication key**, not exactly once.
Between the broker's confirmation and `sent_at`, a crash (or a database that stays busy
through every retry, which raises an alert) leaves the row unsent, and the next read of
the record sends the same bytes again. The DLQ topic then holds two copies with the same
`delivery.failed` event ID; a DLQ reader deduplicates on that ID. A letter the broker never
confirmed (a DLQ outage) is sent again in the same way.

Why an exhausted record is not recorded there: once the cause is fixed, an operator
replay must handle it, not skip it. Its effect is still protected by the receipt and
business keys above.

The DLQ record is the trace: source topic, partition, offset, event ID when valid, and the
correlation ID (a new one when the source had none valid), never the body. The runner's log
line for it has the same fields. Alerts go to stderr with the prefix `ALERT`; routing them
to the team's alerting is deployment work (S03-11).

S04-03 injected broker outages, a broker restart and SIGKILLs of this consumer at three
points (after the effect, after the outbox before the offset commit, and between the outbox
confirmation and its `published_at`): each finalization made one request, inbox entry and
`notification.requested` event ID. See `make failure-injection-check` and the
[evidence](../../docs/evidence/sprint-4/S04-03.md).

SQLite is the local adapter for this MVP. The deployed service will use its own
PostgreSQL schema and role (S01-09 pattern) with the same constraints.

## Run

Needs the contract tools and Kafka client locks (see
[infrastructure/kafka/README.md](../../infrastructure/kafka/README.md#broker-check)).

```sh
python3 -m unittest tests.test_notifications   # offline, fake Kafka
make notifications-check                      # real broker, throwaway
cd services/notifications && python3 -m notifications --bootstrap localhost:9092 --db notifications.db
```

`make notifications-check` starts a throwaway broker from the pinned image, produces the
`attendance.generated` example twice plus three variants, and runs the service three
times: first, after a restart, and replaying both groups from the beginning. After each
run there must be one request (`sent`), one inbox entry and one `notification.requested`
record on the broker, and two DLQ records (the invalid event and the conflict), not
resent by the replay.

`make kafka-reliability-check` (S03-05) adds transient failures and an operator replay
after the cause is fixed; see [tests/integration](../../tests/integration/README.md).
