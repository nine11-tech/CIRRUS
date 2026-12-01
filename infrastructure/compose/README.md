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

Run one `make up-*` or `make check-kafka-host` at a time per checkout. A second one started
at the same moment waits for the first to finish, so the memory budget always sees what is
already running, and at most one host-check client runs. The lock is
`/tmp/cirrus-compose-<uid>/cirrus-<id>.up.lock`, the same whatever `CIRRUS_LOCAL_DIR` or
`TMPDIR` is set to. If the lock stays held for 5 seconds by something that is not a running
start (for example a handle on the lock file passed down to `make`), the start stops with an
error instead of waiting forever. Whatever the lock file says, a start waits at most
`CIRRUS_LOCK_TIMEOUT` seconds (default: `CIRRUS_WAIT_TIMEOUT` plus 300), then stops before
Docker; retry once the other start has finished.

`CIRRUS_LOCAL_DIR`, if set, must be an absolute path; a relative one is refused before
anything starts.

## Moving from the first version

The first version of this tool (commit `a178f68`) used one project, `cirrus`, for every
checkout. If you ran it, you may have a database volume `cirrus_postgres-data` that the
per-checkout project does not use. `make up-data` and `make up-full` stop instead of
starting an empty database next to it, and every `make up-*` stops while the old stack
is still running. To keep the old data, from the checkout that ran the first version:

1. Stop both stacks. This keeps all volumes.
   ```sh
   docker compose -p cirrus down
   make down
   ```
2. Load this checkout's names and paths (they follow `CIRRUS_LOCAL_DIR` if you set it), and
   check that this checkout has no database yet. The copy below only ever goes into a new,
   empty volume; it never replaces an existing database.
   ```sh
   info="$(bash scripts/compose/profile.sh info)" && eval "$info"
   echo "$volume exists: $volume_exists"   # must say "no"; if "yes", stop here
   ```
3. Check that the old database belongs to this checkout. The first version kept its password
   in `$legacy_password`. This logs in with it through the container's network address. The
   image trusts `127.0.0.1` without a password, so a loopback login would prove nothing.
   The password goes in on standard input, never as a command argument. The wait for the
   database stops 60 seconds after it starts; each probe may take at most 2 more seconds:
   ```sh
   image=postgres:18.7-trixie@sha256:eb63372c1e05c755f55fa30cbd07aecc443676fc6c0fa90b9002d01537841e1a
   legacy=failed
   if probe=$(docker run -d -v cirrus_postgres-data:/var/lib/postgresql "$image"); then
     deadline=$(($(date +%s) + 60))
     while [ "$(date +%s)" -lt "$deadline" ]; do
       if docker exec "$probe" pg_isready -q -t 2 -h 127.0.0.1; then legacy=ready; break; fi
       sleep 1
     done
     if [ "$legacy" = ready ] &&
       ip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$probe") && [ -n "$ip" ]; then
       docker exec -i "$probe" sh -c 'PGPASSWORD="$(cat)" psql -h "$1" -U cirrus -d cirrus -c "select 1"' \
         sh "$ip" < "$legacy_password" && legacy=ok
     fi
     docker stop "$probe" && docker rm -v "$probe" || legacy=failed
   fi
   echo "old database check: $legacy"   # must say "ok"
   ```
   If it does not say `ok`, step 4 refuses to run. `password authentication failed` means
   the volume came from another checkout: move it from that one instead.
4. Create this checkout's empty volume and copy the old data into it. This runs only if
   step 3 said `ok` and step 2 found no volume, and the copy refuses to run if the volume
   is not empty. The old volume is only read, and is not changed. With `CIRRUS_LOCAL_DIR`
   set, the password file also moves to this checkout's directory.
   ```sh
   if [ "$legacy" = ok ] && [ "$volume_exists" = no ]; then
     docker volume create --label com.docker.compose.project="$project" \
       --label com.docker.compose.volume=postgres-data "$volume" &&
     docker run --rm -v cirrus_postgres-data:/from:ro -v "$volume":/to "$image" \
       sh -c '[ -z "$(ls -A /to)" ] || { echo "/to is not empty; nothing copied" >&2; exit 1; }; cp -a /from/. /to/' &&
     if [ ! -e "$secrets_dir/postgres-password" ]; then
       mkdir -p "$secrets_dir" && chmod 700 "$secrets_dir" && cp -p "$legacy_password" "$secrets_dir/"
     fi
   else
     echo "not copied: step 3 must say ok and step 2 no"
   fi
   ```
5. Start it with `make up-data` and check your data, logging in from another container
   (as the services will), so the password is checked too:
   ```sh
   make up-data
   CIRRUS_SECRETS_DIR="$secrets_dir" \
     docker compose -p "$project" -f infrastructure/compose/compose.yaml run --rm --no-deps \
       --entrypoint sh smoke-data -c 'PGPASSWORD="$(cat /run/secrets/postgres-password)" psql -h postgres -U cirrus -d cirrus -c "\\dt"'
   ```
6. Only then remove the old volume: `docker volume rm cirrus_postgres-data`.

If you do not need the old data, either remove the old volume, or keep it and start with
`CIRRUS_LEGACY_VOLUME=keep make up-<profile>`, which leaves it untouched.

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
- The file must hold exactly one line, without surrounding spaces or control characters
  (such as NUL). An empty or malformed file stops `make up-*` and nothing is modified.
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
- The removal steps are written to `RECOVERY` in the smoke project's password directory
  before anything starts, so they survive even a second Ctrl-C during cleanup.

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
- `make up-*` also counts services an earlier `make up-*` left running, paused or restarting
  in this checkout's project (for example PostgreSQL after `make up-data`, then
  `make up-events`): a paused container keeps its memory. Run `make down` first to switch
  profiles without keeping them.
- The one-shot allowance covers one host-check client: parallel `make check-kafka-host`
  runs wait for each other, and each uses its own random topic.
- `CIRRUS_PROFILE_BUDGET_MIB` can only lower the budget (a whole number from 1 to 4096).
  `CIRRUS_WAIT_TIMEOUT` and `CIRRUS_LOCK_TIMEOUT` are whole numbers of seconds from 1 to
  86400. Leading zeros are decimal (for example, `08` means eight seconds). Other values, including a variable set to an empty string, stop the runner before
  it calls Docker.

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
