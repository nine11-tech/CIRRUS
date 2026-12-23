"""S03-13 recognition autoscaling: manifest guard and Kafka-lag replay. Python 3.12+, stdlib.

    python3 -B scripts/checks/recognition_autoscaling.py [--samples FILE] [--schema]

1. Checks the KEDA ScaledObject against the files it must agree with: the topic catalogue
   (topic, consumer group, partition count) and the recognition guest budget in the
   single-host plan. The cap must fit the CPU and RAM left on that guest and the partitions.
2. Replays a recorded series of consumer-group lag samples through a model of the KEDA Kafka
   scaler and the Kubernetes HPA controller, built from the manifest's own values, and prints
   the replica count at every HPA sync. It fails if recognition does not scale up above the
   threshold, exceeds the cap, or does not return to the minimum after the queue drains.
3. With --schema, validates the manifest with kubeconform against the vendored KEDA CRD schema,
   from the digest-pinned image in infrastructure/versions.toml, with no network.

The model is an offline proof of the configured policy, not of a running cluster; the optional
live check (scripts/kubernetes/keda_live_check.sh) observes the same burst on k3s with KEDA.
Exit 0 = PASS, 1 = FAIL.
"""
import argparse
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / 'infrastructure/kubernetes/autoscaling/recognition-scaledobject.yaml'
TRIGGER_AUTH = ROOT / 'infrastructure/kubernetes/autoscaling/recognition-kafka-triggerauthentication.yaml'
# S03-17: the broker accepts TLS only. KEDA verifies it against the chart's Kafka CA ConfigMap
# (kafka.tls.ca in the chart's values; make k8s-render checks that the two agree).
TRIGGER_AUTH_NAME = 'cirrus-recognition-kafka'
KAFKA_CA = {'parameter': 'ca', 'name': 'cirrus-kafka-ca', 'key': 'ca.pem'}
TOPICS = ROOT / 'infrastructure/kafka/topics.json'
PLAN = ROOT / 'infrastructure/architecture/single-host-plan.json'
VERSIONS = ROOT / 'infrastructure/versions.toml'
SAMPLES = ROOT / 'tests/fixtures/autoscaling/recognition-lag-burst.json'
SCHEMA_DIR = 'tests/fixtures/autoscaling/schemas'
TOPIC = 'photo.stored'
GUEST = 'cirrus-recognition'
DEPLOYMENT = 'cirrus-recognition'
ANNOTATION = 'autoscaling.cirrus/'
# kube-controller-manager defaults that k3s keeps: --horizontal-pod-autoscaler-sync-period and
# --horizontal-pod-autoscaler-tolerance.
HPA_SYNC_SECONDS = 15
HPA_TOLERANCE = 0.1
# Metadata keys of the KEDA kafka scaler, vendored from the pinned release by
# scripts/kubernetes/vendor_keda.sh. KEDA ignores a misspelt key and the CRD types metadata as a
# free string map, so the schema check alone cannot catch one.
KAFKA_PARAMETERS = ROOT / 'tests/fixtures/autoscaling/kafka-scaler-parameters.json'
REQUIRED_EXPLICIT = ('minReplicaCount', 'maxReplicaCount', 'pollingInterval', 'cooldownPeriod')


def load_json(path):
    # The manifest is YAML written in JSON flow style (as infrastructure/heat/ does), so the
    # stdlib can read it and kubectl/Helm still accept it.
    return json.loads(Path(path).read_text(encoding='utf-8'))


def kafka_keys(path=KAFKA_PARAMETERS):
    keys = set()
    for p in load_json(path)['parameters']:
        if p.get('metadataVariableReadable'):
            keys.add(p['name'])
        if p.get('envVariableReadable'):
            keys.add(p['name'] + 'FromEnv')
    return keys


def topic_entry(topics, name=TOPIC):
    return next(t for t in topics['topics'] if t['name'] == name)


def guest(plan, name=GUEST):
    return next(g for g in plan['guests'] if g['name'] == name)


@dataclass(frozen=True)
class Policy:
    kind: str            # Pods or Percent
    value: int
    period: int


@dataclass(frozen=True)
class Rules:
    window: int
    select: str          # Max, Min or Disabled
    policies: tuple


@dataclass(frozen=True)
class Spec:
    minimum: int
    maximum: int
    threshold: int
    partitions: int
    allow_idle: bool
    up: Rules
    down: Rules


def rules(raw):
    return Rules(int(raw['stabilizationWindowSeconds']), raw.get('selectPolicy', 'Max'),
                 tuple(Policy(p['type'], int(p['value']), int(p['periodSeconds']))
                       for p in raw['policies']))


def spec_from(manifest, topics):
    s = manifest['spec']
    meta = s['triggers'][0]['metadata']
    behavior = s['advanced']['horizontalPodAutoscalerConfig']['behavior']
    return Spec(int(s['minReplicaCount']), int(s['maxReplicaCount']), int(meta['lagThreshold']),
                topic_entry(topics, meta['topic'])['partitions'],
                meta.get('allowIdleConsumers', 'false') == 'true',
                rules(behavior['scaleUp']), rules(behavior['scaleDown']))


def budget_cap(manifest, plan):
    """Replicas that fit the recognition guest after its OS/k3s and spike reserves."""
    notes = {k.removeprefix(ANNOTATION): int(v) for k, v in manifest['metadata']['annotations'].items()
             if k.startswith(ANNOTATION) and v.isdigit()}
    vm = guest(plan)
    cpu = (vm['vcpus'] * 1000 - notes['node-reserved-cpu-millicores']) // notes['pod-cpu-millicores']
    ram = (vm['ram_gib'] * 1024 - notes['node-reserved-memory-mib']) // notes['pod-memory-mib']
    return min(cpu, ram)


def trigger_auth_problems(auth):
    """The TriggerAuthentication gives KEDA the broker CA and nothing else: no client
    certificate, key or SASL secret, because the broker asks for none."""
    if (auth.get('apiVersion'), auth.get('kind')) != ('keda.sh/v1alpha1', 'TriggerAuthentication'):
        return ['trigger authentication must be a keda.sh/v1alpha1 TriggerAuthentication']
    errors = []
    if auth.get('metadata', {}).get('name') != TRIGGER_AUTH_NAME:
        errors.append(f'trigger authentication must be named {TRIGGER_AUTH_NAME}')
    spec = auth.get('spec', {})
    if set(spec) != {'configMapTargetRef'}:
        errors.append('trigger authentication: only configMapTargetRef (the Kafka CA) is expected')
    if spec.get('configMapTargetRef') != [KAFKA_CA]:
        errors.append(f'trigger authentication: configMapTargetRef must be exactly [{KAFKA_CA}]')
    return errors


def validate(manifest=None, topics=None, plan=None, auth=None):
    manifest = load_json(MANIFEST) if manifest is None else manifest
    auth = load_json(TRIGGER_AUTH) if auth is None else auth
    topics = load_json(TOPICS) if topics is None else topics
    plan = load_json(PLAN) if plan is None else plan
    errors = []
    if (manifest.get('apiVersion'), manifest.get('kind')) != ('keda.sh/v1alpha1', 'ScaledObject'):
        errors.append('manifest must be a keda.sh/v1alpha1 ScaledObject')
        return errors
    s = manifest.get('spec', {})
    target = s.get('scaleTargetRef', {})
    if (target.get('kind'), target.get('name')) != ('Deployment', DEPLOYMENT):
        errors.append(f'scaleTargetRef must be Deployment/{DEPLOYMENT}')
    errors += [f'spec.{k} must be set explicitly' for k in REQUIRED_EXPLICIT if k not in s]
    triggers = s.get('triggers', [])
    if len(triggers) != 1 or triggers[0].get('type') != 'kafka':
        errors.append('exactly one trigger of type "kafka" is expected')
        return errors
    meta = triggers[0].get('metadata', {})
    errors += [f'kafka trigger: unknown metadata key "{k}"' for k in sorted(set(meta) - kafka_keys())]
    errors += [f'kafka trigger: metadata "{k}" must be a string' for k, v in sorted(meta.items())
               if not isinstance(v, str)]
    if meta.get('tls') != 'enable':
        errors.append('kafka trigger: tls must be "enable": the broker accepts TLS only (S03-17)')
    if meta.get('unsafeSsl', 'false') != 'false':
        errors.append('kafka trigger: unsafeSsl would skip verifying the broker certificate')
    if triggers[0].get('authenticationRef') != {'name': TRIGGER_AUTH_NAME}:
        errors.append(f'kafka trigger: authenticationRef must be {{"name": "{TRIGGER_AUTH_NAME}"}}')
    errors += trigger_auth_problems(auth)
    if 'bootstrapServers' in meta:
        errors.append('kafka trigger: take bootstrapServersFromEnv from the Deployment, not a fixed address')
    try:
        entry = topic_entry(topics, meta.get('topic'))
    except StopIteration:
        errors.append(f'kafka trigger: topic "{meta.get("topic")}" is not in {TOPICS.relative_to(ROOT)}')
        return errors
    if meta.get('topic') != TOPIC:
        errors.append(f'kafka trigger: recognition consumes {TOPIC}, not {meta.get("topic")}')
    if meta.get('consumerGroup') != entry['consumer_group']:
        errors.append(f'kafka trigger: consumerGroup must be "{entry["consumer_group"]}" from the topic catalogue')
    if meta.get('allowIdleConsumers') != 'false':
        errors.append('kafka trigger: allowIdleConsumers must be "false": a replica beyond the '
                      'partition count gets no partition')
    try:
        spec = spec_from(manifest, topics)
        cap = budget_cap(manifest, plan)
    except (KeyError, ValueError, TypeError, StopIteration) as error:
        errors.append(f'incomplete autoscaling settings: {error!r}')
        return errors
    if not 1 <= spec.minimum <= spec.maximum:
        errors.append('need 1 <= minReplicaCount <= maxReplicaCount (no scale to zero: the model '
                      'stays loaded)')
    if spec.maximum > spec.partitions:
        errors.append(f'maxReplicaCount {spec.maximum} exceeds the {spec.partitions} partitions of {TOPIC}')
    if spec.maximum > cap:
        errors.append(f'maxReplicaCount {spec.maximum} exceeds the {cap} pods the {GUEST} guest budget fits')
    if spec.threshold < 1:
        errors.append('lagThreshold must be at least 1')
    if spec.down.window < HPA_SYNC_SECONDS or not spec.down.policies:
        errors.append('scaleDown needs a stabilization window of at least one HPA sync and a policy')
    return errors


@dataclass
class Hpa:
    """The replica arithmetic of the Kubernetes HPA controller (pkg/controller/podautoscaler)
    for one AverageValue external metric, with configurable behavior, as KEDA creates it."""
    spec: Spec
    replicas: int = 0
    recommendations: list = field(default_factory=list)   # (time, recommendation)
    up_events: list = field(default_factory=list)          # (time, replicas added)
    down_events: list = field(default_factory=list)        # (time, replicas removed)

    def __post_init__(self):
        self.replicas = self.replicas or self.spec.minimum

    def raw_desired(self, metric):
        # AverageValue target: desired = ceil(metric / target), skipped inside the tolerance.
        ratio = metric / (self.spec.threshold * self.replicas)
        if abs(ratio - 1.0) <= HPA_TOLERANCE:
            return self.replicas
        return math.ceil(metric / self.spec.threshold)

    def stabilize(self, now, desired):
        up_cut, down_cut = now - self.spec.up.window, now - self.spec.down.window
        up = down = desired
        for when, value in self.recommendations:
            if when > up_cut:
                up = min(up, value)
            if when > down_cut:
                down = max(down, value)
        keep = max(self.spec.up.window, self.spec.down.window)
        self.recommendations = [(w, v) for w, v in self.recommendations if w > now - keep]
        self.recommendations.append((now, desired))
        return min(max(self.replicas, up), down)

    @staticmethod
    def changed(events, now, period):
        return sum(n for when, n in events if now - when < period)

    def limit(self, rules, now, scale_up):
        if rules.select == 'Disabled':
            return self.replicas
        proposals = []
        for p in rules.policies:
            added = self.changed(self.up_events, now, p.period)
            removed = self.changed(self.down_events, now, p.period)
            if scale_up:
                start = self.replicas - added + removed
                proposals.append(start + p.value if p.kind == 'Pods'
                                 else math.ceil(start * (1 + p.value / 100)))
            else:
                start = self.replicas + removed - added
                proposals.append(start - p.value if p.kind == 'Pods'
                                 else int(start * (1 - p.value / 100)))
        # "Max" selects the policy that allows the largest change in either direction.
        pick = max if (rules.select == 'Max') == scale_up else min
        return pick(proposals)

    def step(self, now, metric):
        desired = self.stabilize(now, self.raw_desired(metric))
        current = self.replicas
        if desired > current:
            ceiling = min(self.spec.maximum, max(self.limit(self.spec.up, now, True), current))
            desired = min(desired, ceiling)
        elif desired < current:
            floor = max(self.spec.minimum, min(self.limit(self.spec.down, now, False), current))
            desired = max(desired, floor)
        desired = min(max(desired, self.spec.minimum), self.spec.maximum)
        if desired > current:
            self.up_events.append((now, desired - current))
        elif desired < current:
            self.down_events.append((now, current - desired))
        self.replicas = desired
        return desired


def kafka_metric(spec, lag):
    """KEDA kafka scaler: total lag, capped at partitions x threshold unless idle consumers
    are allowed, so the HPA never asks for more replicas than there are partitions."""
    if not spec.allow_idle and lag / spec.threshold > spec.partitions:
        return spec.partitions * spec.threshold
    return lag


def replay(spec, lags, interval=HPA_SYNC_SECONDS):
    """Return [(seconds, lag, metric, replicas)] after each HPA sync, one sync per sample."""
    hpa, rows = Hpa(spec), []
    for index, lag in enumerate(lags):
        now = index * interval
        metric = kafka_metric(spec, lag)
        rows.append((now, lag, metric, hpa.step(now, metric)))
    return rows


def replay_problems(spec, rows):
    """The S03-13 acceptance properties over one replayed burst that drains to zero."""
    problems, tolerated = [], spec.threshold * (1 + HPA_TOLERANCE)
    if rows[0][3] != spec.minimum:
        problems.append(f'starts at {rows[0][3]} replicas, not the minimum {spec.minimum}')
    above = [i for i, (_, lag, _, _) in enumerate(rows) if lag > tolerated]
    if not above:
        problems.append('the samples never exceed the lag threshold; not a burst')
    elif rows[above[0]][3] <= spec.minimum:
        problems.append(f'lag {rows[above[0]][1]} > threshold did not scale up at t={rows[above[0]][0]}s')
    first_above = above[0] if above else len(rows)
    for now, _, _, replicas in rows[:first_above]:
        if replicas != spec.minimum:
            problems.append(f't={now}s: {replicas} replicas before the lag passed the threshold')
    for now, _, _, replicas in rows:
        if replicas > min(spec.maximum, spec.partitions):
            problems.append(f't={now}s: {replicas} replicas exceed the cap')
    if not any(r[3] == spec.maximum for r in rows):
        problems.append('the burst never reached maxReplicaCount; the cap is not exercised')
    drained = next((i for i in range(first_above, len(rows)) if rows[i][1] == 0), None)
    if drained is None:
        return problems + ['the queue never drains to zero lag after the burst']
    # The last sync whose own recommendation was above the minimum: the HPA keeps the highest
    # recommendation of the scale-down window, so the minimum may only return a window later,
    # and then at most one scale-down policy period per replica removed.
    last_high = max(i for i, r in enumerate(rows) if math.ceil(r[2] / spec.threshold) > spec.minimum)
    settled = next((i for i in range(last_high, len(rows)) if rows[i][3] == spec.minimum), None)
    if settled is None:
        return problems + [f'still {rows[-1][3]} replicas at the end, not the minimum {spec.minimum}']
    waited = rows[settled][0] - rows[last_high][0]
    slowest = spec.down.window + (spec.maximum - spec.minimum) * max(
        p.period for p in spec.down.policies) + HPA_SYNC_SECONDS
    if waited < spec.down.window:
        problems.append(f'back to the minimum {waited}s after the last high sample, inside the '
                        f'{spec.down.window}s stabilization window')
    if waited > slowest:
        problems.append(f'back to the minimum only after {waited}s; expected within {slowest}s')
    if any(r[3] != spec.minimum for r in rows[settled:]):
        problems.append('replicas rose again after the queue had drained')
    return problems


def check_schema():
    image = tomllib.loads(VERSIONS.read_text())['images']['kubeconform']['target']
    command = ['docker', 'run', '--rm', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
               '--security-opt', 'no-new-privileges', '-v', f'{ROOT}:/src:ro', '-w', '/src', image,
               '-strict', '-summary', '-schema-location',
               SCHEMA_DIR + '/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json',
               str(MANIFEST.relative_to(ROOT))]
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=300)
    except (FileNotFoundError, subprocess.TimeoutExpired) as error:
        return [f'kubeconform could not run: {error}']
    output = (result.stdout + result.stderr).strip()
    print(output)
    return [f'kubeconform (exit {result.returncode})'] if result.returncode else []


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--samples', type=Path, default=SAMPLES, help='lag series JSON')
    parser.add_argument('--schema', action='store_true', help='also run kubeconform (Docker)')
    args = parser.parse_args(argv)
    problems = validate()
    if not problems:
        spec = spec_from(load_json(MANIFEST), load_json(TOPICS))
        data = load_json(args.samples)
        rows = replay(spec, data['lag'], data['interval_seconds'])
        print(f'{"t(s)":>5} {"lag":>5} {"metric":>6} replicas')
        for now, lag, metric, replicas in rows:
            print(f'{now:>5} {lag:>5} {metric:>6} {"#" * replicas} {replicas}')
        problems += replay_problems(spec, rows)
    if args.schema:
        problems += check_schema()
    for problem in problems:
        print(f'FAIL: {problem}')
    print('recognition autoscaling: ' + ('FAIL' if problems else 'PASS'))
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
