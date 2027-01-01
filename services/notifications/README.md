# services/notifications

S02-13 MVP: the event-driven part of the notifications service. It turns a finalized
attendance session into exactly one in-app notification for the teacher who finalized
it, however often the event is delivered. S03-15 adds the notification's content and the
guard that keeps biometric and recognition data out of it. Contracts: [OpenAPI v1](../../contracts/http/v1/notifications.openapi.json),
[events, consumer groups and DLQs](../../contracts/README.md#kafka-producers-consumers-and-dlq).

Not yet: the HTTP API (it needs Keystone authorization, S02-04) and a built container image.
Notification content was added by S03-15, retries with backoff, alerts and DLQ replay
protection by S03-05, and the deployed start (PostgreSQL, Kafka over TLS, the release chart) for
issue #61 (below).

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
- Neither kind of conflict goes to the DLQ: `delivery.failed` v1 has no failure code for
  it, and adding an enum value would break older DLQ readers (contracts/README.md). The
  `quarantine` table is the record of conflicts.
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

## Notification content (S03-15)

An inbox item is the stored IDs plus a title and a body:

```text
Attendance finalized
Attendance for session synthetic-session (module synthetic-module) was finalized on 2026-01-01 at 10:01 UTC.
```

- **Only allowlisted fields.** [content.py](notifications/content.py) reads exactly
  `module_id`, `session_id` and `finalized_at`, the fields `attendance.generated` carries
  for this, whatever else the event or row holds. Dispatch stores `finalized_at` on the
  request; nothing else from the event is kept. So unknown 1.x metadata, recognition
  results and biometric data have no path into a notification, its storage or the
  `notification.requested` event, and no contract changes.
- **No counts or names.** The terminal event has no attendance totals, student names or
  module titles, and S01-08 keeps rosters out of Kafka. Showing "N present, M absent"
  needs an agreed, privacy-reviewed field first.
- **Identifiers are trusted as contract IDs.** `module_id`, `session_id`, `finalization_id`
  and `recipient_id` are opaque IDs issued by CIRRUS services. An event whose IDs break the
  contract `Id` pattern is refused at intake (DLQ, no effect). A contract-valid ID is kept,
  returned in the structured inbox item and forwarded in `notification.requested` as given:
  those are the IDs the contracts carry. Keeping personal or biometric data out of IDs is
  the issuing service's duty; this service cannot detect it, since an encoded value matches
  the pattern too.
- **Display hygiene for the text only.** An ID that mentions a biometric, recognition,
  storage or credential term (face, embedding, crop, landmark, similarity, ETag, object,
  Swift, token...) is left out of the sentence, which falls back to "Attendance for one of
  your sessions was finalized.". This is not a privacy control and changes nothing else. A
  malformed time is left out. It never blocks a delivery.
- **Rendered on read, never stored.** `store.inbox_for` renders the text from the request
  row each time, so the database holds only IDs and times, and a redelivery, restart or
  replay always shows byte-identical content. The first event for a finalization fixes
  its time, like its teacher, session and module; a later event with another time is a
  duplicate (new event ID) or quarantined (same event ID).
- Requests made before S03-15 have no `finalized_at` (the column is added empty), and
  their notifications leave the time out.

The guard is proven, not assumed: [the tests](../../tests/test_notification_content.py)
feed 1.1.0 events carrying recognition fields. Those the consumer profile admits as
metadata (`similarity`, `landmark_count`, `crop_count`, `match_distance`, `object_etag`,
`swift_container`) are ignored; those it refuses (`face_embedding`, `photo_bytes`,
`face_crop`, `similarity_score`, `landmarks`, `object_ref`) go to the DLQ with no effect.
Neither their names nor their values may appear in the database dump, the outbox, the
produced records, the DLQ events or the runner's logs.

## Retries, alerts and the DLQ

S03-05. The runner uses the shared policy in
[scripts/kafka/retry.py](../../scripts/kafka/retry.py): the first delivery plus up to three
retries, about 1 s, 5 s and 25 s apart, each moved by up to ±20 % so consumers that failed
together do not retry together. Clock, sleep and randomness are injectable.

Time budget: a consumer that is retrying does not poll, and Kafka removes one that does not
poll within `max.poll.interval.ms` from its group. One record can run three retried steps
(handling, the DLQ send, recording the letter as sent), each attempt blocking for up to
30 s (the SQLite busy timeout, the producer flush), plus one flush and the commit. The
runner polls the dispatch and delivery groups in turn in one loop, so a consumer's next
poll can wait for a worst-case record in each group. It sets `max.poll.interval.ms` from
that whole pass, every wait at the top of its jitter, with 50 % headroom: 1,594,800 ms for
the default policy and both groups (797,400 ms when it runs one group). A policy whose own
waits can exceed 120 s, or whose worst case needs more than 30 minutes, is refused before
anything is read.

A record that exhausts its retries is not recorded in `dead_letters`, so a replay before the
cause is fixed sends another letter. Its event ID is derived from the group and the source
coordinates, so every such letter for one record has the same ID for a DLQ reader to
deduplicate on; `occurred_at` and `attempt` describe the latest exhaustion.

| Failure | What happens | Offset |
| --- | --- | --- |
| Conflict (see above) | No retry. Quarantined only, no DLQ event | Committed after the transaction |
| Poison: malformed, invalid or unsupported version | No retry: it would fail the same way. One `delivery.failed` to the group's DLQ, recorded in `dead_letters` | Committed after the DLQ confirms |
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

SQLite is the local adapter. The deployed service uses PostgreSQL: see [Deployed start](#deployed-start).

## Run

Needs the contract tools and Kafka client locks (see
[infrastructure/kafka/README.md](../../infrastructure/kafka/README.md#broker-check)).

```sh
python3 -m unittest tests.test_notifications tests.test_notification_content   # offline, fake Kafka
make notifications-check                      # real broker, throwaway
cd services/notifications && python3 -m notifications --bootstrap localhost:9092 --db notifications.db
```

`make notifications-check` starts a throwaway broker from the pinned image, produces the
`attendance.generated` example twice plus five variants (two of them 1.1.0 events with
recognition fields), and runs the service three times: first, after a restart, and
replaying both groups from the beginning. After each run there must be one request
(`sent`), one inbox entry with the expected title and body, one `notification.requested`
record on the broker, and no recognition field or value in the database, the logs, that
record or the DLQ.
Two DLQ records (the invalid event and the face embedding) stay after every run: since
S03-05 the replay does not send them again. The conflict is quarantined only.

`make kafka-reliability-check` (S03-05) adds transient failures and an operator replay
after the cause is fixed; see [tests/integration](../../tests/integration/README.md).

## S03-14 instrumentation

Handlers/runner accept optional Telemetry and the CLI supports synthetic-only
CIRRUS_OBSERVABILITY_ENABLED=true. Existing receipt/outbox/domain transactions and
correlation are preserved; telemetry does not replace the local persistence
adapter or add external delivery. See the
[runbook](../../docs/operations/observability.md).

## Deployed start

Issue #61. The release chart runs:

```sh
python3 -B -m services.notifications.notifications --from-environment
```

It reads three settings, checks them all before it connects to anything, and stops with
`FAIL: ...` if one is missing or unsafe:

| Setting | Must be |
| --- | --- |
| `KAFKA_BOOTSTRAP_SERVERS` | comma-separated `host:port` |
| `CIRRUS_KAFKA_CA_FILE` | a PEM CA bundle, absolute path. Required in this mode, so the service never uses plaintext Kafka. [services/kafka_tls.py](../kafka_tls.py) turns on TLS with certificate and host-name checks |
| `CIRRUS_NOTIFICATIONS_DSN_FILE` | the PostgreSQL DSN of the `notifications_worker` role: an absolute path to one line, in a regular file (no symlink) owned by the service user, mode 0400 or 0600, with one link |

A DSN that does not parse stops the start with a fixed message (`FAIL: the file of
CIRRUS_NOTIFICATIONS_DSN_FILE must hold a PostgreSQL DSN`) and no traceback: psycopg's own
error can quote part of the DSN, a password included.

The DSN file must hold the whole connection: libpq fills any field a DSN leaves out from its
environment variables, `~/.pgpass` and the service file. The start refuses every variable libpq
reads, naming it and never its value. The list is the one Students uses,
[services/libpq_env.py](../libpq_env.py), so a Notifications image must ship `services/` with
it (the entry point already imports `services/kafka_tls.py`). Other `PG*` names, such as the
postgres image's `PGDATA`, `PG_MAJOR` and `PG_VERSION`, mean nothing to libpq and are allowed.
It also refuses a DSN that does not name `host`, `dbname`, `user` and `password` itself, and a
DSN with a `service` or `passfile` key. With the password given, libpq never opens a password
file, and with no service named it never reads a service file
(`tests/test_notifications_main.py` shows both).

After it connects, and before it consumes anything, it refuses:

- a role that is a superuser, can bypass row security, or can create roles or databases;
- any login but `notifications_worker`: both `session_user` and `current_user` must be that
  role, so a session that logged in as another role and switched with `SET ROLE` is refused;
- table and column rights that differ, by more or by fewer, from
  [database/roles/notifications_worker.sql](../../database/roles/notifications_worker.sql)
  (`postgres.RIGHTS`);
- a role that can create objects in the `notifications` schema;
- a database where the schema is not migrated yet. It needs no Keystone setting, because it serves
no HTTP API yet.

PostgreSQL ([postgres.py](notifications/postgres.py)):

- **Schema.** `database/migrations/notifications/001_inbox.sql` has the same tables, keys and
  checks as the SQLite schema. `database/migrate.py apply` runs it after the other migrations.
  The handlers and store run the same SQL on both adapters (`?` placeholders, unqualified
  names, `INSERT ... ON CONFLICT DO NOTHING`). The session's `search_path` is the
  `notifications` schema only.
- **Role.** [database/roles/notifications_worker.sql](../../database/roles/notifications_worker.sql)
  holds only what the service's SQL uses: SELECT and INSERT on receipts, requests, inbox, outbox
  and dead letters; INSERT only on quarantine; UPDATE on `requests.status`,
  `outbox.published_at` and `dead_letters.sent_at` only. It is named `notifications_worker`,
  not `notifications`, because `database/roles.py` refuses a role named like a schema.
- **Writers are serialized** as with SQLite's `BEGIN IMMEDIATE`. Each write transaction first
  takes one transaction-level advisory lock, so two consumers handling the same event still see
  each other's receipt. `lock_timeout` is 30 s, the SQLite busy timeout. A lock timeout, a
  serialization failure or a deadlock (SQLSTATE `55P03`, `40001`, `40P01`) is retried with the
  S03-05 policy.
- **A lost connection is not retried.** The service stops without committing the offset, the
  pod restarts, and the record is read again; the receipt makes that a no-op.

The dependencies are the contract tools, the Kafka client
(`tests/kafka/requirements.lock`) and psycopg ([requirements.lock](requirements.lock), the same
pin as Attendance).

```sh
python3 -m unittest tests.test_notifications_main          # settings and refusals, offline
make test-postgresql   # includes tests/test_postgresql_notifications.py: the offline dispatch,
                       # delivery and runner tests again, on PostgreSQL as notifications_worker
```
