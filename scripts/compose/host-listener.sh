#!/usr/bin/env bash
# S01-14: check Kafka's host listener (localhost:9092), the address programs running
# directly on the developer machine use. Needs `make up-events` (or up-full) running.
#
# The client runs in a container on the host network, so its "localhost" is the host's.
# On Linux (CI) that is the real host. On Docker Desktop it is Docker's VM and needs
# host networking enabled in Docker Desktop settings.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

KAFKA="$(python3 -c 'import tomllib; print(tomllib.load(open("infrastructure/versions.toml", "rb"))["images"]["kafka"]["target"])')"
SERVER="localhost:${CIRRUS_KAFKA_PORT:-9092}"
TOPIC="cirrus.host-check.$$-$RANDOM"
MESSAGE='host-0001|{"schema_version":"1.0.0","type":"host-check","seq":1}'

received="$(docker run --rm --network host -e KAFKA_HEAP_OPTS=-Xmx128m \
  -e SERVER="$SERVER" -e TOPIC="$TOPIC" -e MESSAGE="$MESSAGE" \
  --entrypoint sh "$KAFKA" -c '
set -eu
BIN=/opt/kafka/bin
"$BIN/kafka-topics.sh" --bootstrap-server "$SERVER" --create --topic "$TOPIC" \
  --partitions 1 --replication-factor 1 >/dev/null
trap "\"$BIN/kafka-topics.sh\" --bootstrap-server \"$SERVER\" --delete --topic \"$TOPIC\" >/dev/null 2>&1 || true" EXIT
printf "%s\n" "$MESSAGE" | "$BIN/kafka-console-producer.sh" --bootstrap-server "$SERVER" \
  --topic "$TOPIC" --reader-property parse.key=true --reader-property key.separator="|" >/dev/null
"$BIN/kafka-console-consumer.sh" --bootstrap-server "$SERVER" --topic "$TOPIC" \
  --from-beginning --max-messages 1 --timeout-ms 30000 \
  --formatter-property print.key=true --formatter-property key.separator="|" 2>/dev/null
')"

if [ "$received" != "$MESSAGE" ]; then
  echo "FAIL: sent '$MESSAGE' through $SERVER, received '$received'" >&2
  exit 1
fi
echo "PASS: produced and consumed one event through the host listener $SERVER"
