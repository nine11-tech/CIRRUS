"""S03-24: the burst evidence checker over a synthetic capture and its failure cases."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.checks import burst_evidence as burst

RELEASE_CLI = burst.ROOT / 'scripts/checks/release_acceptance.py'
COMPLETE_REPORT = burst.ROOT / 'tests/fixtures/release-acceptance/complete.json'


def capture():
    return json.loads(burst.CAPTURE.read_text(encoding='utf-8'))


class BurstEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.capture = capture()

    def problems(self):
        return burst.check(self.capture)[0]

    def assertFails(self, expected):
        problems = self.problems()
        self.assertTrue(any(expected in p for p in problems), problems)

    def test_the_fixture_passes_and_reconciles_every_photo(self):
        problems, record, summary = burst.check(self.capture)
        self.assertEqual(problems, [])
        self.assertEqual((summary['submitted'], summary['completed'], summary['lost'],
                          summary['failed_or_dlq'], summary['duplicates']), (36, 36, 0, 0, 1))
        self.assertEqual(record['replica_cap'], 3)
        self.assertEqual(record['samples'][0], {'lag': 0, 'replicas': 1})
        self.assertEqual(len(record['samples']), len(self.capture['samples']))

    def test_the_fixture_matches_the_reviewed_manifest_and_golden_csv(self):
        self.assertEqual(self.capture['scaler'], burst.reviewed_scaler())
        self.assertEqual(self.capture['export_sha256'], burst.golden_sha256())

    def test_the_record_passes_the_release_verifier(self):
        record = burst.check(self.capture)[1]
        report = json.loads(COMPLETE_REPORT.read_text(encoding='utf-8'))
        report['burst'] = record
        with tempfile.TemporaryDirectory(prefix='cirrus-burst-test-') as folder:
            path = Path(folder) / 'report.json'
            path.write_text(json.dumps(report), encoding='utf-8')
            run = subprocess.run([sys.executable, str(RELEASE_CLI), '--mode', 'fixture', '--report', str(path)],
                                 cwd=burst.ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn('CHECKLIST TEST PASS', run.stdout)

    def test_a_different_scaler_fails(self):
        self.capture['scaler']['max_replicas'] = 4
        self.assertFails('scaler max_replicas is 4; the reviewed ScaledObject has 3')

    def test_more_photos_than_authorized_fail(self):
        self.capture['plan']['photos'] = 35
        self.assertFails('36 photos accepted; the plan authorized 35')

    def test_uploads_faster_than_authorized_fail(self):
        self.capture['plan']['rate_per_minute'] = 30
        self.assertFails('the plan authorized 30/min')

    def test_an_upload_outside_the_window_fails(self):
        self.capture['accepted'][0]['at'] = '2030-01-03T19:00:00Z'
        self.assertFails('an upload was accepted outside the planned window')

    def test_a_repeated_accepted_id_fails(self):
        self.capture['accepted'][1]['photo_id'] = self.capture['accepted'][0]['photo_id']
        self.assertFails('an accepted photo ID appears more than once')

    def test_an_acknowledged_upload_missing_from_photo_stored_fails(self):
        # Attendance answered 201 but its outbox never published: invisible to a Kafka-only count.
        self.capture['published'] = [p for p in self.capture['published'] if p['photo_id'] != 'burst-photo-20']
        self.capture['outcomes'] = [o for o in self.capture['outcomes'] if o['photo_id'] != 'burst-photo-20']
        self.assertFails('1 acknowledged upload(s) never reached photo.stored, e.g. burst-photo-20')
        self.assertFails('1 accepted photo(s) have no terminal outcome (lost), e.g. burst-photo-20')

    def test_a_published_photo_without_an_acknowledged_upload_fails(self):
        self.capture['published'].append({'photo_id': 'never-acknowledged', 'at': '2030-01-03T19:01:10Z'})
        self.assertFails('1 photo.stored record(s) have no acknowledged upload, e.g. never-acknowledged')

    def test_a_repeated_published_id_fails(self):
        self.capture['published'][1]['photo_id'] = self.capture['published'][0]['photo_id']
        self.assertFails('a published photo ID appears more than once')

    def test_sampling_that_ends_before_the_workload_fails(self):
        # Each event stays inside the plan and the timeout; only the sampling stops too early.
        last = self.capture['samples'][-1]['at']
        self.assertEqual(last, '2030-01-03T19:04:00Z')
        for name, what in (('accepted', 'upload'), ('published', 'publication'), ('outcomes', 'outcome')):
            with self.subTest(what=what):
                self.capture = capture()
                self.capture[name][-1]['at'] = '2030-01-03T19:04:01Z'
                problems = self.problems()
                self.assertIn(f'sampling ended at 19:04:00, before the last {what} at 19:04:01', problems)
                self.assertEqual(len(problems), 1, problems)

    def test_sampling_that_ends_with_the_last_event_passes(self):
        self.capture['outcomes'][-1]['at'] = self.capture['samples'][-1]['at']
        self.assertEqual(self.problems(), [])

    def test_no_baseline_fails(self):
        self.capture['samples'] = self.capture['samples'][3:]
        self.assertFails('no baseline')

    def test_a_baseline_that_is_not_idle_fails(self):
        for change, message in (({'lag': 3}, 'got lag 3 with 1'), ({'ready_replicas': 2}, 'got lag 0 with 2')):
            with self.subTest(change=change):
                self.capture = capture()
                self.capture['samples'][0].update(change)
                self.assertFails(f'baseline must be lag 0 with 1 Ready replica(s), {message}')

    def test_lag_rising_again_after_the_drain_fails(self):
        self.capture['samples'][-1]['lag'] = 5
        self.assertFails('lag did not return to zero')

    def test_a_lag_below_the_threshold_is_not_a_burst(self):
        for s in self.capture['samples']:
            s['lag'] = min(s['lag'], 10)
        self.assertFails('lag never rose above the threshold 10; not a burst')

    def test_replicas_that_never_rise_fail(self):
        for s in self.capture['samples']:
            s['ready_replicas'] = 1
        self.assertFails('Ready replicas did not rise while lag was queued')

    def test_replicas_rising_only_after_the_drain_fail(self):
        for s in self.capture['samples']:
            s['ready_replicas'] = 1 if s['lag'] else s['ready_replicas']
        self.assertFails('Ready replicas did not rise while lag was queued')

    def test_replicas_above_the_cap_fail(self):
        self.capture['samples'][6]['ready_replicas'] = 4
        self.assertFails('4 Ready replicas at 19:01:30, above the cap 3')

    def test_lag_that_never_drains_fails(self):
        for s in self.capture['samples'][9:]:
            s['lag'] = 2
        self.assertFails('lag did not return to zero')

    def test_a_drain_after_the_timeout_fails(self):
        self.capture['plan']['timeout_seconds'] = 90
        self.assertFails('after the 90 s timeout')

    def test_a_gap_in_the_samples_fails(self):
        del self.capture['samples'][4:9]
        self.assertFails('a gap between samples exceeds 60 s')

    def test_samples_out_of_order_fail(self):
        samples = self.capture['samples']
        samples[4]['at'], samples[5]['at'] = samples[5]['at'], samples[4]['at']
        self.assertFails('sample times must increase')

    def test_a_lost_photo_fails(self):
        self.capture['outcomes'] = [o for o in self.capture['outcomes'] if o['photo_id'] != 'burst-photo-12']
        self.assertFails('1 accepted photo(s) have no terminal outcome (lost), e.g. burst-photo-12')
        self.assertIsNone(burst.check(self.capture)[1])

    def test_a_dead_lettered_photo_fails(self):
        self.capture['outcomes'] = [dict(o, outcome='dlq') if o['photo_id'] == 'burst-photo-30' else o
                                    for o in self.capture['outcomes']]
        self.assertFails('1 photo(s) failed or went to the DLQ, e.g. burst-photo-30')

    def test_conflicting_outcomes_fail(self):
        self.capture['outcomes'].append({'photo_id': 'burst-photo-03', 'outcome': 'failed',
                                         'at': '2030-01-03T19:02:00Z'})
        self.assertFails('1 photo(s) have conflicting outcomes, e.g. burst-photo-03')

    def test_an_outcome_for_an_unknown_photo_fails(self):
        self.capture['outcomes'].append({'photo_id': 'not-in-the-burst', 'outcome': 'completed',
                                         'at': '2030-01-03T19:02:00Z'})
        self.assertFails('1 outcome(s) for photos that were not accepted, e.g. not-in-the-burst')

    def test_a_late_outcome_fails(self):
        self.capture['outcomes'][-1]['at'] = '2030-01-03T19:20:00Z'
        self.assertFails('1 outcome(s) arrived after the timeout')

    def test_a_repeated_completion_is_counted_not_lost(self):
        self.capture['outcomes'].append(copy.deepcopy(self.capture['outcomes'][0]))
        problems, record, summary = burst.check(self.capture)
        self.assertEqual(problems, [])
        self.assertEqual((summary['duplicates'], record['completed_jobs']), (2, 36))

    # Faceless synthetic photos: the worker publishes "incomplete" (no face found) for each one.
    def faceless(self, outcome='incomplete'):
        self.capture['plan']['expected_outcome'] = 'incomplete'
        self.capture['outcomes'] = [dict(o, outcome=outcome) for o in self.capture['outcomes']]

    def test_a_faceless_burst_passes_when_the_plan_expects_incomplete(self):
        self.faceless()
        problems, record, summary = burst.check(self.capture)
        self.assertEqual(problems, [])
        self.assertEqual((summary['expected'], summary['completed'], summary['incomplete'], summary['lost'],
                          summary['failed_or_dlq']), ('incomplete', 0, 36, 0, 0))
        self.assertEqual((record['submitted_jobs'], record['completed_jobs'], record['lost_jobs']), (36, 36, 0))

    def test_the_faceless_record_passes_the_release_verifier(self):
        self.faceless()
        record = burst.check(self.capture)[1]
        report = json.loads(COMPLETE_REPORT.read_text(encoding='utf-8'))
        report['burst'] = record
        with tempfile.TemporaryDirectory(prefix='cirrus-burst-test-') as folder:
            path = Path(folder) / 'report.json'
            path.write_text(json.dumps(report), encoding='utf-8')
            run = subprocess.run([sys.executable, str(RELEASE_CLI), '--mode', 'fixture', '--report', str(path)],
                                 cwd=burst.ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_incomplete_outcomes_fail_when_the_plan_expects_completed(self):
        # The rehearsal of #61: faceless photos checked against the default plan.
        self.capture['outcomes'] = [dict(o, outcome='incomplete') for o in self.capture['outcomes']]
        self.assertFails('36 photo(s) ended "incomplete"; the plan expects "completed" for every photo')
        self.assertEqual(burst.check(self.capture)[2]['incomplete'], 36)
        self.assertIsNone(burst.check(self.capture)[1])

    def test_one_incomplete_photo_fails_a_completed_plan(self):
        self.capture['outcomes'] = [dict(o, outcome='incomplete') if o['photo_id'] == 'burst-photo-07' else o
                                    for o in self.capture['outcomes']]
        self.assertFails('1 photo(s) ended "incomplete"; the plan expects "completed" for every photo, '
                         'e.g. burst-photo-07')

    def test_a_completed_photo_fails_a_faceless_plan(self):
        self.faceless()
        self.capture['outcomes'] = [dict(o, outcome='completed') if o['photo_id'] == 'burst-photo-11' else o
                                    for o in self.capture['outcomes']]
        self.assertFails('1 photo(s) ended "completed"; the plan expects "incomplete" for every photo, '
                         'e.g. burst-photo-11')

    def test_failures_and_losses_still_fail_a_faceless_plan(self):
        cases = (
            ('dlq', '1 photo(s) failed or went to the DLQ, e.g. burst-photo-30'),
            ('failed', '1 photo(s) failed or went to the DLQ, e.g. burst-photo-30'),
            (None, '1 accepted photo(s) have no terminal outcome (lost), e.g. burst-photo-30'),
        )
        for outcome, message in cases:
            with self.subTest(outcome=outcome):
                self.capture = capture()
                self.faceless()
                rows = self.capture['outcomes']
                self.capture['outcomes'] = ([o for o in rows if o['photo_id'] != 'burst-photo-30'] if outcome is None
                                            else [dict(o, outcome=outcome) if o['photo_id'] == 'burst-photo-30'
                                                  else o for o in rows])
                self.assertFails(message)
                self.assertIsNone(burst.check(self.capture)[1])

    def test_incomplete_and_completed_for_one_photo_conflict(self):
        self.faceless()
        self.capture['outcomes'].append({'photo_id': 'burst-photo-03', 'outcome': 'completed',
                                         'at': '2030-01-03T19:02:00Z'})
        self.assertFails('1 photo(s) have conflicting outcomes, e.g. burst-photo-03')

    def test_a_faceless_plan_still_needs_lag_above_the_threshold(self):
        self.faceless()
        for s in self.capture['samples']:
            s['lag'] = min(s['lag'], 1)
        self.assertFails('lag never rose above the threshold 10; not a burst')

    def test_an_automatic_finalization_fails(self):
        self.capture['finalized_sessions'] = ['burst-session-1']
        self.assertFails('finalization must wait for a human reviewer')

    def test_an_export_other_than_the_golden_csv_fails(self):
        self.capture['export_sha256'] = '0' * 64
        self.assertFails('the reviewed export SHA-256 is not the golden CSV')

    def test_unreadable_captures_are_refused(self):
        cases = (
            (('schema_version',), 1, 'schema_version must be 2'),
            (('published', 0, 'at'), '19:00', 'published[0].at must be a UTC time'),
            (('origin',), 'laptop', 'origin must be one of'),
            (('commit',), 'abc', 'full 40-character candidate commit'),
            (('plan', 'started_at'), '2030-01-03 19:00', 'must be a UTC time'),
            (('samples', 0, 'lag'), -1, 'samples[0].lag must be at least 0'),
            (('samples', 0, 'lag'), True, 'samples[0].lag must be int'),
            (('outcomes', 0, 'outcome'), 'done', 'outcomes[0].outcome must be one of'),
            (('plan', 'expected_outcome'), 'failed', 'plan.expected_outcome must be one of completed, incomplete'),
            (('plan', 'expected_outcome'), 'dlq', 'plan.expected_outcome must be one of completed, incomplete'),
            (('accepted', 0, 'photo_id'), 'a b', 'accepted[0].photo_id must be a plain identifier'),
        )
        for path, value, message in cases:
            with self.subTest(path=path):
                broken = capture()
                target = broken
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
                with self.assertRaises(burst.Unreadable) as raised:
                    burst.check(broken)
                self.assertIn(message, str(raised.exception))
        broken = capture()
        del broken['finalized_sessions']
        with self.assertRaisesRegex(burst.Unreadable, 'capture is missing finalized_sessions'):
            burst.check(broken)

    def test_cli_exit_codes(self):
        def run(path, *extra):
            return subprocess.run([sys.executable, '-B', str(burst.ROOT / 'scripts/checks/burst_evidence.py'),
                                   '--capture', str(path), *extra], cwd=burst.ROOT, capture_output=True,
                                  text=True, check=False, env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
        with tempfile.TemporaryDirectory(prefix='cirrus-burst-cli-') as folder:
            folder = Path(folder)
            out = folder / 'record.json'
            good = run(burst.CAPTURE, '--record', str(out))
            self.assertEqual(good.returncode, 0, good.stdout)
            self.assertIn('PASS (synthetic fixture', good.stdout)
            self.assertEqual(json.loads(out.read_text())['submitted_jobs'], 36)
            bad = capture()
            bad['finalized_sessions'] = ['s1']
            (folder / 'bad.json').write_text(json.dumps(bad))
            failed = run(folder / 'bad.json', '--record', str(folder / 'no.json'))
            self.assertEqual(failed.returncode, 1, failed.stdout)
            self.assertFalse((folder / 'no.json').exists())
            (folder / 'junk.json').write_text('{')
            self.assertEqual(run(folder / 'junk.json').returncode, 2)


if __name__ == '__main__':
    unittest.main()
