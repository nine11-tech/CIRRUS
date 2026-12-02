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

Real service, Swift and deployment integration remain future work.
