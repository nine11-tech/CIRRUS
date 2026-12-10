"""S03-10 deterministic wire replay into the existing test-only workflow.

No Attendance HTTP server, database, Keystone or Kafka broker is simulated as real.
"""
from copy import deepcopy
import csv
import io
import unittest

from attendance_adapter import AcceptanceError
from http_workflow_adapter import Workflow, HttpFailure
from scripts.kafka import events
from test_contracts import checks


class ReplayExportContractTests(unittest.TestCase):
    def setUp(self):
        self.flow = Workflow(checks)
        self.actor = self.flow.credential()
        self.flow.create(self.actor, {k: self.flow.roster[k] for k in (
            'module_id', 'snapshot_id', 'roster_version')})
        self.flow.upload(self.actor, 'synthetic-upload')
        self.flow.deliver_photo(checks.load(checks.FIXTURES / 'kafka/valid/photo.stored.json'))
        self.event = checks.load(checks.FIXTURES / 'kafka/valid/recognition.completed.json')
        examples = self.flow.examples
        self.result = deepcopy(next(e['body'] for e in examples if e['id'] == 'http-91'))
        self.job = deepcopy(next(e['body'] for e in examples if e['id'] == 'job-completed'))
        self.review = deepcopy(next(e['body'] for e in examples
                                    if e['path'].endswith('/reviews') and e['direction'] == 'request'))

    def deliver(self, event=None, offset=0):
        key, value = events.encode('recognition.completed', event or self.event)
        accepted = events.check_record('recognition.completed', key, value, partition=0, offset=offset)
        self.assertIsInstance(accepted, events.Accepted)
        self.flow.receive(accepted.event, self.result, self.job)

    def save(self):
        self.review['expected_revision'] = self.flow.revision
        return self.flow.save(self.actor, self.review, complete=True)

    def finalize(self, saved, actor=None):
        self.flow.finalize(actor or self.actor, saved['review_id'], saved['revision'],
                           reason='Synthetic authorized roll call')

    def denied(self, status, callback, *args, **kwargs):
        with self.assertRaises(HttpFailure) as error:
            callback(*args, **kwargs)
        self.assertEqual(error.exception.status, status)

    def test_wire_redelivery_and_new_event_id_preserve_review_audit_and_csv(self):
        self.deliver()
        saved = self.save()
        self.assertTrue(self.flow.session.draft()['flags'])
        self.finalize(saved)
        before = deepcopy((self.flow.revision, self.flow.session.audit, self.flow.session.final_rows))
        for offset in (0, 1, 2):
            self.deliver(offset=offset)
        self.deliver(dict(self.event, event_id='synthetic-new-delivery'), offset=3)
        self.assertEqual((self.flow.revision, self.flow.session.audit, self.flow.session.final_rows), before)
        actual = self.flow.export(self.actor)
        expected = (checks.ROOT / 'tests/fixtures/attendance/expected-reviewed.csv').read_text()
        self.assertEqual(actual, expected)
        rows = list(csv.DictReader(io.StringIO(actual)))
        roster = self.flow.roster['students']
        self.assertEqual([(r['student_id'], r['student_name']) for r in rows],
                         [(r['student_id'], r['student_name']) for r in roster])
        self.assertEqual(len(rows), len({r['student_id'] for r in rows}))
        self.assertEqual([r['status'] for r in rows], ['P', 'P', 'A', 'P', 'P', 'A'])
        with self.assertRaises(AcceptanceError):
            self.finalize(saved)
        self.assertEqual(self.flow.session.audit, before[1])

    def test_schema_rejection_and_reused_id_leave_state_intact(self):
        self.deliver()
        saved = self.save()
        before = deepcopy((self.flow.revision, self.flow.saved, self.flow.completions))
        for mutate in ('schema_version', 'correlation_id', 'biometric_payload'):
            invalid = deepcopy(self.event)
            if mutate == 'schema_version':
                invalid[mutate] = '2.0.0'
            elif mutate == 'correlation_id':
                del invalid[mutate]
            else:
                invalid['payload']['embeddings'] = [0.0]
            rejected = events.check_record('recognition.completed', b'synthetic-session',
                                           events.compact(invalid), partition=0, offset=10)
            self.assertIsInstance(rejected, events.Rejected)
        changed = deepcopy(self.event)
        changed['occurred_at'] = '2026-01-01T10:02:00Z'
        self.denied(409, self.flow.receive, changed, self.result, self.job)
        self.assertEqual((self.flow.revision, self.flow.saved, self.flow.completions), before)
        self.finalize(saved)

    def test_review_export_and_finalize_require_current_module_authority(self):
        self.deliver()
        for actor, status in ((None, 401), (self.flow.credential('synthetic-other-module'), 403),
                              (self.flow.credential(permissions=('attendance.read',)), 403)):
            self.denied(status, self.flow.save, actor, self.review, complete=True)
            self.denied(status, self.flow.export, actor)
            self.denied(status, self.flow.finalize, actor, 'synthetic-review', self.flow.revision,
                        reason='Synthetic unauthorized attempt')
        self.denied(409, self.flow.finalize, self.actor, 'synthetic-missing-review',
                    self.flow.revision, reason='Synthetic premature attempt')
        self.denied(409, self.flow.export, self.actor)
        saved = self.save()
        self.finalize(saved)
        self.flow.revoke_export_permission(self.actor)
        self.denied(403, self.flow.export, self.actor)

    def test_missing_stale_roster_and_unresolved_flags_fail_without_audit(self):
        flow = Workflow(checks)
        actor = flow.credential()
        selection = {k: flow.roster[k] for k in ('module_id', 'snapshot_id', 'roster_version')}
        self.denied(409, flow.create, actor, dict(selection, roster_version=999))
        flow.official = False
        self.denied(404, flow.discover, actor)
        self.denied(409, flow.create, actor, selection)
        self.assertIsNone(flow.session)
        self.deliver()
        self.review['expected_revision'] = self.flow.revision
        self.review['resolutions'] = []
        with self.assertRaises(AcceptanceError):
            self.save()
        self.assertIsNone(self.flow.saved)
        self.assertEqual(self.flow.session.audit, [])
        self.assertIsNone(self.flow.session.final_rows)
