# services/notifications

S02-13 MVP: the event-driven part of the notifications service. It turns a finalized
attendance session into exactly one in-app notification for the teacher who finalized
it, however often the event is delivered. Contracts: [OpenAPI v1](../../contracts/http/v1/notifications.openapi.json),
[events, consumer groups and DLQs](../../contracts/README.md#kafka-producers-consumers-and-dlq).

Not yet: the HTTP API (it needs Keystone authorization, S02-04), the PostgreSQL schema
and role, a container image and deployment (S03-11), retries with backoff and alerts
(S03-05), and notification content (S03-15).

## Flow

Dispatch and delivery are two consumer groups in this one service, not two services.

| Group | Reads | Does |
| --- | --- | --- |
| `notifications-dispatch` | `attendance.generated` (the terminal event, after human finalization) | Records one request for `payload.finalized_by` on channel `in_app`, status `queued`, and puts the `notification.requested` event in the outbox |
| `notifications-delivery` | `notification.requested` | Adds one entry to the recipient's in-app inbox and sets the request to `sent` |

Every record first goes through the S02-11 consumer-side check
([scripts/kafka/events.py](../../scripts/kafka/events.py)): a record that fails it has no
effect and goes to the group's DLQ as a minimized `delivery.failed` event.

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
  `quarantine` table (coordinates and content hash, never the body). S01-08's DLQ failure
  codes have no value for this yet; the team should add one (S03-05).
- Content is compared by SHA-256 over sorted-key compact JSON, not RFC 8785 JCS, which is
  still an S01-08 proposal.
- Only known fields are copied from `attendance.generated` into `notification.requested`;
  unknown 1.x metadata does not travel on.

The [runner](notifications/runner.py) commits a record's offset only after its
transaction, after a rejection is confirmed in the DLQ, and after an attempt to publish
the outbox. If the DLQ write is not confirmed, it stops without committing. An outbox row
whose publish is not confirmed stays and is sent again later with the same bytes.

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
record on the broker.
