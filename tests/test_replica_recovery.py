"""S04-02 replica recovery and scaling bounds, offline (no cluster).

Checks the synthetic sample workload and its ScaledObject against the recognition bounds, the
rules that judge a live run (on the committed evidence and on synthetic reports), and that the
S04-02 documents state the single-host limits without claiming HA. The live run itself is
scripts/kubernetes/replica_recovery_live.py.
"""
from copy import deepcopy
import importlib.util
import json
import math
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('replica_recovery', ROOT / 'scripts/checks/replica_recovery.py')
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


BOUNDS = {'min': 1, 'max': 3, 'window': 120, 'period': 60}


def scenario(name, desired=3, **fields):
    base = {'scenario': name, 'desired': desired, 'removed': [f'{name}-old'],
            'pods_before': [f'{name}-old'], 'pods_after': [f'{name}-new-{i}' for i in range(desired)],
            'ready_after': desired, 'recovered_after_s': 5.0, 'min_ready': desired - 1,
            'restarts_before': 0, 'restarts_after': 0}
    result = {**base, **fields}
    # [seconds, Ready, pods], as replica_recovery_live.py polls them: lowest first, recovered last.
    result.setdefault('samples', [[0.5, result['min_ready'], result['desired']],
                                  [result['recovered_after_s'], result['ready_after'], result['desired']]])
    return result


def good_report():
    """A synthetic report that meets every rule; each test breaks one thing."""
    kill = scenario('kill-process', removed=[], pods_before=['a', 'b', 'c'], pods_after=['a', 'b', 'c'],
                    restarts_after=1)
    node = scenario('node-restart', removed=[], pods_before=['a', 'b', 'c'], pods_after=['a', 'b', 'c'],
                    min_ready=0, recovered_after_s=60.0, api_reachable_while_down=False,
                    node_down_s=10, ready_again_after_start=True)
    samples = ([{'t': t, 'phase': 'idle', 'replicas': 1} for t in (0, 5, 10)]
               + [{'t': 15, 'phase': 'burst', 'replicas': 1}, {'t': 20, 'phase': 'burst', 'replicas': 3},
                  {'t': 60, 'phase': 'burst', 'replicas': 3}]
               + [{'t': t, 'phase': 'drained', 'replicas': r}
                  for t, r in ((100, 3), (200, 3), (230, 2), (290, 1))]
               + [{'t': 300, 'phase': 'partial', 'replicas': 1}, {'t': 320, 'phase': 'partial', 'replicas': 2},
                  {'t': 360, 'phase': 'partial', 'replicas': 2}])
    for row in samples:
        row['ready'] = row['replicas']
    samples[4]['ready'] = 1   # the burst ramp: 3 desired, still 1 Ready
    return {'bounds': dict(BOUNDS), 'status': 'PASS',
            'recovery': [scenario('delete-one'), scenario('delete-all', min_ready=0), kill, node,
                         scenario('delete-at-max'), scenario('delete-at-min', desired=1, min_ready=0)],
            'scaling': {'load': {'idle': 0, 'burst': 5, 'partial': 2}, 'drained_at': 95,
                        'samples': samples}}


def find(report, name):
    return next(s for s in report['recovery'] if s['scenario'] == name)


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.recognition = load(recovery.RECOGNITION_SO)
        self.workload = load(recovery.WORKLOAD)
        self.sample_so = load(recovery.SAMPLE_SO)
        self.image = recovery.python_image()

    def workload_errors(self, workload):
        return recovery.validate_workload(workload, self.recognition, self.image)

    def so_errors(self, sample_so, recognition=None):
        return recovery.validate_scaledobject(sample_so, recognition or self.recognition, self.workload)

    def container(self, workload):
        return recovery.workload_objects(workload)[0][0]['spec']['template']['spec']['containers'][0]

    def test_repository_manifests_are_consistent(self):
        self.assertEqual(self.workload_errors(self.workload), [])
        self.assertEqual(self.so_errors(self.sample_so), [])

    def test_bounds_come_from_the_recognition_scaledobject(self):
        bounds = recovery.bounds_from(self.recognition)
        self.assertEqual(bounds, BOUNDS)
        self.assertEqual(recovery.workload_objects(self.workload)[0][0]['spec']['replicas'], bounds['max'])

    def test_replicas_must_equal_the_recognition_maximum(self):
        workload = deepcopy(self.workload)
        recovery.workload_objects(workload)[0][0]['spec']['replicas'] = 1
        self.assertTrue(any('replicas: 3' in e for e in self.workload_errors(workload)))

    def test_a_changed_recognition_bound_must_be_copied(self):
        for key, value in (('maxReplicaCount', 4), ('minReplicaCount', 2), ('pollingInterval', 30)):
            recognition = deepcopy(self.recognition)
            recognition['spec'][key] = value
            with self.subTest(key=key):
                self.assertIn(f'spec.{key} must equal the recognition ScaledObject, so the live run '
                              'tests the same bounds', self.so_errors(self.sample_so, recognition))
        recognition = deepcopy(self.recognition)
        recognition['spec']['advanced']['horizontalPodAutoscalerConfig']['behavior']['scaleDown'][
            'stabilizationWindowSeconds'] = 60
        self.assertTrue(any('spec.advanced' in e for e in self.so_errors(self.sample_so, recognition)))

    def test_the_load_selector_must_not_select_the_sample(self):
        sample_so = deepcopy(self.sample_so)
        sample_so['spec']['triggers'][0]['metadata']['podSelector'] = 'app.kubernetes.io/name=replica-sample'
        self.assertTrue(any('count themselves' in e for e in self.so_errors(sample_so)))
        self.assertTrue(recovery.selector_matches('a=b,c=d', {'a': 'b', 'c': 'd', 'e': 'f'}))
        self.assertFalse(recovery.selector_matches('a=b,c=x', {'a': 'b', 'c': 'd'}))
        self.assertFalse(recovery.selector_matches('', {'a': 'b'}))

    def test_trigger_needs_no_broker_and_one_replica_per_load_pod(self):
        for key, value, message in (('type', 'kafka', 'kubernetes-workload'),):
            sample_so = deepcopy(self.sample_so)
            sample_so['spec']['triggers'][0][key] = value
            self.assertTrue(any(message in e for e in self.so_errors(sample_so)))
        sample_so = deepcopy(self.sample_so)
        sample_so['spec']['triggers'][0]['metadata']['value'] = '2'
        self.assertTrue(any('value "1"' in e for e in self.so_errors(sample_so)))
        sample_so = deepcopy(self.sample_so)
        sample_so['spec']['scaleTargetRef']['name'] = 'cirrus-recognition'
        self.assertTrue(any('must target' in e for e in self.so_errors(sample_so)))

    def test_sample_carries_no_data(self):
        for key, value in (('env', [{'name': 'X', 'value': 'y'}]), ('volumeMounts', [{'name': 'v', 'mountPath': '/d'}])):
            workload = deepcopy(self.workload)
            self.container(workload)[key] = value
            with self.subTest(key=key):
                self.assertTrue(any(f'must not set {key}' in e for e in self.workload_errors(workload)))
        workload = deepcopy(self.workload)
        recovery.workload_objects(workload)[0][0]['spec']['template']['spec']['volumes'] = [{'name': 'v'}]
        self.assertTrue(any('must not set volumes' in e for e in self.workload_errors(workload)))

    def test_sample_image_probe_and_security(self):
        workload = deepcopy(self.workload)
        self.container(workload)['image'] = 'python:3.12-slim'
        errors = self.workload_errors(workload)
        self.assertTrue(any('pinned by digest' in e for e in errors))
        self.assertTrue(any('images.python' in e for e in errors))
        workload = deepcopy(self.workload)
        del self.container(workload)['readinessProbe']
        self.assertTrue(any('readinessProbe' in e for e in self.workload_errors(workload)))
        workload = deepcopy(self.workload)
        self.container(workload)['securityContext']['allowPrivilegeEscalation'] = True
        self.assertTrue(any('non-root' in e for e in self.workload_errors(workload)))

    def test_service_must_reach_the_sample(self):
        workload = deepcopy(self.workload)
        recovery.workload_objects(workload)[1][0]['spec']['selector'] = {'app': 'other'}
        self.assertTrue(any('Service selector' in e for e in self.workload_errors(workload)))


class LiveReportTests(unittest.TestCase):
    def problems(self, report):
        return recovery.evaluate(report, BOUNDS)

    def assertProblem(self, report, fragment):
        report['status'] = 'FAIL'
        problems = self.problems(report)
        self.assertTrue(any(fragment in p for p in problems), problems)

    def test_committed_evidence_passes_with_the_current_bounds(self):
        report = load(recovery.EVIDENCE)
        bounds = recovery.bounds_from(load(recovery.RECOGNITION_SO))
        self.assertEqual(recovery.evaluate(report, bounds), [])
        self.assertEqual(report['status'], 'PASS')
        self.assertEqual({s['scenario'] for s in report['recovery']}, set(recovery.RECOVERY_LIMITS))

    def test_synthetic_good_report_passes(self):
        self.assertEqual(self.problems(good_report()), [])

    def test_every_scenario_is_required(self):
        for name in recovery.RECOVERY_LIMITS:
            report = good_report()
            report['recovery'] = [s for s in report['recovery'] if s['scenario'] != name]
            with self.subTest(name=name):
                self.assertProblem(report, f'{name}: not recorded')

    def test_slow_or_missing_recovery_fails(self):
        for name, limit in recovery.RECOVERY_LIMITS.items():
            report = good_report()
            find(report, name)['recovered_after_s'] = limit + 1
            with self.subTest(name=name):
                self.assertProblem(report, f'over the {limit}s limit')
        report = good_report()
        find(report, 'delete-all')['recovered_after_s'] = None
        self.assertProblem(report, 'delete-all: did not recover')

    def test_a_deleted_pod_must_be_replaced(self):
        report = good_report()
        s = find(report, 'delete-one')
        s['pods_after'] = s['removed'] + s['pods_after'][1:]
        self.assertProblem(report, 'a deleted pod is still counted')

    def test_other_replicas_stay_ready_during_a_single_failure(self):
        report = good_report()
        find(report, 'delete-one')['min_ready'] = 1
        self.assertProblem(report, 'stayed Ready while one was replaced')

    def test_killed_process_restarts_in_the_same_pod(self):
        report = good_report()
        find(report, 'kill-process')['restarts_after'] = 0
        self.assertProblem(report, 'restart count did not increase')
        report = good_report()
        find(report, 'kill-process')['pods_after'] = ['a', 'b', 'x']
        self.assertProblem(report, 'replaced instead of restarted')

    def test_node_restart_must_be_a_real_outage(self):
        report = good_report()
        find(report, 'node-restart')['api_reachable_while_down'] = True
        self.assertProblem(report, 'the node was not down')
        report = good_report()
        find(report, 'node-restart')['ready_again_after_start'] = False
        self.assertProblem(report, 'no Ready transition after the node started')
        report = good_report()
        find(report, 'node-restart')['recovered_after_s'] = 2.8
        self.assertProblem(report, 'shorter than the 10s the node was down')

    def test_keda_holds_the_bounds_during_deletions(self):
        report = good_report()
        find(report, 'delete-at-max')['desired'] = 2
        self.assertProblem(report, 'delete-at-max: KEDA held 2 replicas, expected 3')

    def test_replicas_outside_the_bounds_fail(self):
        for replicas in (0, 4):
            report = good_report()
            report['scaling']['samples'][4]['replicas'] = replicas
            with self.subTest(replicas=replicas):
                self.assertProblem(report, 'outside 1..3')

    def test_burst_must_exceed_and_reach_the_maximum(self):
        report = good_report()
        report['scaling']['load']['burst'] = 3
        self.assertProblem(report, 'must exceed')
        report = good_report()
        for row in report['scaling']['samples']:
            if row['phase'] == 'burst':
                row['replicas'] = min(row['replicas'], 2)
        self.assertProblem(report, 'did not reach maxReplicaCount')

    def test_idle_stays_at_the_minimum(self):
        report = good_report()
        report['scaling']['samples'][1]['replicas'] = 2
        self.assertProblem(report, 'stay at minReplicaCount')

    def test_scale_down_respects_the_window_and_finishes(self):
        report = good_report()
        report['scaling']['drained_at'] = 250
        self.assertProblem(report, 'inside the 120s stabilization window')
        report = good_report()
        for row in report['scaling']['samples']:
            if row['phase'] == 'drained':
                row['replicas'] = max(row['replicas'], 2)
        self.assertProblem(report, 'did not return to minReplicaCount')
        report = good_report()
        for row in report['scaling']['samples']:
            if row['phase'] in ('drained', 'partial'):
                row['t'] += 200
        self.assertProblem(report, 'expected within 300s')

    def test_partial_load_gives_exactly_that_many_replicas(self):
        report = good_report()
        report['scaling']['samples'][-1]['replicas'] = 3
        self.assertProblem(report, 'expected 2')
        report = good_report()
        report['scaling']['samples'][-2]['replicas'] = 3   # overshoots, then settles at 2
        self.assertProblem(report, 'scaled above 2 replicas for 2 load pods')

    def test_missing_phase_fails(self):
        report = good_report()
        report['scaling']['samples'] = [r for r in report['scaling']['samples'] if r['phase'] != 'partial']
        self.assertProblem(report, 'scaling phase "partial" not recorded')

    def test_scaling_needs_ready_replicas_at_the_settled_milestones(self):
        # Review of a5a64d8: every scaling sample Ready=0 passed.
        report = good_report()
        for row in report['scaling']['samples']:
            row['ready'] = 0
        problems = self.problems(report)
        for phase, expected in (('idle', 1), ('burst', 3), ('partial', 2)):
            with self.subTest(phase=phase):
                self.assertIn(f'the {phase} phase ended with 0 Ready, expected {expected}', problems)
        self.assertIn('back at the minimum with 0 Ready, expected at least 1', problems)
        for phase, expected in (('idle', 1), ('burst', 3), ('partial', 2)):
            report = good_report()
            last = [r for r in report['scaling']['samples'] if r['phase'] == phase][-1]
            last['ready'] = expected - 1
            with self.subTest(phase=phase, ready=expected - 1):
                self.assertProblem(report, f'the {phase} phase ended with {expected - 1} Ready')

    def test_readiness_may_lag_while_replicas_start(self):
        report = good_report()
        rows = report['scaling']['samples']
        rows[4]['ready'] = 0                                       # burst ramp
        next(r for r in rows if r['phase'] == 'partial' and r['replicas'] == 2)['ready'] = 1
        self.assertEqual(self.problems(report), [])

    def test_scaling_counts_and_times_must_be_valid(self):
        for field, value in (('ready', None), ('ready', -1), ('ready', True), ('ready', 4),
                             ('ready', 1.0), ('replicas', True), ('t', math.nan), ('t', -5),
                             ('t', math.inf), ('t', False), ('phase', 'other')):
            report = good_report()
            report['scaling']['samples'][1][field] = value
            with self.subTest(field=field, value=value):
                self.assertNotEqual(self.problems(report), [])
        for value in (math.nan, -1, True, '95'):
            report = good_report()
            report['scaling']['drained_at'] = value
            with self.subTest(drained_at=value):
                self.assertProblem(report, 'drained_at')
        report = good_report()
        report['scaling']['load']['partial'] = True
        self.assertProblem(report, 'the partial load True is not a count')
        report = good_report()
        report['scaling']['samples'][2]['t'] = 1
        self.assertProblem(report, 'times do not increase')
        report = good_report()
        report['scaling']['drained_at'] = 30
        self.assertProblem(report, 'not between the last burst sample')

    def test_recovery_times_and_counts_must_be_valid(self):
        # Review of a5a64d8: delete-one recovered_after_s = -100 passed.
        for value in (-100, math.nan, math.inf, -math.inf, True, False, '5'):
            report = good_report()
            find(report, 'delete-one')['recovered_after_s'] = value
            with self.subTest(recovered_after_s=value):
                self.assertProblem(report, 'delete-one: recovered_after_s')
        for key in ('desired', 'ready_after', 'min_ready', 'restarts_before', 'restarts_after'):
            for value in (-1, True, 2.5, None, math.nan):
                report = good_report()
                find(report, 'kill-process')[key] = value
                with self.subTest(key=key, value=value):
                    self.assertProblem(report, f'kill-process: {key}')
        for value in (0, -10, math.nan, True, None):
            report = good_report()
            find(report, 'node-restart')['node_down_s'] = value
            with self.subTest(node_down_s=value):
                self.assertProblem(report, 'node_down_s')
        report = good_report()
        find(report, 'delete-all')['removed'] = None
        self.assertProblem(report, 'delete-all: removed is not a list')

    def test_recovery_must_agree_with_its_samples(self):
        bad_rows = ([], None, [[1.0, 3]], [[1.0, 4, 3]], [[math.nan, 2, 3]], [[-1, 2, 3]],
                    [[1.0, True, 3]], [[2.0, 2, 3], [1.0, 3, 3]])
        for rows in bad_rows:
            report = good_report()
            find(report, 'delete-one')['samples'] = rows
            with self.subTest(samples=rows):
                self.assertNotEqual(self.problems(report), [])
        report = good_report()
        find(report, 'delete-one')['recovered_after_s'] = 3.0        # samples say 5.0
        self.assertProblem(report, 'delete-one: recovered_after_s 3.0 is not the last sample')
        report = good_report()
        find(report, 'delete-one')['samples'][-1][1] = 2              # never all Ready
        self.assertProblem(report, 'is not the last sample')
        report = good_report()
        find(report, 'delete-one')['ready_after'] = 2
        self.assertProblem(report, 'ready_after 2 but the last sample has 3 Ready')
        report = good_report()
        find(report, 'delete-one')['pods_after'].pop()
        self.assertProblem(report, '2 pods listed after, ready_after 3')
        report = good_report()
        find(report, 'delete-all')['min_ready'] = 2                  # samples go down to 0
        self.assertProblem(report, 'delete-all: min_ready 2 but the samples go down to 0')

    def test_evidence_from_other_bounds_is_stale(self):
        report = good_report()
        self.assertTrue(any('run the live check again' in p
                            for p in recovery.evaluate(report, {**BOUNDS, 'max': 4})))

    def test_status_must_match_the_samples(self):
        report = good_report()
        report['status'] = 'FAIL'
        self.assertIn("the recorded status 'FAIL' does not match the samples", self.problems(report))
        report = good_report()
        find(report, 'delete-one')['recovered_after_s'] = None
        self.assertTrue(any('recorded status' in p for p in self.problems(report)))


class DocumentTests(unittest.TestCase):
    LIMITS = ('## Limitations\n\nEverything runs on one physical host. A node, disk, power or '
              'network failure stops every replica at once.\n')

    def problems(self, text):
        return recovery.check_documents({'doc.md': text})

    def test_repository_documents_state_limits_without_claiming_ha(self):
        texts = {str(p.relative_to(ROOT)): p.read_text(encoding='utf-8') for p in recovery.DOCUMENTS}
        self.assertEqual(recovery.check_documents(texts), [])

    def test_minimal_limitations_pass(self):
        self.assertEqual(self.problems('# S04-02\n\n' + self.LIMITS), [])

    def test_limitations_section_is_required(self):
        self.assertTrue(any('needs a "Limitations" section' in p for p in self.problems('# S04-02\n\nok\n')))
        self.assertTrue(any('missing' in p for p in recovery.check_documents({'x.md': None})))

    def test_each_failure_domain_is_named(self):
        for word in ('disk', 'power', 'network'):
            with self.subTest(word=word):
                text = self.LIMITS.replace(f' {word}', '').replace(f'{word} ', '')
                self.assertTrue(any(f'cover {word}' in p for p in self.problems(text)), self.problems(text))
        text = self.LIMITS.replace('one physical host', 'the laptop')
        self.assertTrue(any('one physical host' in p for p in self.problems(text)))

    def test_ha_claims_are_rejected(self):
        for claim in ('The platform is highly available.', 'Three replicas provide high availability.',
                      'This gives HA for recognition.', 'The cluster is a highly-available setup.'):
            with self.subTest(claim=claim):
                self.assertTrue(any('claims HA' in p for p in self.problems(self.LIMITS + '\n' + claim + '\n')))

    def test_a_negation_elsewhere_in_the_sentence_does_not_cancel_the_claim(self):
        for claim in ('CIRRUS is highly available but not resilient against network failure.',
                      'The cluster is highly available, although the disk is not replicated.',
                      'Replicas do not restart instantly; the platform is highly available.',
                      'Replicas do not provide HA, but the cluster is highly available.',
                      'Not every pod restarts, yet the service provides high availability.',
                      'No downtime was seen in the test because three replicas provide HA.',
                      'Whether pods restart or not, it is highly available.'):
            with self.subTest(claim=claim):
                self.assertTrue(any('claims HA' in p for p in self.problems(self.LIMITS + '\n' + claim + '\n')))

    def test_negated_ha_statements_are_allowed(self):
        for statement in ('The setup is not highly available.', 'Replicas do not provide HA here.',
                          'One host cannot provide high availability.', 'No single node is highly available.',
                          'Three replicas on one host do not provide HA, and the disk is shared.'):
            with self.subTest(statement=statement):
                self.assertEqual(self.problems(self.LIMITS + '\n' + statement + '\n'), [])


if __name__ == '__main__':
    unittest.main()
