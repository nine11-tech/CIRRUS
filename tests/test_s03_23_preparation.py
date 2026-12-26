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
