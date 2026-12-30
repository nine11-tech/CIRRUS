"""Check the proposed S03-23 data-tier limits against the rendered release and node plan.

This models resource quantities only. It does not deploy or validate an HA topology.
"""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys

from scripts.checks import k8s_render as release

ROOT = Path(__file__).resolve().parents[2]
OVERLAY = ROOT / 'infrastructure/kubernetes/ha-data/values.yaml'


def proposal():
    values = json.loads(OVERLAY.read_text(encoding='utf-8'))
    pg, kafka = values['postgresql'], values['kafka']
    return {'cirrus-postgres': (pg['primaryReplicas'] + pg['standbyReplicas'], pg['resources']),
            'cirrus-kafka': (kafka['replicas'], kafka['resources'])}


def proposed_docs(docs):
    """Replace the existing single instances with a resource-only proposal; fail on ambiguity."""
    result = deepcopy(docs)
    for name, (count, proposed_resources) in proposal().items():
        found = [doc for doc in result if doc.get('kind') == 'StatefulSet'
                 and (doc.get('metadata') or {}).get('name') == name]
        if len(found) != 1 or (found[0].get('spec') or {}).get('replicas') != 1:
            raise ValueError(f'{name}: expected exactly one single-replica StatefulSet')
        spec = release.pod_spec(found[0])
        containers = spec.get('containers') or []
        if len(containers) != 1:
            raise ValueError(f'{name}: expected one data container')
        resources = containers[0].get('resources') or {}
        if not all((resources.get(kind) or {}).get(key) for kind in ('requests', 'limits')
                   for key in ('cpu', 'memory')):
            raise ValueError(f'{name}: complete resource requirements are required')
        found[0]['spec']['replicas'] = count
        containers[0]['resources'] = deepcopy(proposed_resources)
    return result


def window_docs(docs, required=()):
    """Stop applications while preserving Jobs, reservations and explicitly required workloads."""
    result = deepcopy(docs)
    deployments = {name: doc for doc, name, _ in release.workloads(result) if doc['kind'] == 'Deployment'}
    unknown = set(required) - deployments.keys()
    if unknown:
        raise ValueError('required workloads not rendered: ' + ', '.join(sorted(unknown)))
    for name, doc in deployments.items():
        if name not in required:
            doc['spec']['replicas'] = 0
    return result


def pool_totals(docs, pools, scaled):
    used = {pool: [0.0, 0.0] for pool in pools}
    spec = (scaled or {}).get('spec') or {}
    target = (spec.get('scaleTargetRef') or {}).get('name')
    for doc, name, pod in release.workloads(docs):
        pool = (pod.get('nodeSelector') or {}).get(release.POOL_LABEL)
        if pool not in used:
            raise ValueError(f'{name}: unknown pool')
        count = max((doc.get('spec') or {}).get('replicas', 1),
                    spec.get('maxReplicaCount', 1) if name == target else 0)
        used[pool][0] += count * release.pod_quantity(pod, 'limits', 'memory', release.mebibytes)
        used[pool][1] += count * release.pod_quantity(pod, 'requests', 'cpu', release.millicores)
    for pool, memory, cpu in release.reservations(docs).values():
        used[pool][0] += memory
        used[pool][1] += cpu
    return used


def assess(docs, placement, pools, scaled, *, window=False, required=()):
    for doc, name, _ in release.workloads(docs):
        if doc.get('kind') == 'CronJob' or (doc.get('kind') == 'Job'
                                            and (doc.get('spec') or {}).get('parallelism', 1) != 1):
            raise ValueError(f'{name}: parallel or scheduled jobs require a separate budget')
    baseline = release.check_resources(docs) + release.check_placement(docs, placement, pools, scaled)
    if baseline:
        raise ValueError('baseline placement is invalid: ' + '; '.join(baseline))
    proposed = proposed_docs(docs)
    if window:
        proposed = window_docs(proposed, required)
        # Recognition scaling must be paused before scaling it down. A retained
        # target must still be budgeted at its maximum.
        target = ((scaled or {}).get('spec', {}).get('scaleTargetRef') or {}).get('name')
        scaled = scaled if target in required else None
    return release.check_placement(proposed, placement, pools, scaled)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--values', default=release.VALUES, help='release values file relative to repository root')
    parser.add_argument('--require-workload', action='append', default=[], help='Deployment kept running during the window; repeat as needed')
    args = parser.parse_args(argv)
    status, output, error = release.helm(ROOT, args.values)
    if status:
        print(f'BLOCKED: pinned Helm render failed (exit {status}): {error.strip()[-1000:]}', file=sys.stderr)
        return 2
    try:
        docs = release.parse_converted(output)
        placement, pools = release.load_plan(ROOT)
        scaled = release.load_scaled_object(ROOT)
        full = assess(docs, placement, pools, scaled)
        window = assess(docs, placement, pools, scaled, window=True, required=args.require_workload)
    except (KeyError, TypeError, ValueError) as error:
        print(f'BLOCKED: {error}', file=sys.stderr)
        return 2
    print(f'Resource-only proposal from {OVERLAY.relative_to(ROOT)}: {proposal()}')
    print('Jobs, init-container peaks, reservations and node reserve included; runtime memory is not measured.')
    proposed = proposed_docs(docs)
    target = ((scaled or {}).get('spec', {}).get('scaleTargetRef') or {}).get('name')
    window_scaled = scaled if target in args.require_workload else None
    for label, candidate, scale, problems in (('full stack', proposed, scaled, full),
                                               ('HA window', window_docs(proposed, args.require_workload), window_scaled, window)):
        for pool, (memory, cpu) in pool_totals(candidate, pools, scale).items():
            allowance = pools[pool][0] - release.NODE_RESERVE_MIB
            print(f'{label} {pool}: {memory:.0f} MiB of {allowance:.0f} MiB, '
                  f'{allowance - memory:.0f} MiB remaining; CPU {cpu:.0f}m')
        print(f'{label}: ' + ('BLOCKED: ' + '; '.join(problems) if problems else 'PASS: fits configured plan'))
    return int(bool(window))


if __name__ == '__main__':
    raise SystemExit(main())
