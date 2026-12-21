"""S04-02 replica recovery and scaling bounds: offline guard. Python 3.12+, stdlib.

    python3 -B scripts/checks/replica_recovery.py [--evidence FILE] [--schema]

1. Checks the synthetic sample workload (infrastructure/kubernetes/replica-recovery/): a static
   HTTP server with no data, a digest-pinned image, no volumes or environment, a readiness probe,
   and as many replicas as the recognition ScaledObject's maxReplicaCount. Its ScaledObject must
   copy the recognition bounds and behavior exactly, so the live run exercises the same limits.
2. Checks the recorded live run (docs/evidence/sprint-4/S04-02-live.json, written by
   scripts/kubernetes/replica_recovery_live.py) against the recovery and scaling rules below,
   and that it was recorded with the bounds the manifests have now. Every count and time must
   be a real number (not a bool, NaN, infinite or negative), each scenario's summary must agree
   with its own samples, and the Ready count must reach the intended replicas at the end of each
   settled scaling phase (idle, burst, partial) and stay above zero when the drain settles.
3. Checks that the S04-02 documents state the single-host limits as limitations and do not
   claim high availability.
With --schema, the sample ScaledObject is also validated by kubeconform against the vendored
KEDA schema (same image and schema as `make autoscaling-check`).
Exit 0 = PASS, 1 = FAIL.
"""
import argparse
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = ROOT / 'infrastructure/kubernetes/replica-recovery'
WORKLOAD = DIRECTORY / 'sample-workload.yaml'
SAMPLE_SO = DIRECTORY / 'sample-scaledobject.yaml'
RECOGNITION_SO = ROOT / 'infrastructure/kubernetes/autoscaling/recognition-scaledobject.yaml'
VERSIONS = ROOT / 'infrastructure/versions.toml'
EVIDENCE = ROOT / 'docs/evidence/sprint-4/S04-02-live.json'
DOCUMENTS = (ROOT / 'docs/evidence/sprint-4/S04-02.md', DIRECTORY / 'README.md')
SCHEMA_DIR = 'tests/fixtures/autoscaling/schemas'
DEPLOYMENT = 'cirrus-replica-sample'
# The ScaledObject settings that must be identical to recognition's.
COPIED = ('minReplicaCount', 'maxReplicaCount', 'pollingInterval', 'cooldownPeriod', 'advanced')

# Longest accepted time, in seconds, from the failure to all desired replicas Ready again with the
# failed pods replaced. Images are already on the node; the bounds leave room for a slow laptop.
RECOVERY_LIMITS = {
    'delete-one': 60,      # one pod deleted: the ReplicaSet creates a replacement
    'delete-all': 120,     # every pod deleted at once
    'kill-process': 60,    # the server process killed (SIGKILL) on the node: kubelet restarts it
    'node-restart': 300,   # the only k3s node stopped and started again: a full outage
    'delete-at-max': 60,   # one pod deleted while KEDA holds maxReplicaCount
    'delete-at-min': 60,   # the single pod deleted while KEDA holds minReplicaCount
}
REPLACED = {'delete-one', 'delete-all', 'delete-at-max', 'delete-at-min'}
# While one pod of several is replaced, the others must stay Ready: this is what replicas buy.
OTHERS_STAY_READY = {'delete-one', 'delete-at-max'}
HPA_SYNC_SECONDS = 15
PHASES = ('idle', 'burst', 'drained', 'partial')
DRAIN_SLACK_SECONDS = 60

LIMITATION_TOPICS = {
    'node': r'\bnode\b',
    'disk': r'\bdisk\b',
    'power': r'\bpower\b',
    'network': r'\bnetwork\b',
}
HA_CLAIM = re.compile(
    r'\b(?:is|are|be|provides?|achieves?|delivers?|guarantees?|offers?|gives?|ensures?)\s+'
    r'(?:a\s+|an\s+)?(?:highly[\s-]available|high[\s-]availability|HA)\b', re.IGNORECASE)
NEGATION = re.compile(r"\b(?:not|no|never|cannot|can't|isn't|aren't|without|nor)\b", re.IGNORECASE)
# Where one clause ends and the next begins: a negation after one of these belongs to another clause.
CLAUSE_BREAK = re.compile(r"[,;:()\u2013\u2014]|\b(?:but|and|or|while|whereas|although|though|however|yet|so)\b",
                          re.IGNORECASE)
NEGATION_WINDOW = 3   # words before the claim's verb ("do not provide", "No single node is")


def negated_claim(sentence, match):
    """Whether the HA claim at match is itself negated: a negation among the few words just before
    its verb, in the same clause. A negation elsewhere in the sentence ("... is highly available
    but not resilient ...") does not count."""
    clause = CLAUSE_BREAK.split(sentence[:match.start()])[-1]
    return bool(NEGATION.search(' '.join(clause.split()[-NEGATION_WINDOW:])))


def load_json(path):
    # The manifests are YAML written in JSON flow style, so the stdlib can read them.
    return json.loads(Path(path).read_text(encoding='utf-8'))


def python_image():
    return tomllib.loads(VERSIONS.read_text(encoding='utf-8'))['images']['python']['target']


def bounds_from(recognition):
    """minReplicaCount, maxReplicaCount and the scale-down rules of the recognition ScaledObject."""
    s = recognition['spec']
    down = s['advanced']['horizontalPodAutoscalerConfig']['behavior']['scaleDown']
    return {'min': int(s['minReplicaCount']), 'max': int(s['maxReplicaCount']),
            'window': int(down['stabilizationWindowSeconds']),
            'period': max(int(p['periodSeconds']) for p in down['policies'])}


def selector_matches(selector, labels):
    """An equality-based label selector string ("a=b,c=d") against a label map."""
    pairs = [part.split('=', 1) for part in selector.split(',') if part.strip()]
    return bool(pairs) and all(len(p) == 2 and labels.get(p[0].strip()) == p[1].strip() for p in pairs)


def workload_objects(workload):
    items = workload.get('items', []) if workload.get('kind') == 'List' else [workload]
    deployments = [o for o in items if o.get('kind') == 'Deployment']
    services = [o for o in items if o.get('kind') == 'Service']
    return deployments, services, items


def validate_workload(workload, recognition, image):
    errors = []
    deployments, services, items = workload_objects(workload)
    if len(deployments) != 1 or len(services) != 1 or len(items) != 2:
        return ['the sample workload must be exactly one Deployment and one Service']
    deployment, service = deployments[0], services[0]
    if deployment['metadata'].get('name') != DEPLOYMENT:
        errors.append(f'the sample Deployment must be named {DEPLOYMENT}')
    spec = deployment.get('spec', {})
    bounds = bounds_from(recognition)
    if spec.get('replicas') != bounds['max']:
        errors.append(f'the sample needs replicas: {bounds["max"]}, the recognition maxReplicaCount')
    if bounds['max'] < 2:
        errors.append('recovery needs at least 2 replicas to show that the others stay Ready')
    template = spec.get('template', {})
    labels = template.get('metadata', {}).get('labels', {})
    match = spec.get('selector', {}).get('matchLabels', {})
    if not match or any(labels.get(k) != v for k, v in match.items()):
        errors.append('the Deployment selector must match its pod template labels')
    if not service.get('spec', {}).get('selector') or any(
            labels.get(k) != v for k, v in service['spec']['selector'].items()):
        errors.append('the Service selector must match the sample pods')
    pod = template.get('spec', {})
    containers = pod.get('containers', [])
    if len(containers) != 1:
        return errors + ['the sample pod must have exactly one container']
    container = containers[0]
    if container.get('image') != image:
        errors.append(f'the sample image must be images.python from versions.toml ({image})')
    if '@sha256:' not in container.get('image', ''):
        errors.append('the sample image must be pinned by digest')
    # Synthetic only: nothing mounted, nothing passed in, nothing from the host.
    for key in ('volumes', 'hostNetwork', 'hostPID', 'hostIPC', 'initContainers'):
        if key in pod:
            errors.append(f'the sample pod must not set {key}: it serves no data')
    for key in ('env', 'envFrom', 'volumeMounts'):
        if key in container:
            errors.append(f'the sample container must not set {key}: it serves no data')
    if 'readinessProbe' not in container:
        errors.append('the sample container needs a readinessProbe, or "Ready" means nothing')
    resources = container.get('resources', {})
    if not resources.get('requests') or not resources.get('limits'):
        errors.append('the sample container needs resource requests and limits')
    context = {**pod.get('securityContext', {}), **container.get('securityContext', {})}
    if context.get('runAsNonRoot') is not True or context.get('allowPrivilegeEscalation') is not False:
        errors.append('the sample must run as non-root without privilege escalation')
    return errors


def validate_scaledobject(sample, recognition, workload):
    errors = []
    if (sample.get('apiVersion'), sample.get('kind')) != ('keda.sh/v1alpha1', 'ScaledObject'):
        return ['the sample autoscaler must be a keda.sh/v1alpha1 ScaledObject']
    s, r = sample.get('spec', {}), recognition['spec']
    target = s.get('scaleTargetRef', {})
    if (target.get('kind'), target.get('name')) != ('Deployment', DEPLOYMENT):
        errors.append(f'the sample ScaledObject must target Deployment/{DEPLOYMENT}')
    for key in COPIED:
        if s.get(key) != r.get(key):
            errors.append(f'spec.{key} must equal the recognition ScaledObject, so the live run '
                          'tests the same bounds')
    triggers = s.get('triggers', [])
    if len(triggers) != 1 or triggers[0].get('type') != 'kubernetes-workload':
        return errors + ['the sample ScaledObject needs one kubernetes-workload trigger (no broker)']
    meta = triggers[0].get('metadata', {})
    if meta.get('value') != '1':
        errors.append('the kubernetes-workload trigger needs value "1": one replica per load pod')
    selector = meta.get('podSelector', '')
    deployments, _, _ = workload_objects(workload)
    sample_labels = deployments[0]['spec']['template']['metadata']['labels'] if deployments else {}
    if not selector:
        errors.append('the kubernetes-workload trigger needs a podSelector')
    elif selector_matches(selector, sample_labels):
        errors.append('the podSelector must not select the sample pods: they would count '
                      'themselves and hold the maximum')
    return errors


def check_documents(texts):
    """texts: {name: markdown}. Limits must be stated, and no sentence may claim HA."""
    problems = []
    for name, text in texts.items():
        if text is None:
            problems.append(f'{name}: missing')
            continue
        section = re.search(r'^#+ [^\n]*limit[^\n]*\n(.*?)(?=^#+ |\Z)', text,
                            re.IGNORECASE | re.MULTILINE | re.DOTALL)
        if not section:
            problems.append(f'{name}: needs a "Limitations" section for the single host')
        else:
            body = section.group(1)
            missing = [t for t, pattern in LIMITATION_TOPICS.items()
                       if not re.search(pattern, body, re.IGNORECASE)]
            if missing:
                problems.append(f'{name}: the limitations do not cover {", ".join(missing)} failure')
            if not re.search(r'\b(?:one|single)\b[^.\n]*\b(?:physical\s+)?host\b', body, re.IGNORECASE):
                problems.append(f'{name}: the limitations must say there is one physical host')
        for sentence in re.split(r'(?<=[.!?])\s+|\n\s*\n|\n[-*|] ', text):
            if any(not negated_claim(sentence, m) for m in HA_CLAIM.finditer(sentence)):
                problems.append(f'{name}: claims HA: "{" ".join(sentence.split())[:120]}"')
    return problems


def is_count(value):
    """A replica, pod or restart count: an int, not a bool, not negative."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def is_seconds(value):
    """A recorded time: a finite, nonnegative int or float, not a bool."""
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0)


def recovery_field_problems(name, s):
    """Type problems in one recovery scenario; the rules below assume valid fields."""
    problems = []
    for key in ('desired', 'ready_after', 'min_ready', 'restarts_before', 'restarts_after'):
        if not is_count(s.get(key)):
            problems.append(f'{name}: {key} {s.get(key)!r} is not a count')
    after = s.get('recovered_after_s')
    if after is not None and not is_seconds(after):
        problems.append(f'{name}: recovered_after_s {after!r} is not a valid time')
    if name == 'node-restart' and not (is_seconds(s.get('node_down_s')) and s['node_down_s'] > 0):
        problems.append(f'node-restart: node_down_s {s.get("node_down_s")!r} is not a valid time')
    for key in ('removed', 'pods_before', 'pods_after'):
        if not isinstance(s.get(key), list):
            problems.append(f'{name}: {key} is not a list of pods')
    samples = s.get('samples')
    if not isinstance(samples, list) or not samples:
        return problems + [f'{name}: no samples recorded']
    previous = -1
    for row in samples:
        if not (isinstance(row, list) and len(row) == 3 and is_seconds(row[0])
                and is_count(row[1]) and is_count(row[2]) and row[1] <= row[2]):
            problems.append(f'{name}: sample {row!r} is not [seconds, Ready, pods] with Ready <= pods')
        elif row[0] <= previous:
            problems.append(f'{name}: sample times do not increase at {row[0]}s')
        else:
            previous = row[0]
    return problems


def recovery_sample_problems(name, s):
    """The summary of a scenario against its own samples, as replica_recovery_live.py writes them."""
    problems = []
    samples, last = s['samples'], s['samples'][-1]
    after = s['recovered_after_s']
    if after is not None and (after != last[0] or last[1] != s['desired']):
        problems.append(f'{name}: recovered_after_s {after} is not the last sample, where '
                        f'{s["desired"]} pods are Ready (last sample {last})')
    if s['ready_after'] != last[1]:
        problems.append(f'{name}: ready_after {s["ready_after"]} but the last sample has {last[1]} Ready')
    if len(s['pods_after']) != s['ready_after']:
        problems.append(f'{name}: {len(s["pods_after"])} pods listed after, ready_after {s["ready_after"]}')
    lowest = min(row[1] for row in samples)
    if s['min_ready'] != lowest:
        problems.append(f'{name}: min_ready {s["min_ready"]} but the samples go down to {lowest}')
    return problems


def evaluate(report, bounds):
    """Problems in a recorded live-run report, including a status that disagrees with them."""
    problems = live_problems(report, bounds)
    if report.get('status') != ('FAIL' if problems else 'PASS'):
        problems.append(f'the recorded status {report.get("status")!r} does not match the samples')
    return problems


def live_problems(report, bounds):
    """Problems in a live-run report (see scripts/kubernetes/replica_recovery_live.py)."""
    problems = []
    if report.get('bounds') != bounds:
        problems.append(f'recorded with bounds {report.get("bounds")}, the manifests now have '
                        f'{bounds}: run the live check again')
    scenarios = {s.get('scenario'): s for s in report.get('recovery', [])}
    for name, limit in RECOVERY_LIMITS.items():
        s = scenarios.get(name)
        if s is None:
            problems.append(f'{name}: not recorded')
            continue
        fields = recovery_field_problems(name, s)
        if fields:
            problems += fields
            continue
        problems += recovery_sample_problems(name, s)
        after = s.get('recovered_after_s')
        if after is None:
            problems.append(f'{name}: did not recover to {s.get("desired")} Ready replicas')
        elif after > limit:
            problems.append(f'{name}: recovered after {after}s, over the {limit}s limit')
        if s.get('ready_after') != s.get('desired') or not s.get('desired'):
            problems.append(f'{name}: {s.get("ready_after")} Ready afterwards, desired {s.get("desired")}')
        if name in REPLACED:
            if not s.get('removed'):
                problems.append(f'{name}: no pod was removed')
            elif set(s['removed']) & set(s.get('pods_after', [])):
                problems.append(f'{name}: a deleted pod is still counted as recovered')
        if name in OTHERS_STAY_READY and s.get('min_ready', -1) < s.get('desired', 0) - 1:
            problems.append(f'{name}: only {s.get("min_ready")} pods stayed Ready while one '
                            'was replaced')
        if name == 'kill-process':
            if s.get('pods_after') != s.get('pods_before'):
                problems.append('kill-process: the pod was replaced instead of restarted in place')
            if not s.get('restarts_after', 0) > s.get('restarts_before', 0):
                problems.append('kill-process: the container restart count did not increase')
        if name == 'node-restart':
            if s.get('api_reachable_while_down') is not False:
                problems.append('node-restart: the API stayed reachable, so the node was not down')
            if s.get('ready_again_after_start') is not True:
                problems.append('node-restart: no Ready transition after the node started; the '
                                'API may still serve the status saved before the stop')
            if after is not None and after < s.get('node_down_s', 0):
                problems.append(f'node-restart: recovered after {after}s, shorter than the '
                                f'{s.get("node_down_s")}s the node was down')
    for name in ('delete-at-max', 'delete-at-min'):
        s = scenarios.get(name, {})
        expected = bounds['max'] if name.endswith('max') else bounds['min']
        if s and s.get('desired') != expected and is_count(s.get('desired')):
            problems.append(f'{name}: KEDA held {s.get("desired")} replicas, expected {expected}')
    return problems + scaling_problems(report.get('scaling', {}), bounds)


def scaling_problems(scaling, bounds):
    problems = []
    samples = scaling.get('samples', [])
    phases = {}
    previous = -1
    for row in samples:
        if not (isinstance(row, dict) and row.get('phase') in PHASES and is_seconds(row.get('t'))
                and is_count(row.get('replicas')) and is_count(row.get('ready'))):
            problems.append(f'scaling sample {row!r} needs a known phase, a time and replica and '
                            'Ready counts')
            continue
        if row['t'] <= previous:
            problems.append(f'scaling sample times do not increase at t={row["t"]}s')
        previous = max(previous, row['t'])
        phases.setdefault(row['phase'], []).append(row)
        if not bounds['min'] <= row['replicas'] <= bounds['max']:
            problems.append(f't={row["t"]}s ({row["phase"]}): {row["replicas"]} replicas, outside '
                            f'{bounds["min"]}..{bounds["max"]}')
        if row['ready'] > bounds['max']:
            problems.append(f't={row["t"]}s ({row["phase"]}): {row["ready"]} Ready, above '
                            f'maxReplicaCount {bounds["max"]}')
    loads = scaling.get('load', {})
    for phase in PHASES:
        if not phases.get(phase):
            problems.append(f'scaling phase "{phase}" not recorded')
    for phase in ('idle', 'burst', 'partial'):
        if not is_count(loads.get(phase)):
            problems.append(f'the {phase} load {loads.get(phase)!r} is not a count of pods')
    drained_at = scaling.get('drained_at')
    if drained_at is not None and not is_seconds(drained_at):
        problems.append(f'drained_at {drained_at!r} is not a valid time')
    if problems:
        return problems
    # Ready replicas at the settled milestones. Readiness may lag the desired count while pods
    # start (the burst ramp, the first partial samples), but each phase ends settled: idle and
    # the burst hold and the partial hold end with exactly the intended replicas Ready.
    for phase, intended in (('idle', bounds['min']), ('burst', bounds['max']),
                            ('partial', loads['partial'])):
        last = phases[phase][-1]
        if last['ready'] != intended:
            problems.append(f'the {phase} phase ended with {last["ready"]} Ready, expected {intended}')
    if loads.get('idle') != 0 or any(r['replicas'] != bounds['min'] for r in phases['idle']):
        problems.append(f'without load the sample must stay at minReplicaCount {bounds["min"]}')
    if loads.get('burst', 0) <= bounds['max']:
        problems.append(f'the burst used {loads.get("burst")} load pods; it must exceed '
                        f'maxReplicaCount {bounds["max"]} to test the cap')
    if max(r['replicas'] for r in phases['burst']) != bounds['max']:
        problems.append(f'the burst did not reach maxReplicaCount {bounds["max"]}')
    drained_at = scaling.get('drained_at')
    settled = next((r['t'] for r in phases['drained'] if r['replicas'] == bounds['min']), None)
    if drained_at is None or settled is None:
        problems.append('did not return to minReplicaCount after the load was removed')
    else:
        if not phases['burst'][-1]['t'] <= drained_at <= phases['drained'][0]['t']:
            problems.append(f'drained_at {drained_at}s is not between the last burst sample and '
                            'the first drained sample')
        # The drain ends at the first sample at the minimum. A Ready count briefly above it is a
        # pod still terminating; zero Ready means the workload is down. delete-at-min, recorded
        # right after, checks exactly minReplicaCount Ready.
        settled_row = next(r for r in phases['drained'] if r['t'] == settled)
        if settled_row['ready'] < bounds['min']:
            problems.append(f'back at the minimum with {settled_row["ready"]} Ready, expected at '
                            f'least {bounds["min"]}')
        waited = settled - drained_at
        slowest = (bounds['window'] + (bounds['max'] - bounds['min']) * bounds['period']
                   + DRAIN_SLACK_SECONDS)
        if waited < bounds['window']:
            problems.append(f'back to the minimum {waited}s after the drain, inside the '
                            f'{bounds["window"]}s stabilization window')
        if waited > slowest:
            problems.append(f'back to the minimum only {waited}s after the drain; expected '
                            f'within {slowest}s')
    partial = loads.get('partial', 0)
    if not bounds['min'] < partial < bounds['max']:
        problems.append(f'the partial load of {partial} pods must lie strictly between the bounds')
    else:
        if phases['partial'][-1]['replicas'] != partial:
            problems.append(f'{partial} load pods ended at {phases["partial"][-1]["replicas"]} '
                            f'replicas, expected {partial}')
        if any(r['replicas'] > partial for r in phases['partial']):
            problems.append(f'scaled above {partial} replicas for {partial} load pods')
    return problems


def check_schema():
    image = tomllib.loads(VERSIONS.read_text())['images']['kubeconform']['target']
    command = ['docker', 'run', '--rm', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
               '--security-opt', 'no-new-privileges', '-v', f'{ROOT}:/src:ro', '-w', '/src', image,
               '-strict', '-summary', '-schema-location',
               SCHEMA_DIR + '/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json',
               str(SAMPLE_SO.relative_to(ROOT))]
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=300)
    except (FileNotFoundError, subprocess.TimeoutExpired) as error:
        return [f'kubeconform could not run: {error}']
    print((result.stdout + result.stderr).strip())
    return [f'kubeconform (exit {result.returncode})'] if result.returncode else []


def read(path):
    try:
        return Path(path).read_text(encoding='utf-8')
    except FileNotFoundError:
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--evidence', type=Path, default=EVIDENCE, help='live-run report JSON')
    parser.add_argument('--schema', action='store_true', help='also run kubeconform (Docker)')
    args = parser.parse_args(argv)
    recognition, workload = load_json(RECOGNITION_SO), load_json(WORKLOAD)
    problems = validate_workload(workload, recognition, python_image())
    problems += validate_scaledobject(load_json(SAMPLE_SO), recognition, workload)
    problems += check_documents({str(p.relative_to(ROOT)): read(p) for p in DOCUMENTS})
    if read(args.evidence) is None:
        problems.append(f'{args.evidence}: no recorded live run')
    else:
        problems += [f'evidence: {p}' for p in evaluate(load_json(args.evidence), bounds_from(recognition))]
    if args.schema:
        problems += check_schema()
    for problem in problems:
        print(f'FAIL: {problem}')
    print('replica recovery: ' + ('FAIL' if problems else 'PASS'))
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
