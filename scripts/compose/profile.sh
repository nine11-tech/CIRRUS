#!/usr/bin/env bash
# S01-14: start, stop or smoke-test one Compose role profile.
#
#   profile.sh up <profile>     start the profile for development (ports on 127.0.0.1, data kept)
#   profile.sh down             stop the development stack (volumes kept)
#   profile.sh smoke <profile>  start a throwaway copy, compare its output with the fixture,
#                               then remove that copy and only that copy
#
# Profiles: data, events, full. See infrastructure/compose/README.md.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

DIR=infrastructure/compose
FIXTURES=tests/fixtures/compose
LOCAL="${CIRRUS_LOCAL_DIR:-$ROOT/.local/compose}"
# Containers may use at most half of the 8 GB development machine; the rest is for the
# OS, editor, browser and the developer's own tools.
BUDGET_MIB="${CIRRUS_PROFILE_BUDGET_MIB:-4096}"
# Seconds to wait for the profile to become healthy; raise it for slow (emulated) hosts.
WAIT="${CIRRUS_WAIT_TIMEOUT:-300}"

usage() {
  echo "usage: $0 up <data|events|full> | down | smoke <data|events|full>" >&2
  exit 2
}

action="${1:-}"
profile="${2:-}"
case "$action" in
  up | smoke)
    case "$profile" in data | events | full) ;; *) usage ;; esac
    [ $# -eq 2 ] || usage ;;
  down) [ $# -eq 1 ] || usage ;;
  *) usage ;;
esac

case "$profile" in
  data) checks=(data) ;;
  events) checks=(events) ;;
  full) checks=(data events) ;;
esac

# Each stack gets its own generated database password. The directory is private to the
# developer; the file is world-readable so the postgres user inside the container can read
# the bind-mounted secret.
ensure_secret() {
  (umask 077 && mkdir -p "$CIRRUS_SECRETS_DIR")
  chmod 700 "$CIRRUS_SECRETS_DIR"
  if [ ! -s "$CIRRUS_SECRETS_DIR/postgres-password" ]; then
    (umask 022 && python3 -c 'import secrets; print(secrets.token_urlsafe(32))' \
      > "$CIRRUS_SECRETS_DIR/postgres-password")
  fi
}

# Sum the memory limits of the profile's services plus the largest smoke container (the
# smoke checks run one at a time). Every service must declare a limit.
check_budget() {
  "${compose[@]}" --profile "$profile" --profile smoke config --format json \
    | python3 -c '
import json, re, sys
budget = int(sys.argv[1]) * 2**20
units = {"": 1, "b": 1, "k": 2**10, "m": 2**20, "g": 2**30}
services, smokes = 0, [0]
for name, service in sorted(json.load(sys.stdin)["services"].items()):
    match = re.fullmatch(r"([0-9]+)([bkmg]?)", str(service.get("mem_limit", "")).lower())
    if not match:
        sys.exit(f"FAIL: service {name} has no memory limit")
    size = int(match[1]) * units[match[2]]
    if name.startswith("smoke-"):
        smokes.append(size)
    else:
        services += size
total = services + max(smokes)
print(f"memory limit: {total // 2**20} MiB of {budget // 2**20} MiB budget")
if total > budget:
    sys.exit(f"FAIL: profile needs {total // 2**20} MiB, over the {budget // 2**20} MiB budget")
' "$BUDGET_MIB"
}

case "$action" in
  up | down)
    export CIRRUS_SECRETS_DIR="$LOCAL/dev"
    compose=(docker compose -p cirrus -f "$DIR/compose.yaml" -f "$DIR/compose.ports.yaml")
    ensure_secret
    if [ "$action" = down ]; then
      # Stops every profile; named volumes (database data) are kept.
      "${compose[@]}" --profile full --profile smoke down --remove-orphans
      exit 0
    fi
    check_budget
    "${compose[@]}" --profile "$profile" up --detach --wait --wait-timeout "$WAIT"
    "${compose[@]}" --profile "$profile" ps
    ;;

  smoke)
    # A throwaway project: never reuse or remove a stack this script did not create.
    project="cirrus-smoke-$$-$RANDOM"
    if [ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$project")" ]; then
      echo "FAIL: project $project already exists; refusing to touch it" >&2
      exit 1
    fi
    export CIRRUS_SECRETS_DIR="$LOCAL/$project"
    if [ -e "$CIRRUS_SECRETS_DIR" ]; then
      echo "FAIL: $CIRRUS_SECRETS_DIR already exists; refusing to touch it" >&2
      exit 1
    fi
    compose=(docker compose -p "$project" -f "$DIR/compose.yaml")
    out="$(mktemp -d)"
    cleanup() {
      "${compose[@]}" --profile full --profile smoke down --volumes --remove-orphans >/dev/null 2>&1 || true
      rm -rf "$CIRRUS_SECRETS_DIR" "$out"
    }
    trap cleanup EXIT
    ensure_secret
    check_budget
    "${compose[@]}" --profile "$profile" up --detach --wait --wait-timeout "$WAIT"

    status=0
    for check in "${checks[@]}"; do
      "${compose[@]}" run --rm --no-deps -T "smoke-$check" > "$out/$check.out"
      if diff -u "$FIXTURES/$check.expected" "$out/$check.out"; then
        echo "PASS: $check smoke output matches $FIXTURES/$check.expected"
      else
        echo "FAIL: $check smoke output differs from $FIXTURES/$check.expected" >&2
        status=1
      fi
    done
    echo "memory in use:"
    docker stats --no-stream --format '  {{.Name}} {{.MemUsage}}' $("${compose[@]}" ps -q)
    # Evidence only, not part of the fixture: the CPU architecture the containers ran on.
    for id in $("${compose[@]}" ps -q); do
      echo "  machine: $(docker exec "$id" uname -m)"
    done
    exit "$status"
    ;;
esac
