"""Check the proposed S03-23 data-tier limits against the rendered release and node plan.

This models resource quantities only. It does not deploy or validate an HA topology.
"""
import argparse
from copy import deepcopy
from pathlib import Path
import sys

from scripts.checks import k8s_render as release

ROOT = Path(__file__).resolve().parents[2]
PROPOSAL = {'cirrus-postgres': (2, '512Mi', '100m'), 'cirrus-kafka': (3, '768Mi', '250m')}


def proposed_docs(docs):
    """Replace the existing single instances with a resource-only proposal; fail on ambiguity."""
    result = deepcopy(docs)
    for name, (count, memory, cpu) in PROPOSAL.items():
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
        resources['limits']['memory'] = memory
        resources['requests']['memory'] = memory if name == 'cirrus-kafka' else '256Mi'
        resources['requests']['cpu'] = cpu
    return result


def assess(docs, placement, pools, scaled):
    for doc, name, _ in release.workloads(docs):
        if doc.get('kind') == 'CronJob' or (doc.get('kind') == 'Job'
                                            and (doc.get('spec') or {}).get('parallelism', 1) != 1):
            raise ValueError(f'{name}: parallel or scheduled jobs require a separate budget')
    baseline = release.check_resources(docs) + release.check_placement(docs, placement, pools, scaled)
    if baseline:
        raise ValueError('baseline placement is invalid: ' + '; '.join(baseline))
    return release.check_placement(proposed_docs(docs), placement, pools, scaled)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--values', default=release.VALUES, help='release values file relative to repository root')
    args = parser.parse_args(argv)
    status, output, error = release.helm(ROOT, args.values)
    if status:
        print(f'BLOCKED: pinned Helm render failed (exit {status}): {error.strip()[-1000:]}', file=sys.stderr)
        return 2
    try:
        docs = release.parse_converted(output)
        placement, pools = release.load_plan(ROOT)
        problems = assess(docs, placement, pools, release.load_scaled_object(ROOT))
    except (KeyError, TypeError, ValueError) as error:
        print(f'BLOCKED: {error}', file=sys.stderr)
        return 2
    print('Resource-only proposal: PostgreSQL 2 x 512Mi, Kafka 3 x 768Mi; '
          'release Jobs, init containers, reservations, autoscaling and node reserve included.')
    if problems:
        print('BLOCKED: ' + '; '.join(problems))
        return 1
    print('PASS: proposed limits fit the rendered plan; runtime memory is not measured.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
