# tests/integration

S01-09 PostgreSQL tests live in [test_postgresql_schema.py](../test_postgresql_schema.py)
and run with `make test-postgresql` using an exclusively owned temporary cluster.
See the [runbook](../../docs/operations/postgresql.md) for prerequisites and actual
validation limits. No existing database is used.

Service/Swift/Kafka integration and deployment remain future work.
