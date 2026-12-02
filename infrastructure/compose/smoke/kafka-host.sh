#!/bin/sh
# S01-14 host-listener check: produce and consume one event through $SERVER
# (localhost:<CIRRUS_KAFKA_PORT>) from the host network. Prints only stable values.
set -eu
BIN=/opt/kafka/bin
# A new random topic per run, so a topic left by an interrupted run never changes the output.
# (The process ID is no help: each run is a new container, where it is always the same.)
TOPIC="cirrus.host-check.$(tr -d - < /proc/sys/kernel/random/uuid)"

echo "check=kafka-host"
"$BIN/kafka-topics.sh" --bootstrap-server "$SERVER" --create --topic "$TOPIC" \
  --partitions 1 --replication-factor 1 >/dev/null
trap '"$BIN/kafka-topics.sh" --bootstrap-server "$SERVER" --delete --topic "$TOPIC" >/dev/null 2>&1 || true' EXIT

printf '%s\n' 'host-0001|{"schema_version":"1.0.0","type":"host-check","seq":1}' \
  | "$BIN/kafka-console-producer.sh" --bootstrap-server "$SERVER" --topic "$TOPIC" \
      --reader-property parse.key=true --reader-property key.separator='|' >/dev/null

"$BIN/kafka-console-consumer.sh" --bootstrap-server "$SERVER" --topic "$TOPIC" \
  --from-beginning --max-messages 1 --timeout-ms 30000 \
  --formatter-property print.key=true --formatter-property key.separator='|' 2>/dev/null
echo "status=ok"
