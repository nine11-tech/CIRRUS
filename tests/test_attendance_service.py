"""S03-01 domain validation using existing synthetic S01-02 fixtures."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from services.attendance.domain import ServiceError, reconcile, verify_roster
from services.attendance.clients import RestClient
from services.attendance.runtime_store import spreadsheet_cell
from services.attendance import runtime_store

FIXTURES = Path(__file__).parent / 'fixtures/attendance'


def fixtures():
    roster = json.loads((FIXTURES / 'official-roster.json').read_text())
    roster.update(roster_version=roster.pop('version'), source_id='synthetic-source',
                  captured_at='2026-01-01T00:00:00Z', official=True, current=True)
    result = json.loads((FIXTURES / 'recognition-cases.json').read_text())['reviewed-example']
    result.update(result_id=result.pop('event_id'), job_id='synthetic-job',
                  photo_id='synthetic-photo', correlation_id='synthetic-trace')
    review = json.loads((FIXTURES / 'review-decisions.json').read_text())
    for key in ('session_id', 'reviewer_id', 'reviewed_at'):
        review.pop(key)
    review['recognition_result_id'] = review.pop('recognition_event_id')
    review['expected_revision'] = 2
    return roster, result, review


class AttendanceDomainTests(unittest.TestCase):
    def setUp(self):
        self.roster, self.result, self.review = fixtures()
        self.session = {k: self.result[k] for k in ('session_id', 'snapshot_id', 'roster_version')}

    def test_factory_rejects_upload_service_without_photo_producer(self):
        from services.attendance import __main__ as cli
        config = {'upload_service': object()}
        with patch.object(cli, 'import_module', return_value=SimpleNamespace(config=lambda: config)), \
                patch.object(sys, 'argv', ['attendance', '--factory', 'synthetic:config']), \
                patch.object(cli, 'attendance_server') as server:
            with self.assertRaises(SystemExit) as error:
                cli.runtime_main()
        self.assertEqual(error.exception.code, 1)
        server.assert_not_called()

    def test_csv_formula_cells_are_neutralized(self):
        for value in ('=1+1', ' +SUM(A1)', '@x', '\ttext', '＝1', '\rtext'):
            with self.subTest(value=value):
                self.assertEqual(spreadsheet_cell(value), "'" + value)
        self.assertEqual(spreadsheet_cell('Synthetic Student'), 'Synthetic Student')

    def test_persistence_rejects_keyless_mutations_before_accessing_database(self):
        for operation in ('createAttendanceSession', 'reconcileAttendance', 'saveAttendanceReviewDraft',
                          'reviewAttendance', 'finalizeAttendance'):
            with self.subTest(operation=operation), self.assertRaises(ServiceError) as error:
                runtime_store.execute(None, {'operationId': operation}, {'session_id': 'synthetic-session'},
                                      {}, None, 'synthetic-project', None, 'synthetic-trace', None)
            self.assertEqual(error.exception.status, 400)

    def test_golden_reconciliation_and_no_automatic_absences(self):
        rows, flags = reconcile(self.result, self.session, self.roster['students'])
        self.assertEqual([r['student_id'] for r in rows], [r['student_id'] for r in self.roster['students']])
        self.assertEqual([r['proposed_status'] for r in rows], [None, 'P', None, None, None, None])
        self.assertEqual(set(flags), {'face-known', 'face-duplicate', 'face-unknown', 'face-ambiguous'})

    def test_invalid_results_are_rejected(self):
        for field, value in [('outcome', 'failed'), ('outcome', 'incomplete'), ('outcome', 'bogus'),
                             ('session_id', 'another'), ('snapshot_id', 'another'), ('roster_version', 2),
                             ('detections', None), ('detections', [self.result['detections'][0]] * 2)]:
            with self.subTest(field=field, value=value):
                result = deepcopy(self.result)
                result[field] = value
                with self.assertRaises(ServiceError):
                    reconcile(result, self.session, self.roster['students'])

    def test_low_confidence_outside_unknown_and_ambiguous_are_flagged(self):
        cases = json.loads((FIXTURES / 'recognition-cases.json').read_text())
        for name in ('low-confidence', 'outside-roster', 'no-faces'):
            value = cases[name]
            result = dict(self.result, detections=value['detections'])
            rows, flags = reconcile(result, self.session, self.roster['students'])
            self.assertTrue(all(r['proposed_status'] is None for r in rows))
            self.assertEqual(flags, [d['detection_id'] for d in value['detections']])

    def test_roster_provenance_and_unique_rows(self):
        requested = {k: self.roster[k] for k in ('module_id', 'snapshot_id', 'roster_version')}
        self.assertEqual(verify_roster(self.roster, requested), self.roster)
        for field, value in [('official', False), ('current', False), ('module_id', 'other'),
                             ('roster_version', 2), ('students', self.roster['students'] * 2)]:
            with self.subTest(field=field), self.assertRaises(ServiceError):
                verify_roster(dict(self.roster, **{field: value}), requested)

    def test_rest_origin_restrictions(self):
        for origin in ('http://students', 'file:///etc/passwd', 'https://students?auth=x'):
            with self.assertRaises(ValueError):
                RestClient(origin, lambda: 'synthetic')

    def test_invalid_upstream_text_fails_before_persistence(self):
        requested = {k: self.roster[k] for k in ('module_id', 'snapshot_id', 'roster_version')}
        for name in ('Synthetic\x00Name', 'Synthetic\ud800Name'):
            roster = deepcopy(self.roster)
            roster['students'][0]['student_name'] = name
            with self.assertRaises(ServiceError):
                verify_roster(roster, requested)
        roster = deepcopy(self.roster)
        roster['students'][0]['student_name'] = r'Synthetic literal \u0000'
        self.assertEqual(verify_roster(roster, requested), roster)
