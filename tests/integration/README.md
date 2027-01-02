# tests/integration

S01-09 PostgreSQL tests live in [test_postgresql_schema.py](../test_postgresql_schema.py)
and run with `make test-postgresql` using an exclusively owned temporary cluster.
See the [runbook](../../docs/operations/postgresql.md) for prerequisites and actual
validation limits. No existing database is used.

S02-14 storage -> Kafka -> recognition contract test:
[storage_kafka_ai.py](storage_kafka_ai.py), offline tests in
[test_storage_kafka_ai.py](../test_storage_kafka_ai.py) and `make storage-kafka-ai-check`
against a throwaway broker. It uses test stand-ins for the upload path, storage and the
recognition worker; see the [evidence](../../docs/evidence/sprint-2/S02-14.md).

S03-05 Kafka reliability check: [kafka_reliability.py](kafka_reliability.py), offline tests
in [test_kafka_reliability.py](../test_kafka_reliability.py) and `make kafka-reliability-check`
against a throwaway broker. It replays duplicates, poison records and transient failures
through both notifications groups and the S02-12 recognition worker (the real code), and
checks that nothing is applied twice and that, without crashes, each poison record reaches
its DLQ once, with its trace. DLQ delivery is at least once with a stable event ID; the
crash case is covered by tests/test_notifications.py. See the [evidence](../../docs/evidence/sprint-3/S03-05.md).

Attendance recognition consumer regression: run `make attendance-recognition-check` on
Linux with PostgreSQL server tools and Docker. It starts its own pinned Kafka broker and
private PostgreSQL cluster and uses synthetic Keystone and recognition fixtures. It does
not connect to a deployed environment.

S04-03 failure injection: [failure_injection.py](failure_injection.py), offline tests in
[test_failure_injection.py](../test_failure_injection.py) and `make failure-injection-check`
(needs Docker: it pauses and restarts its throwaway broker). Kafka broker down or restarted
while a consumer is processing, the notifications consumer SIGKILLed at three points, a
simulated recognition worker crash, and Swift reads failing through a stub (timeouts, 503,
a deleted object, wrong bytes). Each case records retries, DLQ records with their trace,
alerts and the end state. See the [evidence](../../docs/evidence/sprint-4/S04-03.md).

S02-19 checkpoint 1 runner: [checkpoint1.py](checkpoint1.py), offline tests in
[test_checkpoint1.py](../test_checkpoint1.py) and `make checkpoint1`. It starts a throwaway
broker, launches the configured uploader and worker as separate processes, uploads one
synthetic photo and checks storage, the reference store, both events and the committed
offsets, then cleans up. `make checkpoint1-swift` runs it against the pinned Swift container
([checkpoint1_swift.py](checkpoint1_swift.py)). Until the real endpoint, Swift adapter and
worker entry point exist, it runs with the TEST STAND-INS in
[checkpoint1_standins.py](checkpoint1_standins.py); that
record is labelled as a rehearsal and is not S02-19 evidence. See the
[runbook](../../docs/operations/checkpoint1.md).

Real service, Swift and deployment integration remain future work.
