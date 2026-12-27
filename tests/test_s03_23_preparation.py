"""Offline checks for S03-23 resource planning and exact synthetic recovery comparisons."""
from copy import deepcopy
import json
import unittest

from scripts.checks import ha_postgresql, s03_23_budget


def workload(name, kind, memory, cpu):
    return {'kind': kind, 'metadata': {'name': name}, 'spec': {
        **({'replicas': 1} if kind == 'StatefulSet' else {}),
        'template': {'spec': {'nodeSelector': {'cirrus.nine11.tech/pool': 'general'},
                              'containers': [{'name': name, 'resources': {
                                  'requests': {'memory': memory, 'cpu': cpu},
                                  'limits': {'memory': memory, 'cpu': '1'}}}]}}}}


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.docs = [workload('cirrus-postgres', 'StatefulSet', '512Mi', '100m'),
                     workload('cirrus-kafka', 'StatefulSet', '1Gi', '250m'),
                     workload('cirrus-kafka-topics', 'Job', '384Mi', '100m')]
        self.placement = {doc['metadata']['name']: 'general' for doc in self.docs}

    def test_budget_includes_job_and_node_reserve(self):
        problems = s03_23_budget.assess(self.docs, self.placement, {'general': (4096, 2)}, None)
        self.assertTrue(any('memory limits 3712 MiB' in problem for problem in problems), problems)
        self.assertEqual(s03_23_budget.assess(self.docs, self.placement, {'general': (5120, 2)}, None), [])

    def test_missing_or_already_scaled_data_workload_refused(self):
        with self.assertRaises(ValueError):
            s03_23_budget.proposed_docs(self.docs[1:])
        changed = deepcopy(self.docs)
        changed[0]['spec']['replicas'] = 2
        with self.assertRaises(ValueError):
            s03_23_budget.proposed_docs(changed)

    def test_invalid_baseline_is_not_presented_as_ha_budget(self):
        self.docs[-1]['spec']['template']['spec']['nodeSelector'].clear()
        with self.assertRaisesRegex(ValueError, 'baseline placement is invalid'):
            s03_23_budget.assess(self.docs, self.placement, {'general': (8192, 2)}, None)

    def test_parallel_job_and_missing_resources_refused(self):
        self.docs[-1]['spec']['parallelism'] = 2
        with self.assertRaisesRegex(ValueError, 'parallel or scheduled'):
            s03_23_budget.assess(self.docs, self.placement, {'general': (8192, 2)}, None)
        self.docs[-1]['spec']['parallelism'] = 1
        del self.docs[-1]['spec']['template']['spec']['containers'][0]['resources']['limits']['memory']
        with self.assertRaisesRegex(ValueError, 'no memory limit'):
            s03_23_budget.assess(self.docs, self.placement, {'general': (8192, 2)}, None)

    def test_window_keeps_jobs_and_selected_applications(self):
        app = workload('cirrus-app', 'Deployment', '512Mi', '100m')
        docs = self.docs + [app]
        placement = {**self.placement, 'cirrus-app': 'general'}
        window = s03_23_budget.window_docs(s03_23_budget.proposed_docs(docs))
        totals = s03_23_budget.pool_totals(window, {'general': (6144, 2)}, None)
        self.assertEqual(totals['general'][0], 3712)
        kept = s03_23_budget.window_docs(s03_23_budget.proposed_docs(docs), ['cirrus-app'])
        self.assertEqual(s03_23_budget.pool_totals(kept, {'general': (6144, 2)}, None)['general'][0], 4224)
        with self.assertRaisesRegex(ValueError, 'not rendered'):
            s03_23_budget.assess(docs, placement, {'general': (8192, 2)}, None,
                                 window=True, required=['missing'])

    def test_proposal_reads_versioned_overlay(self):
        proposal = s03_23_budget.proposal()
        self.assertEqual(proposal['cirrus-kafka'][0], 3)
        self.assertEqual(proposal['cirrus-kafka'][1]['limits']['memory'], '768Mi')

    def test_reviewers_window_estimate_includes_jobs_and_reservation(self):
        docs = self.docs + [workload('cirrus-migrations', 'Job', '128Mi', '100m'),
                            workload('cirrus-database-roles', 'Job', '128Mi', '100m'),
                            {'kind': 'ConfigMap', 'metadata': {'name': 'cirrus-capacity-reservations'},
                             'data': {'observability': 'pool=general memory=512Mi cpu=100m'}}]
        window = s03_23_budget.window_docs(s03_23_budget.proposed_docs(docs))
        memory, _ = s03_23_budget.pool_totals(window, {'general': (6144, 2)}, None)['general']
        self.assertEqual(memory, 4480)
        self.assertEqual(6144 - 1024 - memory, 640)


class RecoveryComparisonTests(unittest.TestCase):
    def test_exact_synthetic_rows_and_session_required(self):
        frozen = json.loads((ha_postgresql.ROOT / 'tests/fixtures/attendance/official-roster.json').read_text())
        rows = [[student['student_id'], student['student_name'], number]
                for number, student in enumerate(frozen['students'], 1)]
        snapshot = {'session': 's03-23-session', 'snapshot': 's03-23-roster', 'revision': 1, 'roster': rows}
        before = json.dumps(snapshot)
        ha_postgresql.verify_attendance_snapshot(before, before)
        for bad in ('', '{}', json.dumps({**snapshot, 'roster': list(reversed(rows))}),
                    json.dumps({**snapshot, 'revision': 2})):
            with self.subTest(bad=bad), self.assertRaises(AssertionError):
                ha_postgresql.verify_attendance_snapshot(before, bad)
        with self.assertRaises(AssertionError):
            ha_postgresql.verify_attendance_snapshot(json.dumps({**snapshot, 'roster': list(reversed(rows))}),
                                                     json.dumps({**snapshot, 'roster': list(reversed(rows))}))


if __name__ == '__main__':
    unittest.main()
