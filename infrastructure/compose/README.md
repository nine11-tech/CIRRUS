# infrastructure/compose

S01-14: a local development stack split into role profiles, so each person starts only
what their work needs. This is a development tool, not the deployment: the real system
runs on Kubernetes on the powerful PC (S03-21).

## Requirements

- Docker Engine **28.0 or newer** with Compose v2. The runner refuses older engines:
  before 28.0, other machines on the same local network could reach ports published on
  `127.0.0.1`, so "loopback only" was not private.
- Bash, Python 3.12+ and `make`.

## Profiles

| Profile | Starts | For | Start | Smoke test |
| --- | --- | --- | --- | --- |
| `data` | PostgreSQL 18.7 | R3 backend and migrations | `make up-data` | `make smoke-data` |
| `events` | Kafka 4.3.2 (KRaft, one broker) | R5 Kafka and notifications, R4 recognition worker | `make up-events` | `make smoke-events` |
| `full` | both | integration rehearsal | `make up-full` | `make smoke-full` |

`make down` stops whatever is running and removes the containers with their anonymous
volumes. The database is kept in a named volume; Kafka data is not kept.

Each checkout gets its own Compose project, `cirrus-<id>`, where `<id>` is derived from the
checkout path. Two clones on one machine therefore never share containers or the database.
`make up-*` prints the project and the database volume name. To delete the database, run
`make down`, then `docker volume rm <that volume>`.

R1 (web) and R2 (OpenStack) have no local container yet. Profiles are added when a
service has code to run (Sprint 2), never as empty placeholders.

## Connecting from your machine

Ports are published on `127.0.0.1` only:

| Service | Address | Override |
| --- | --- | --- |
| PostgreSQL | `127.0.0.1:5432`, user and database `cirrus` | `CIRRUS_POSTGRES_PORT` |
| Kafka | `localhost:9092` | `CIRRUS_KAFKA_PORT` |

`CIRRUS_KAFKA_PORT` changes the published port, the address Kafka gives to clients and
the host check together. Use the same value for `make up-*` and `make check-kafka-host`.
Containers on the stack network use `postgres:5432` and `kafka:19092`.

## Database password

The first `make up-*` generates the password into `.local/compose/dev/postgres-password`
(ignored by Git, directory mode 0700). It is never committed. With `CIRRUS_LOCAL_DIR` set,
it goes to `$CIRRUS_LOCAL_DIR/cirrus-<id>/dev/` instead, so clones that share that
directory still get one password each.
- It is created in one atomic step, so two starts at the same time get the same password.
- `make down` never creates one.
- The runner reads the permissions back. If the directory is not private (0700, owned by
  you) or the file can be written by others, it stops before starting anything. This
  happens on filesystems that ignore Linux permissions, such as a Windows drive under WSL
  (`/mnt/c/...`). Clone the repository inside the Linux filesystem (for example `~/`), or
  set `CIRRUS_LOCAL_DIR` to a directory there.
- If the file is missing but the database volume still exists, `make up-*` stops. A new
  password would not match the database. Restore the file, or delete the volume. If
  Docker cannot say whether the volume exists, it also stops.

## Smoke tests

`make smoke-<profile>` starts a separate throwaway project
(`cirrus-smoke-<id>-<pid>-<random>`) with no host ports and its own password.
- Before starting, it checks that no container, volume or network already uses that name.
  If Docker cannot list them, it does not start.
- It compares the output of the checks in [`smoke/`](smoke/) with the fixtures in
  [`tests/fixtures/compose/`](../../tests/fixtures/compose/). The output contains only
  values that are the same on every fresh stack: no timestamps, IDs or random values.
- A check fails if its command exits non-zero, even when the output matches.
- If a check fails or the profile does not become healthy, it prints the last logs of
  its own project only.
- On exit, including Ctrl-C, it removes that project with its volumes and its password,
  then verifies nothing is left. If removal fails, or Docker cannot list what is left, it fails too: it lists what is left,
  prints the command to remove it, and keeps the password and log for that command.

`make check-kafka-host` (with `make up-events` or `make up-full` running) produces and
consumes one event through `localhost:<CIRRUS_KAFKA_PORT>` from a container on the host
network: the address a program running directly on your machine uses.
- On Linux, including CI, the host network is the real host.
- On Docker Desktop, the host network is Docker's Linux VM. The check passed there with
  default settings on Engine 28.4. If it cannot connect on your setup, enable host
  networking in Docker Desktop settings (Resources, Network).

On a slow host, for example arm64 under emulation, raise the waits:
`CIRRUS_KAFKA_HEALTH_TIMEOUT=120s CIRRUS_WAIT_TIMEOUT=1800 make smoke-full`.

## Memory budget

The development machine has 8 GB. Containers may use at most half (4096 MiB). The other
half is left for the OS, the editor and the browser.
- Every service, including each smoke and host-check container, must declare a positive
  `mem_limit`. A limit of `0` is refused because Docker treats it as unlimited.
- `make up-*` and `make smoke-*` add up the profile's limits plus the largest one-shot
  container, and refuse to start over the budget.
- `make up-*` also counts services an earlier `make up-*` left running in this checkout's
  project (for example PostgreSQL after `make up-data`, then `make up-events`). Run
  `make down` first to switch profiles without keeping them.
- `CIRRUS_PROFILE_BUDGET_MIB` can only lower the budget (1 to 4096).

| Profile | Limits counted |
| --- | --- |
| `data` | 512 MiB PostgreSQL + 384 MiB largest one-shot container = 896 MiB |
| `events` | 1024 MiB Kafka + 384 MiB = 1408 MiB |
| `full` | 512 + 1024 + 384 = 1920 MiB |

## Rules

- Images are pinned by digest and listed in [versions.toml](../versions.toml); `make pins` checks this file.
- No service publishes a port in `compose.yaml`. [`compose.ports.yaml`](compose.ports.yaml) adds loopback-only ports for development.
- Every service sets `no-new-privileges`. Kafka and the one-shot containers also drop all capabilities.
- Synthetic data only. The smoke roster is not R3's P/A rule set.
