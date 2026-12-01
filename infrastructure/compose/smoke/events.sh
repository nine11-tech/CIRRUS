#!/bin/sh
# S01-14 events smoke: create a topic, produce three keyed synthetic events and read them
# back in order. Prints only values that are the same on every fresh stack.
set -eu
BIN=/opt/kafka/bin
SERVER=kafka:19092
TOPIC=cirrus.smoke.v1

echo "profile=events"
"$BIN/kafka-topics.sh" --bootstrap-server "$SERVER" --create --topic "$TOPIC" \
  --partitions 1 --replication-factor 1 >/dev/null
partitions="$("$BIN/kafka-topics.sh" --bootstrap-server "$SERVER" --describe --topic "$TOPIC" \
  | grep -c 'Partition: ')"
echo "topic=$TOPIC partitions=$partitions"

printf '%s\n' \
  'corr-0001|{"schema_version":"1.0.0","type":"smoke","seq":1}' \
  'corr-0002|{"schema_version":"1.0.0","type":"smoke","seq":2}' \
  'corr-0003|{"schema_version":"1.0.0","type":"smoke","seq":3}' \
  | "$BIN/kafka-console-producer.sh" --bootstrap-server "$SERVER" --topic "$TOPIC" \
      --reader-property parse.key=true --reader-property key.separator='|' >/dev/null

"$BIN/kafka-console-consumer.sh" --bootstrap-server "$SERVER" --topic "$TOPIC" \
  --from-beginning --max-messages 3 --timeout-ms 30000 \
  --formatter-property print.key=true --formatter-property key.separator='|' 2>/dev/null
echo "status=ok"
