#!/usr/bin/env bash
# S01-14: start, stop or smoke-test one Compose role profile.
#
#   profile.sh up <profile>       start the profile for development (ports on 127.0.0.1, data kept)
#   profile.sh down               stop the development stack (database volume kept)
#   profile.sh smoke <profile>    start a throwaway copy, compare its output with the fixtures,
#                                 then remove that copy and only that copy
#   profile.sh check-kafka-host   produce and consume through localhost:<CIRRUS_KAFKA_PORT>
#                                 against the running development stack
#
# Profiles: data, events, full. See infrastructure/compose/README.md.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

DIR=infrastructure/compose
FIXTURES=tests/fixtures/compose
LOCAL="${CIRRUS_LOCAL_DIR:-$ROOT/.local/compose}"
# Containers may use at most half of the 8 GB development machine; the rest is for the OS,
# editor, browser and the developer's own tools. The override may only lower the cap.
MAX_BUDGET_MIB=4096
BUDGET_MIB="${CIRRUS_PROFILE_BUDGET_MIB:-$MAX_BUDGET_MIB}"
# Seconds to wait for the profile to become healthy; raise it for slow (emulated) hosts.
WAIT="${CIRRUS_WAIT_TIMEOUT:-300}"
# Docker Engine 28 stopped other machines on the local network from reaching ports
# published on 127.0.0.1; older engines do not keep loopback ports private.
MIN_DOCKER_MAJOR=28

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

usage() {
  echo "usage: $0 up <data|events|full> | down | smoke <data|events|full> | check-kafka-host" >&2
  exit 2
}

action="${1:-}"
profile="${2:-}"
case "$action" in
  up | smoke)
    case "$profile" in data | events | full) ;; *) usage ;; esac
    [ $# -eq 2 ] || usage ;;
  down | check-kafka-host) [ $# -eq 1 ] || usage ;;
  *) usage ;;
esac

case "$profile" in
  data) checks=(data) ;;
  events) checks=(events) ;;
  full) checks=(data events) ;;
esac

case "$BUDGET_MIB" in
  '' | *[!0-9]*) fail "CIRRUS_PROFILE_BUDGET_MIB must be a whole number of MiB, got '$BUDGET_MIB'" ;;
esac
if [ "$BUDGET_MIB" -lt 1 ] || [ "$BUDGET_MIB" -gt "$MAX_BUDGET_MIB" ]; then
  fail "CIRRUS_PROFILE_BUDGET_MIB must be between 1 and $MAX_BUDGET_MIB, got $BUDGET_MIB"
fi
case "$WAIT" in
  '' | *[!0-9]*) fail "CIRRUS_WAIT_TIMEOUT must be a whole number of seconds, got '$WAIT'" ;;
esac

server="$(docker version --format '{{.Server.Version}}' 2>/dev/null)" \
  || fail "cannot reach the Docker daemon; start Docker and retry"
case "${server%%.*}" in '' | *[!0-9]*) fail "cannot read the Docker Engine version '$server'" ;; esac
if [ "${server%%.*}" -lt "$MIN_DOCKER_MAJOR" ]; then
  fail "Docker Engine $server is too old; $MIN_DOCKER_MAJOR.0 or newer is required to keep 127.0.0.1 ports private"
fi

# One project per checkout, so two clones on one machine never share a stack.
CHECKOUT_ID="$(python3 -c 'import hashlib, sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest()[:8])' "$ROOT")"
DEV_PROJECT="cirrus-$CHECKOUT_ID"

# Everything Compose labels with this project: containers, volumes and networks. Returns
# non-zero if any lookup fails, so callers never mistake "could not list" for "nothing there".
project_resources() {
  local filter="label=com.docker.compose.project=$1" containers volumes networks
  containers="$(docker ps -aq --filter "$filter")" || return 1
  volumes="$(docker volume ls -q --filter "$filter")" || return 1
  networks="$(docker network ls -q --filter "$filter")" || return 1
  printf '%s\n' "$containers" "$volumes" "$networks" | sed '/^$/d'
}

# Create the database password once, atomically: concurrent starts either create the same
# file or find it already there. The file is world-readable so the postgres user inside the
# container can read the bind-mounted secret; its directory must be private (0700).
# Some filesystems ignore chmod (for example a Windows drive under WSL, /mnt/c), so the
# permissions are read back, and the runner stops if the password could not stay private.
ensure_secret() {
  (umask 077 && mkdir -p "$CIRRUS_SECRETS_DIR")
  chmod 700 "$CIRRUS_SECRETS_DIR"
  python3 - "$CIRRUS_SECRETS_DIR/postgres-password" <<'PY'
import os, secrets, stat, sys, tempfile
path = sys.argv[1]
directory = os.path.dirname(path)

def private(target, mask, wanted):
    try:
        info = os.stat(target)
    except OSError as error:
        sys.exit(f"FAIL: cannot read the permissions of {target}: {error.strerror}")
    mode = stat.S_IMODE(info.st_mode)
    if mode & mask or info.st_uid != os.geteuid():
        sys.exit(
            f"FAIL: {target} has mode {mode:04o} (owner uid {info.st_uid}), but must be {wanted} "
            f"and owned by you, so the database password stays private. This filesystem does "
            f"not keep Linux permissions (for example a Windows drive under WSL, /mnt/c). "
            f"Clone the repository inside the Linux filesystem (for example ~/), or set "
            f"CIRRUS_LOCAL_DIR to a directory there.")

private(directory, 0o077, "0700")
if not os.path.lexists(path):
    fd, tmp = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(secrets.token_urlsafe(32) + '\n')
        os.chmod(tmp, 0o644)
        os.link(tmp, path)
    except FileExistsError:
        pass
    finally:
        os.unlink(tmp)
private(path, 0o022, "0644 or stricter")
PY
}

# Sum the memory limits of the services that will be running (the profile's, plus any
# already running in this project from an earlier `up`) and the largest smoke container
# (the smoke checks run one at a time). Every service must declare a positive limit.
# Arguments: names of services already running.
check_budget() {
  "${compose[@]}" --profile full --profile smoke config --format json \
    | python3 -c '
import json, re, sys
budget = int(sys.argv[1]) * 2**20
profile, running = sys.argv[2], set(sys.argv[3:])
units = {"": 1, "b": 1, "k": 2**10, "m": 2**20, "g": 2**30}
services, smokes, extra = 0, [0], []
for name, service in sorted(json.load(sys.stdin)["services"].items()):
    match = re.fullmatch(r"([0-9]+)([bkmg]?)", str(service.get("mem_limit", "")).lower())
    if not match:
        sys.exit(f"FAIL: service {name} has no valid memory limit")
    size = int(match[1]) * units[match[2]]
    if size <= 0:
        sys.exit(f"FAIL: service {name} has memory limit 0, which Docker treats as unlimited")
    if name.startswith("smoke-"):
        smokes.append(size)
    elif profile in service.get("profiles", []):
        services += size
    elif name in running:
        services += size
        extra.append(name)
total = services + max(smokes)
names = ", ".join(extra)
also = f" (includes already running: {names}; make down to stop them)" if extra else ""
print(f"memory limit: {total // 2**20} MiB of {budget // 2**20} MiB budget{also}")
if total > budget:
    sys.exit(f"FAIL: profile needs {total // 2**20} MiB, over the {budget // 2**20} MiB budget")
' "$BUDGET_MIB" "$profile" "$@"
}

# Run one smoke service and compare its output with the fixture.
run_check() {
  local service="$1" fixture="$2" output="$3"
  local rc=0
  # Checked explicitly: when the caller uses `run_check ... || status=1`, bash ignores
  # `set -e` inside this function, and output that matches would otherwise hide a failure.
  "${compose[@]}" run --rm --no-deps -T "$service" > "$output" || rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "FAIL: $service exited with status $rc; output not compared" >&2
    return 1
  fi
  if diff -u "$fixture" "$output"; then
    echo "PASS: $service output matches $fixture"
  else
    echo "FAIL: $service output differs from $fixture" >&2
    return 1
  fi
}

case "$action" in
  up | down | check-kafka-host)
    # The default directory is inside this checkout. A shared CIRRUS_LOCAL_DIR gets one
    # directory per checkout, so two clones never use the same password file.
    if [ -n "${CIRRUS_LOCAL_DIR:-}" ]; then
      export CIRRUS_SECRETS_DIR="$LOCAL/$DEV_PROJECT/dev"
    else
      export CIRRUS_SECRETS_DIR="$LOCAL/dev"
    fi
    compose=(docker compose -p "$DEV_PROJECT" -f "$DIR/compose.yaml" -f "$DIR/compose.ports.yaml")
    volume="${DEV_PROJECT}_postgres-data"

    if [ "$action" = down ]; then
      # Remove the containers with their anonymous volumes (the Kafka image declares some),
      # then the network. The named database volume is kept. No password is created here.
      "${compose[@]}" --profile full --profile smoke rm --stop --force --volumes
      "${compose[@]}" --profile full --profile smoke down --remove-orphans
      exit 0
    fi

    if [ "$action" = check-kafka-host ]; then
      [ -n "$("${compose[@]}" --profile events --profile full ps -q --status running kafka)" ] \
        || fail "Kafka is not running in $DEV_PROJECT; run make up-events (or make up-full) first"
      out="$(mktemp -d)"
      trap 'rm -rf "$out"' EXIT
      run_check smoke-kafka-host "$FIXTURES/kafka-host.expected" "$out/kafka-host.out"
      exit 0
    fi

    # A new password must never be paired with an existing database: it would not match.
    # "No such volume" is the only answer that allows creating one; any other error stops.
    if [ ! -s "$CIRRUS_SECRETS_DIR/postgres-password" ]; then
      if inspect="$(docker volume inspect "$volume" 2>&1 >/dev/null)"; then
        hint="Restore the file"
        if [ -n "${CIRRUS_LOCAL_DIR:-}" ] && [ -s "$LOCAL/dev/postgres-password" ]; then
          hint="If the older shared file $LOCAL/dev/postgres-password belongs to this checkout, copy it there"
        fi
        fail "volume $volume exists but $CIRRUS_SECRETS_DIR/postgres-password is missing. $hint, or delete the database with: docker volume rm $volume"
      fi
      case "$inspect" in
        *'no such volume'*) ;;
        *) fail "cannot check whether volume $volume exists: $inspect" ;;
      esac
    fi
    running="$("${compose[@]}" --profile full ps --services --status running)" \
      || fail "cannot list the running services of $DEV_PROJECT"
    ensure_secret
    # shellcheck disable=SC2086 # one service name per word
    check_budget $running
    "${compose[@]}" --profile "$profile" up --detach --wait --wait-timeout "$WAIT"
    "${compose[@]}" --profile "$profile" ps
    echo "project: $DEV_PROJECT (database volume: $volume)"
    ;;

  smoke)
    # A throwaway project: never reuse or remove a stack this script did not create.
    project="cirrus-smoke-$CHECKOUT_ID-$$-$RANDOM"
    existing="$(project_resources "$project")" \
      || fail "cannot list Docker containers, volumes or networks; not starting $project"
    if [ -n "$existing" ]; then
      fail "project $project already has containers, volumes or networks; refusing to touch it"
    fi
    (umask 077 && mkdir -p "$LOCAL")
    CIRRUS_SECRETS_DIR="$(mktemp -d "$LOCAL/smoke.XXXXXX")"
    export CIRRUS_SECRETS_DIR
    compose=(docker compose -p "$project" -f "$DIR/compose.yaml")
    out="$(mktemp -d)"

    cleanup() {
      local status=$?
      trap - EXIT INT TERM
      local failed=0 left
      "${compose[@]}" --profile full --profile smoke down --volumes --remove-orphans \
        > "$out/cleanup.log" 2>&1 || failed=1
      # Removal counts as done only if a successful lookup finds nothing left.
      if ! left="$(project_resources "$project" 2>> "$out/cleanup.log")"; then
        failed=1
        left="(unknown: listing Docker containers, volumes or networks failed)"
      fi
      if [ "$failed" -eq 1 ] || [ -n "$left" ]; then
        cat "$out/cleanup.log" >&2
        echo "FAIL: could not remove smoke project $project, or could not confirm it. Left in place:" >&2
        printf '%s\n' "${left:-(none listed)}" | sed 's/^/  /' >&2
        echo "Remove it with: CIRRUS_SECRETS_DIR=$CIRRUS_SECRETS_DIR ${compose[*]} --profile full --profile smoke down --volumes" >&2
        echo "(password kept in $CIRRUS_SECRETS_DIR, log in $out/cleanup.log)" >&2
        exit 1
      fi
      rm -rf "$CIRRUS_SECRETS_DIR" "$out"
      exit "$status"
    }
    trap cleanup EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM

    ensure_secret
    check_budget
    if ! "${compose[@]}" --profile "$profile" up --detach --wait --wait-timeout "$WAIT"; then
      echo "FAIL: profile $profile did not become healthy; last logs of $project:" >&2
      "${compose[@]}" --profile "$profile" logs --no-color --tail 50 >&2 || true
      exit 1
    fi

    status=0
    for check in "${checks[@]}"; do
      run_check "smoke-$check" "$FIXTURES/$check.expected" "$out/$check.out" || status=1
    done
    if [ "$status" -ne 0 ]; then
      echo "last logs of $project:" >&2
      "${compose[@]}" --profile "$profile" logs --no-color --tail 50 >&2 || true
    fi
    echo "memory in use:"
    ids="$("${compose[@]}" ps -q)"
    # shellcheck disable=SC2086 # one container ID per word
    docker stats --no-stream --format '  {{.Name}} {{.MemUsage}}' $ids
    # Evidence only, not part of the fixture: the CPU architecture the containers ran on.
    for id in $ids; do
      echo "  machine: $(docker exec "$id" uname -m)"
    done
    exit "$status"
    ;;
esac
