#!/usr/bin/env bash
# S03-13 optional live check: the real ScaledObject on k3s with KEDA and a Kafka broker.
#
#   scripts/kubernetes/keda_live_check.sh [EVIDENCE_JSON]
#
# Starts one throwaway privileged k3s container (pinned by digest), installs the pinned KEDA
# release manifest with its images rewritten to digests, runs one Kafka broker and a stand-in
# recognition Deployment (a sleeping pod: lag is driven by hand, not consumed), applies
# infrastructure/kubernetes/autoscaling/recognition-scaledobject.yaml and its TriggerAuthentication
# unchanged, then:
#   1. lag 9 (under lagThreshold 10)   -> stays at minReplicaCount for 60 s
#   2. lag 120 (a class burst)         -> scales up, never above maxReplicaCount
#   3. offsets committed to the end    -> back to minReplicaCount after the scale-down window
# Every 5 s it records the Deployment's replicas and the HPA's metric to EVIDENCE_JSON
# (default .local/s03-13/live.json). Needs Docker with about 2 GiB free and network access to
# pull images; takes about 8 minutes. Removes only the container it created.
# The broker takes TLS only on the address KEDA reads (S03-17, as the chart's broker does), from
# a throwaway CA made by scripts/tls/make-test-ca.sh; the Kafka CLI tools run inside the broker
# pod over a plaintext listener bound to its loopback.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
OUT="${1:-.local/s03-13/live.json}"
NAME="cirrus-s0313-live-$$"
WORK="$(mktemp -d)"
NS=cirrus
SO=infrastructure/kubernetes/autoscaling/recognition-scaledobject.yaml
TA=infrastructure/kubernetes/autoscaling/recognition-kafka-triggerauthentication.yaml
BOOTSTRAP="kafka.$NS.svc.cluster.local:19092"   # the KEDA operator resolves it from its own namespace

fail() { echo "FAIL: $*" >&2; exit 1; }
cleanup() {
  docker rm -f -v "$NAME" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT

pin() {
  python3 -c 'import sys, tomllib; m = tomllib.load(open(sys.argv[1], "rb")); print(m[sys.argv[2]][sys.argv[3]]["target"])' \
    infrastructure/versions.toml "$1" "$2"
}
setting() {   # setting KEY: a value of the ScaledObject, so the checks follow the manifest
  python3 -c 'import json, sys; s = json.load(open(sys.argv[1]))["spec"]
t = s["triggers"][0]["metadata"]; b = s["advanced"]["horizontalPodAutoscalerConfig"]["behavior"]
print({"min": s["minReplicaCount"], "max": s["maxReplicaCount"], "threshold": t["lagThreshold"],
       "topic": t["topic"], "group": t["consumerGroup"], "env": t["bootstrapServersFromEnv"],
       "window": b["scaleDown"]["stabilizationWindowSeconds"],
       "period": b["scaleDown"]["policies"][0]["periodSeconds"]}[sys.argv[2]])' "$SO" "$1"
}
KEDA_VERSION="$(pin kubernetes keda | sed 's/^v//')"
KEDA_SHA256=a84d4e6a53df3ad88f6a69e3288b6cbbd699746f9deaea8c7237cbc345061d58
MIN="$(setting min)"; MAX="$(setting max)"; THRESHOLD="$(setting threshold)"
TOPIC="$(setting topic)"; GROUP="$(setting group)"; ENV_NAME="$(setting env)"
WINDOW="$(setting window)"; PERIOD="$(setting period)"
PARTITIONS="$(python3 -c 'import json, sys; print(next(t["partitions"] for t in json.load(open(sys.argv[1]))["topics"] if t["name"] == sys.argv[2]))' infrastructure/kafka/topics.json "$TOPIC")"
KAFKA_IMAGE="$(pin images kafka)"
STUB_IMAGE="$(pin images python)"
CA_CONFIGMAP="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["spec"]["configMapTargetRef"][0]["name"])' "$TA")"
LOCAL=localhost:19093   # plaintext, the broker pod's loopback only

echo "== throwaway CA for $BOOTSTRAP"
mkdir "$WORK/pki"
docker run --rm --name "$NAME-ca" -v "$ROOT/scripts/tls":/s:ro -v "$WORK/pki":/out "$(pin images postgres)" \
  sh -c "sh /s/make-test-ca.sh /out kafka=${BOOTSTRAP%:*},kafka.$NS.svc,kafka >/dev/null && cat /out/kafka.key /out/kafka.pem > /out/keystore.pem && chmod 0644 /out/ca.pem /out/keystore.pem"

echo "== KEDA $KEDA_VERSION release manifest, images rewritten to digests"
docker run --rm --name "$NAME-fetch" -v "$WORK":/out "$STUB_IMAGE" python3 -I -c '
import hashlib, sys, urllib.request
version, digest = sys.argv[1:3]
data = urllib.request.urlopen(f"https://github.com/kedacore/keda/releases/download/v{version}/keda-{version}.yaml", timeout=60).read()
if hashlib.sha256(data).hexdigest() != digest:
    raise SystemExit("keda release manifest: SHA-256 mismatch")
open("/out/keda.yaml", "wb").write(data)
' "$KEDA_VERSION" "$KEDA_SHA256"
for image in keda keda-metrics-apiserver keda-admission-webhooks; do
  ref="$(pin images "$image")"
  sed -i.bak "s#image: ${ref%@*}\$#image: $ref#" "$WORK/keda.yaml"
done
if grep -E 'image: ghcr.io/kedacore/[^@]*$' "$WORK/keda.yaml"; then fail 'a KEDA image is not digest-pinned'; fi

cat > "$WORK/workloads.json" <<EOF
{"apiVersion": "v1", "kind": "List", "items": [
 {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "kafka", "namespace": "$NS"},
  "spec": {"selector": {"app": "kafka"}, "ports": [{"name": "internal", "port": 19092}]}},
 {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "kafka", "namespace": "$NS"},
  "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "kafka"}},
   "template": {"metadata": {"labels": {"app": "kafka"}}, "spec": {"containers": [{
    "name": "kafka", "image": "$KAFKA_IMAGE",
    "readinessProbe": {"tcpSocket": {"port": 19092}, "periodSeconds": 5},
    "volumeMounts": [{"name": "tls", "mountPath": "/etc/kafka/tls", "readOnly": true}],
    "env": [
     {"name": "CLUSTER_ID", "value": "Q0lSUlVTLVMwMy0xMy1saXZl"},
     {"name": "KAFKA_NODE_ID", "value": "1"},
     {"name": "KAFKA_PROCESS_ROLES", "value": "broker,controller"},
     {"name": "KAFKA_CONTROLLER_QUORUM_VOTERS", "value": "1@localhost:9093"},
     {"name": "KAFKA_CONTROLLER_LISTENER_NAMES", "value": "CONTROLLER"},
     {"name": "KAFKA_LISTENERS", "value": "TLS://:19092,LOCAL://$LOCAL,CONTROLLER://localhost:9093"},
     {"name": "KAFKA_ADVERTISED_LISTENERS", "value": "TLS://$BOOTSTRAP,LOCAL://$LOCAL"},
     {"name": "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP", "value": "TLS:SSL,LOCAL:PLAINTEXT,CONTROLLER:PLAINTEXT"},
     {"name": "KAFKA_INTER_BROKER_LISTENER_NAME", "value": "TLS"},
     {"name": "KAFKA_SSL_KEYSTORE_TYPE", "value": "PEM"},
     {"name": "KAFKA_SSL_KEYSTORE_LOCATION", "value": "/etc/kafka/tls/keystore.pem"},
     {"name": "KAFKA_SSL_TRUSTSTORE_TYPE", "value": "PEM"},
     {"name": "KAFKA_SSL_TRUSTSTORE_LOCATION", "value": "/etc/kafka/tls/ca.pem"},
     {"name": "KAFKA_SSL_ENABLED_PROTOCOLS", "value": "TLSv1.3,TLSv1.2"},
     {"name": "KAFKA_SSL_ENDPOINT_IDENTIFICATION_ALGORITHM", "value": "https"},
     {"name": "KAFKA_AUTO_CREATE_TOPICS_ENABLE", "value": "false"},
     {"name": "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR", "value": "1"},
     {"name": "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS", "value": "0"},
     {"name": "KAFKA_HEAP_OPTS", "value": "-Xms256m -Xmx512m"}]}],
    "securityContext": {"fsGroup": 1000},
    "volumes": [{"name": "tls", "secret": {"secretName": "kafka-tls", "defaultMode": 288}}]}}}},
 {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "cirrus-recognition", "namespace": "$NS"},
  "spec": {"replicas": $MIN, "selector": {"matchLabels": {"app": "recognition"}},
   "template": {"metadata": {"labels": {"app": "recognition"}}, "spec": {
    "terminationGracePeriodSeconds": 1,
    "containers": [{"name": "recognition", "image": "$STUB_IMAGE", "command": ["sleep", "infinity"],
     "resources": {"requests": {"cpu": "10m", "memory": "16Mi"}},
     "env": [{"name": "$ENV_NAME", "value": "$BOOTSTRAP"}]}]}}}}
]}
EOF
cp "$SO" "$WORK/scaledobject.json"
cp "$TA" "$WORK/triggerauthentication.json"

echo "== k3s $(pin images k3s)"
docker run -d --name "$NAME" --privileged --tmpfs /run --tmpfs /var/run -v "$WORK":/work:ro \
  "$(pin images k3s)" server --disable=traefik,servicelb,local-storage,metrics-server \
  --write-kubeconfig-mode=644 >/dev/null
kc() { docker exec "$NAME" kubectl "$@"; }
for _ in $(seq 60); do kc get nodes 2>/dev/null | grep -q ' Ready' && break; sleep 2; done
kc get nodes | grep -q ' Ready' || fail 'k3s node not Ready'

kc apply --server-side -f /work/keda.yaml >/dev/null
kc create namespace "$NS" >/dev/null
kc -n "$NS" create secret generic kafka-tls --from-file=keystore.pem=/work/pki/keystore.pem \
  --from-file=ca.pem=/work/pki/ca.pem >/dev/null
kc -n "$NS" create configmap "$CA_CONFIGMAP" --from-file=ca.pem=/work/pki/ca.pem >/dev/null
kc apply -f /work/workloads.json >/dev/null
kc -n keda rollout status deploy/keda-operator --timeout=300s
kc -n keda rollout status deploy/keda-metrics-apiserver --timeout=300s
kc -n keda rollout status deploy/keda-admission --timeout=300s
kc -n "$NS" rollout status deploy/kafka --timeout=300s
kafka() { kc -n "$NS" exec deploy/kafka -- env KAFKA_HEAP_OPTS=-Xmx128m "$@"; }
kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server "$LOCAL" --create --topic "$TOPIC" \
  --partitions "$PARTITIONS" --replication-factor 1
commit_to_end() {   # what the recognition group does when it has processed everything
  kafka /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server "$LOCAL" --group "$GROUP" \
    --topic "$TOPIC" --reset-offsets --to-latest --execute >/dev/null
}
produce() {
  kafka /opt/kafka/bin/kafka-producer-perf-test.sh --topic "$TOPIC" --num-records "$1" \
    --record-size 64 --throughput -1 --producer-props bootstrap.servers="$LOCAL" \
    partitioner.class=org.apache.kafka.clients.producer.RoundRobinPartitioner >/dev/null
}
commit_to_end
kc -n "$NS" apply -f /work/triggerauthentication.json >/dev/null
for _ in $(seq 30); do kc -n "$NS" apply -f /work/scaledobject.json >/dev/null 2>&1 && break; sleep 5; done
for _ in $(seq 60); do
  [ "$(kc -n "$NS" get scaledobject cirrus-recognition -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null)" = True ] && break
  sleep 5
done
kc -n "$NS" get scaledobject,hpa

START="$(date +%s)"
SAMPLES="$WORK/samples.tsv"
: > "$SAMPLES"
observe() {   # observe PHASE SECONDS [STOP_AT_REPLICAS]
  local end=$(( $(date +%s) + $2 )) replicas metric
  while [ "$(date +%s)" -lt "$end" ]; do
    replicas="$(kc -n "$NS" get deploy cirrus-recognition -o jsonpath='{.spec.replicas}')"
    metric="$(kc -n "$NS" get hpa keda-hpa-cirrus-recognition -o jsonpath='{.status.currentMetrics[0].external.current.averageValue}' 2>/dev/null || true)"
    printf '%s\t%s\t%s\t%s\n' "$(( $(date +%s) - START ))" "$1" "$replicas" "${metric:-?}" | tee -a "$SAMPLES"
    if [ -n "${3:-}" ] && [ "$replicas" = "$3" ]; then return 0; fi
    sleep 5
  done
}

echo "== phase below: lag 9 < lagThreshold $THRESHOLD"
produce 9
observe below 60
echo "== phase burst: lag 120"
produce 111
observe burst 120 "$MAX"
observe hold 45
echo "== phase drained: committed to the end"
commit_to_end
DRAINED="$(( $(date +%s) - START ))"
observe drained $(( WINDOW + 3 * PERIOD + 60 )) "$MIN"

mkdir -p "$(dirname "$OUT")"
python3 - "$SAMPLES" "$OUT" "$MIN" "$MAX" "$WINDOW" "$PERIOD" "$DRAINED" \
  "$(pin images k3s)" "$KEDA_VERSION" "$KAFKA_IMAGE" <<'PY'
import json, sys
samples, out, low, high, window, period, drained = sys.argv[1], sys.argv[2], *map(int, sys.argv[3:8])
rows = [dict(zip(('t', 'phase', 'replicas', 'metric'), line.rstrip('\n').split('\t')))
        for line in open(samples)]
for row in rows:
    row['t'], row['replicas'] = int(row['t']), int(row['replicas'])
problems = []
if any(r['replicas'] != low for r in rows if r['phase'] == 'below'):
    problems.append('scaled up while the lag was under the threshold')
peak = max(r['replicas'] for r in rows)
if peak != high:
    problems.append(f'burst peaked at {peak} replicas, expected maxReplicaCount {high}')
settled = next((r['t'] for r in rows if r['phase'] == 'drained' and r['replicas'] == low), None)
if settled is None:
    problems.append('did not return to minReplicaCount after the drain')
elif not window <= settled - drained <= window + 3 * period + 60:
    problems.append(f'back to minReplicaCount {settled - drained}s after the drain; '
                    f'expected between {window}s and {window + 3 * period + 60}s')
report = {'issue': 'S03-13', 'k3s_image': sys.argv[8], 'keda': sys.argv[9], 'kafka_image': sys.argv[10],
          'min': low, 'max': high, 'drained_at_s': drained,
          'back_to_min_after_s': None if settled is None else settled - drained,
          'peak_replicas': peak, 'status': 'FAIL' if problems else 'PASS', 'problems': problems,
          'samples': rows}
json.dump(report, open(out, 'w'), indent=1)
print(f"live check: {report['status']} (peak {peak}, back to {low} "
      f"{report['back_to_min_after_s']}s after drain); evidence in {out}")
for problem in problems:
    print('FAIL:', problem)
sys.exit(1 if problems else 0)
PY
