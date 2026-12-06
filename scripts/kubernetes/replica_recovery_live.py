"""S04-02 live replica recovery and scaling-bounds run on a throwaway single-node k3s in Docker.

    python3 scripts/kubernetes/replica_recovery_live.py [EVIDENCE_JSON]

Needs the Docker CLI and daemon, about 2 GiB free and network access to pull the pinned images
and the KEDA release manifest; takes about 15 minutes. It starts one privileged k3s container
(digest-pinned, the same image as the S03-13 live check), applies the synthetic sample workload
from infrastructure/kubernetes/replica-recovery/ and then:

  Recovery, with the fixed replica count of the sample Deployment:
    delete-one     delete one pod; the others must stay Ready while it is replaced
    delete-all     delete every pod at once
    kill-process   SIGKILL the server process on the node; kubelet restarts it in the same pod
    node-restart   stop and start the only k3s node: a full outage, recorded as a limitation
  Scaling, after installing the pinned KEDA release and the sample ScaledObject (which copies the
  recognition bounds), driven by a number of synthetic "load" pods:
    idle           no load: stays at minReplicaCount
    burst          more load pods than maxReplicaCount: reaches the maximum, never above it
    delete-at-max  delete one pod while KEDA holds the maximum
    drained        no load: back to the minimum after the scale-down window
    delete-at-min  delete the single pod at the minimum (an outage until it is replaced)
    partial        load between the bounds: exactly that many replicas

Every observation is written to EVIDENCE_JSON (default .local/s04-02/live.json) and judged by
scripts/checks/replica_recovery.py. Removes only the container it created. Exit 0 = PASS.
"""
import atexit
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import tomllib
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/checks'))
import replica_recovery as check  # noqa: E402

NAME = f'cirrus-s0402-live-{os.getpid()}'
NS = 'cirrus-sample'
SAMPLE = 'app.kubernetes.io/name=replica-sample'
LOAD_LABEL = ('replica-recovery.cirrus/role', 'load')
# keda-2.21.1.yaml, the same release manifest and digest as scripts/kubernetes/keda_live_check.sh.
KEDA_SHA256 = 'a84d4e6a53df3ad88f6a69e3288b6cbbd699746f9deaea8c7237cbc345061d58'
KEDA_IMAGES = ('keda', 'keda-metrics-apiserver', 'keda-admission-webhooks')
START = time.monotonic()


def now():
    return round(time.monotonic() - START, 1)


def log(message):
    print(f'[{now():7.1f}s] {message}', flush=True)


def run(*command, data=None, check=True, timeout=700):
    result = subprocess.run(command, input=data, capture_output=True, text=True, timeout=timeout,
                            check=False)
    if check and result.returncode:
        raise SystemExit(f'FAIL: {" ".join(command[:6])}: {result.stderr.strip()[-400:]}')
    return result


def kc(*args, data=None, check=True, timeout=700):
    return run('docker', 'exec', '-i', NAME, 'kubectl', *args, data=data, check=check, timeout=timeout)


def pin(section, key):
    versions = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text(encoding='utf-8'))
    return versions[section][key]['target']


def keda_manifest():
    version = pin('kubernetes', 'keda').removeprefix('v')
    url = f'https://github.com/kedacore/keda/releases/download/v{version}/keda-{version}.yaml'
    data = urllib.request.urlopen(url, timeout=120).read()
    if hashlib.sha256(data).hexdigest() != KEDA_SHA256:
        raise SystemExit('FAIL: KEDA release manifest SHA-256 mismatch')
    text = data.decode()
    for image in KEDA_IMAGES:
        ref = pin('images', image)
        text = re.sub(rf'image: {re.escape(ref.split("@")[0])}$', f'image: {ref}', text, flags=re.M)
    if re.search(r'image: ghcr.io/kedacore/[^@\s]*$', text, re.M):
        raise SystemExit('FAIL: a KEDA image is not digest-pinned')
    return version, text


def load_deployment(image):
    key, value = LOAD_LABEL
    return {'apiVersion': 'apps/v1', 'kind': 'Deployment', 'metadata': {'name': 'cirrus-sample-load'},
            'spec': {'replicas': 0, 'selector': {'matchLabels': {key: value}},
                     'template': {'metadata': {'labels': {key: value}}, 'spec': {
                         'terminationGracePeriodSeconds': 0,
                         'securityContext': {'runAsNonRoot': True, 'runAsUser': 65534},
                         'containers': [{'name': 'load', 'image': image, 'command': ['sleep', 'infinity'],
                                         'resources': {'requests': {'cpu': '5m', 'memory': '8Mi'}}}]}}}}


def pods():
    """[{name, ready, ready_since, terminating, restarts, container}] of the sample pods, or None
    if the API does not answer."""
    result = kc('-n', NS, 'get', 'pods', '-l', SAMPLE, '-o', 'json', check=False, timeout=20)
    if result.returncode:
        return None
    found = []
    for pod in json.loads(result.stdout)['items']:
        conditions = {c['type']: c for c in pod.get('status', {}).get('conditions', [])}
        statuses = pod.get('status', {}).get('containerStatuses', [{}])
        found.append({'name': pod['metadata']['name'],
                      'ready': conditions.get('Ready', {}).get('status') == 'True',
                      'ready_since': conditions.get('Ready', {}).get('lastTransitionTime', ''),
                      'terminating': 'deletionTimestamp' in pod['metadata'],
                      'restarts': sum(s.get('restartCount', 0) for s in statuses),
                      'container': statuses[0].get('containerID', '')})
    return found


def ready(found):
    return sorted(p['name'] for p in found or [] if p['ready'] and not p['terminating'])


def deployment(field):
    result = kc('-n', NS, 'get', 'deploy', check.DEPLOYMENT, '-o', f'jsonpath={{{field}}}', check=False)
    return int(result.stdout or 0) if result.returncode == 0 else None


def utc():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def recover(scenario, act, desired=None):
    """Run act(), then poll every second until `desired` pods are Ready with the failure repaired.
    The time counts from just before the failure is injected."""
    before = pods()
    desired = desired or len(ready(before))
    restarts_before = sum(p['restarts'] for p in before)
    log(f'{scenario}: {desired} Ready before')
    t0 = time.monotonic()
    extra = act(before) or {}
    removed = extra.pop('removed', [])
    samples, recovered, found = [], None, before
    limit = check.RECOVERY_LIMITS[scenario] * 2
    while time.monotonic() - t0 < limit:
        found = pods()
        names = ready(found)
        elapsed = round(time.monotonic() - t0, 1)
        samples.append([elapsed, len(names), len(found or [])])
        repaired = not set(removed) & set(names)
        if scenario == 'kill-process':
            repaired = sum(p['restarts'] for p in found or []) > restarts_before
        if scenario == 'node-restart':
            # After the restart the API first serves the Ready status saved before the stop;
            # only a Ready transition after the start shows the pod really serves again.
            repaired = bool(found) and all(p['ready_since'] >= extra['started_at']
                                           for p in found if p['name'] in names)
        if found is not None and len(names) == desired and repaired:
            recovered = elapsed
            break
        time.sleep(1)
    if scenario == 'node-restart':
        extra['ready_again_after_start'] = recovered is not None
    result = {'scenario': scenario, 'desired': desired, 'removed': removed,
              'pods_before': ready(before), 'pods_after': ready(found),
              'ready_after': len(ready(found)), 'recovered_after_s': recovered,
              'min_ready': min(s[1] for s in samples),
              'restarts_before': restarts_before,
              'restarts_after': sum(p['restarts'] for p in found or []),
              'limit_s': check.RECOVERY_LIMITS[scenario], 'samples': samples, **extra}
    log(f'{scenario}: recovered after {recovered}s (limit {result["limit_s"]}s), '
        f'lowest Ready {result["min_ready"]}')
    return result


def delete(names):
    kc('-n', NS, 'delete', 'pod', *names, '--grace-period=1', '--wait=false')
    return {'removed': names}


def kill_process(before):
    target = ready(before)[0]
    container = next(p['container'] for p in before if p['name'] == target).split('://', 1)[-1]
    pid = run('docker', 'exec', NAME, 'crictl', 'inspect', '-o', 'go-template',
              '--template', '{{.info.pid}}', container).stdout.strip()
    run('docker', 'exec', NAME, 'kill', '-9', pid)
    return {'killed_pod': target, 'killed_pid_on_node': int(pid)}


def restart_node(before):
    run('docker', 'stop', '-t', '5', NAME)
    down = run('docker', 'exec', NAME, 'kubectl', 'get', '--raw', '/readyz', check=False)
    time.sleep(10)
    started_at = utc()
    run('docker', 'start', NAME)
    return {'api_reachable_while_down': down.returncode == 0, 'node_down_s': 10,
            'started_at': started_at}


def observe(samples, phase, seconds, stop_at=None):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        replicas, ready_now = deployment('.spec.replicas'), deployment('.status.readyReplicas')
        samples.append({'t': now(), 'phase': phase, 'replicas': replicas, 'ready': ready_now})
        log(f'{phase}: {replicas} replicas, {ready_now} Ready')
        if stop_at is not None and replicas == stop_at:
            return
        time.sleep(5)


def load(count):
    kc('-n', NS, 'scale', 'deploy/cirrus-sample-load', f'--replicas={count}')
    kc('-n', NS, 'rollout', 'status', 'deploy/cirrus-sample-load', '--timeout=180s')


def wait(*args, seconds=300):
    for _ in range(seconds // 2):
        if kc(*args, check=False, timeout=20).returncode == 0:
            return
        time.sleep(2)
    raise SystemExit(f'FAIL: timed out: kubectl {" ".join(args)}')


def main(argv):
    out = Path(argv[1] if len(argv) > 1 else ROOT / '.local/s04-02/live.json')
    recognition = check.load_json(check.RECOGNITION_SO)
    bounds = check.bounds_from(recognition)
    k3s, python = pin('images', 'k3s'), pin('images', 'python')
    atexit.register(lambda: run('docker', 'rm', '-f', '-v', NAME, check=False))

    log(f'k3s {k3s}')
    run('docker', 'run', '-d', '--name', NAME, '--privileged', '--tmpfs', '/run', '--tmpfs', '/var/run',
        k3s, 'server', '--disable=traefik,servicelb,local-storage,metrics-server',
        '--write-kubeconfig-mode=644')
    wait('wait', '--for=condition=Ready', 'node', '--all', '--timeout=5s', seconds=180)
    kc('create', 'namespace', NS)
    kc('-n', NS, 'apply', '-f', '-', data=check.WORKLOAD.read_text(encoding='utf-8'))
    kc('-n', NS, 'rollout', 'status', f'deploy/{check.DEPLOYMENT}', '--timeout=300s')

    recovery = [
        recover('delete-one', lambda b: delete(ready(b)[:1])),
        recover('delete-all', lambda b: delete(ready(b))),
        recover('kill-process', kill_process),
        recover('node-restart', restart_node),
    ]

    keda_version, manifest = keda_manifest()
    log(f'KEDA {keda_version}')
    kc('apply', '--server-side', '-f', '-', data=manifest)
    for name in ('keda-operator', 'keda-metrics-apiserver', 'keda-admission'):
        kc('-n', 'keda', 'rollout', 'status', f'deploy/{name}', '--timeout=600s')
    kc('-n', NS, 'apply', '-f', '-', data=json.dumps(load_deployment(python)))
    kc('-n', NS, 'scale', f'deploy/{check.DEPLOYMENT}', f'--replicas={bounds["min"]}')
    sample_so = check.SAMPLE_SO.read_text(encoding='utf-8')
    for _ in range(30):   # the admission webhook may need a moment after its rollout
        if kc('-n', NS, 'apply', '-f', '-', data=sample_so, check=False).returncode == 0:
            break
        time.sleep(5)
    wait('-n', NS, 'wait', '--for=condition=Ready', 'scaledobject/cirrus-replica-sample',
         '--timeout=5s', seconds=300)

    samples, loads = [], {'idle': 0, 'burst': bounds['max'] + 2, 'partial': bounds['min'] + 1}
    observe(samples, 'idle', 45)
    load(loads['burst'])
    observe(samples, 'burst', 120, stop_at=bounds['max'])
    observe(samples, 'burst', 45)
    recovery.append(recover('delete-at-max', lambda b: delete(ready(b)[:1]), deployment('.spec.replicas')))
    load(0)
    drained_at = now()
    observe(samples, 'drained', bounds['window'] + (bounds['max'] - bounds['min']) * bounds['period']
            + check.DRAIN_SLACK_SECONDS + 30, stop_at=bounds['min'])
    recovery.append(recover('delete-at-min', lambda b: delete(ready(b)[:1]), deployment('.spec.replicas')))
    load(loads['partial'])
    observe(samples, 'partial', 75)

    info = json.loads(run('docker', 'info', '--format', '{{json .}}').stdout)
    report = {'issue': 'S04-02', 'recorded_at': utc(),
              'docker_host': {k: info.get(k) for k in ('OperatingSystem', 'Architecture', 'NCPU',
                                                       'MemTotal', 'ServerVersion')},
              'k3s_image': k3s, 'keda': keda_version, 'sample_image': python, 'bounds': bounds,
              'recovery': recovery,
              'scaling': {'load': loads, 'drained_at': drained_at, 'samples': samples},
}
    problems = check.live_problems(report, bounds)
    report.update(status='FAIL' if problems else 'PASS', problems=problems)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1) + '\n', encoding='utf-8')
    for problem in problems:
        print('FAIL:', problem)
    print(f'replica recovery live: {report["status"]}; evidence in {out}')
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
