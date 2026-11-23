# infrastructure/compose

S01-14: a local development stack split into role profiles, so each person starts only
what their work needs. This is a development tool, not the deployment: the real system
runs on Kubernetes on the powerful PC (S03-21).

Requires Docker Engine with Compose v2, Bash, Python 3.12+ and `make`.

## Profiles

| Profile | Starts | For | Start | Smoke test |
| --- | --- | --- | --- | --- |
| `data` | PostgreSQL 18.7 | R3 backend and migrations | `make up-data` | `make smoke-data` |
| `events` | Kafka 4.3.2 (KRaft, one broker) | R5 Kafka and notifications, R4 recognition worker | `make up-events` | `make smoke-events` |
| `full` | both | integration rehearsal | `make up-full` | `make smoke-full` |

`make down` stops whatever is running. Database data is kept in the `cirrus_postgres-data`
volume; Kafka data is not kept. To also delete the database data, run
`docker volume rm cirrus_postgres-data` after `make down`.

R1 (web) and R2 (OpenStack) have no local container yet. Profiles are added when a
service has code to run (Sprint 2), never as empty placeholders.

## Connecting from your machine

Ports are published on `127.0.0.1` only:

| Service | Address | Override |
| --- | --- | --- |
| PostgreSQL | `127.0.0.1:5432`, user and database `cirrus` | `CIRRUS_POSTGRES_PORT` |
| Kafka | `localhost:9092` | `CIRRUS_KAFKA_PORT` |

Containers on the stack network use `postgres:5432` and `kafka:19092`.

The database password is generated on first `make up-*` into
`.local/compose/dev/postgres-password` (ignored by Git). It is never committed.

## Smoke tests

`make smoke-<profile>` starts a separate throwaway stack (`cirrus-smoke-<pid>-<random>`)
with no host ports and its own password. It compares the output of the smoke checks in
[`smoke/`](smoke/) with the fixtures in
[`tests/fixtures/compose/`](../../tests/fixtures/compose/). Then it removes that stack,
its volumes and its password, and nothing else. The output contains only values that are
the same on every fresh stack: no timestamps, IDs or random values.

`make check-kafka-host` (with `make up-events` running) produces and consumes one event
through `localhost:9092` from a container on the host network. CI runs it after the smoke
tests.

On a slow host, for example arm64 under emulation, raise the waits:
`CIRRUS_KAFKA_HEALTH_TIMEOUT=120s CIRRUS_WAIT_TIMEOUT=1800 make smoke-full`.

## Memory budget

The development machine has 8 GB. Containers may use at most half (4096 MiB). The other
half is left for the OS, the editor and the browser. Every service must declare
`mem_limit`. `make up-*` and `make smoke-*` add up the limits and refuse to start a
profile over the budget. `CIRRUS_PROFILE_BUDGET_MIB` changes the budget.

| Profile | Limits counted |
| --- | --- |
| `data` | 512 MiB PostgreSQL + 384 MiB largest smoke container = 896 MiB |
| `events` | 1024 MiB Kafka + 384 MiB = 1408 MiB |
| `full` | 512 + 1024 + 384 = 1920 MiB |

## Rules

- Images are pinned by digest and listed in [versions.toml](../versions.toml); `make pins` checks this file.
- No service publishes a port in `compose.yaml`. [`compose.ports.yaml`](compose.ports.yaml) adds loopback-only ports for development.
- Every service sets `no-new-privileges`; Kafka and the smoke containers also drop all capabilities.
- Synthetic data only. The smoke roster is not R3's P/A rule set.
