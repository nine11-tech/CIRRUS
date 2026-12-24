"""S03-05 shared retry policy: bounded attempts, exponential backoff, jitter. Offline, no waiting."""
import math
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/kafka'))
import retry  # noqa: E402

MIDDLE = 0.5  # rand() at 0.5 means no jitter.


class PolicyTests(unittest.TestCase):
    def test_default_is_the_s01_08_proposal_first_delivery_plus_three_retries(self):
        policy = retry.DEFAULT
        self.assertEqual(policy.max_attempts, 4)
        self.assertEqual([policy.delay(n, lambda: MIDDLE) for n in (1, 2, 3)], [1.0, 5.0, 25.0])

    def test_waits_are_capped(self):
        policy = retry.RetryPolicy(max_attempts=6, base_seconds=2, factor=4, max_seconds=20)
        self.assertEqual([policy.delay(n, lambda: MIDDLE) for n in range(1, 6)], [2, 8, 20, 20, 20])

    def test_jitter_moves_each_wait_within_its_fraction(self):
        policy = retry.DEFAULT
        self.assertAlmostEqual(policy.delay(2, lambda: 0.0), 4.0)
        self.assertAlmostEqual(policy.delay(2, lambda: 1.0), 6.0)
        no_jitter = retry.RetryPolicy(jitter=0)
        self.assertEqual(no_jitter.delay(2, lambda: 0.0), 5.0)

    def test_no_wait_follows_the_last_attempt(self):
        for n in (0, 4, 5):
            with self.subTest(n=n), self.assertRaises(ValueError):
                retry.DEFAULT.delay(n)

    def test_unsafe_settings_are_refused(self):
        bad = [{'max_attempts': 0}, {'max_attempts': 11}, {'max_attempts': True}, {'max_attempts': 2.0},
               {'base_seconds': -1}, {'base_seconds': float('nan')}, {'base_seconds': 31},
               {'factor': 0.5}, {'factor': float('inf')}, {'max_seconds': 0.5}, {'max_seconds': 31},
               {'jitter': -0.1}, {'jitter': 0.6}, {'jitter': '0.2'}]
        for settings in bad:
            with self.subTest(settings), self.assertRaises(ValueError):
                retry.RetryPolicy(**settings)


class BudgetTests(unittest.TestCase):
    """The cumulative retry time, jitter and blocking operations included (S03-05 review)."""

    def test_the_default_waits_at_most_37_2_s(self):
        self.assertAlmostEqual(retry.DEFAULT.worst_case_wait(), (1 + 5 + 25) * 1.2)
        self.assertAlmostEqual(retry.DEFAULT.worst_case_seconds(30), 4 * 30 + 37.2)
        self.assertEqual(retry.NO_RETRY.worst_case_wait(), 0)

    def test_settings_each_in_range_but_too_long_together_are_refused(self):
        for settings in ({'max_attempts': 10, 'base_seconds': 30, 'max_seconds': 30, 'jitter': 0.5},
                         {'max_attempts': 10, 'base_seconds': 30, 'max_seconds': 30, 'jitter': 0},
                         {'max_attempts': 6, 'base_seconds': 30, 'max_seconds': 30, 'jitter': 0.5}):
            with self.subTest(settings), self.assertRaisesRegex(ValueError, 'at most 120 s'):
                retry.RetryPolicy(**settings)

    def test_the_largest_accepted_policy_stays_within_the_wait_budget(self):
        policy = retry.RetryPolicy(max_attempts=5, base_seconds=20, factor=1, max_seconds=20, jitter=0.5)
        self.assertEqual(policy.worst_case_wait(), 120)

    def test_the_jitter_bound_is_never_exceeded(self):
        policy = retry.RetryPolicy(max_attempts=5, base_seconds=2, factor=3, max_seconds=30, jitter=0.4)
        top = sum(policy.delay(n, lambda: 1.0) for n in range(1, policy.max_attempts))
        self.assertAlmostEqual(top, policy.worst_case_wait())

    def test_the_poll_interval_covers_every_step_with_headroom(self):
        steps = ((retry.DEFAULT, 30), (retry.DEFAULT, 30))
        worst = 2 * (4 * 30 + 37.2) + 10
        self.assertEqual(retry.poll_interval_ms(*steps, fixed_seconds=10), math.ceil(worst * 1.5 * 1000))
        self.assertEqual(retry.poll_interval_ms((retry.NO_RETRY, 1)), retry.DEFAULT_POLL_INTERVAL_MS)

    def test_a_budget_past_the_ceiling_is_refused(self):
        slow = retry.RetryPolicy(max_attempts=10, base_seconds=1, factor=2, max_seconds=12, jitter=0.2)
        with self.assertRaisesRegex(ValueError, 'max.poll.interval.ms'):
            retry.poll_interval_ms((slow, 60), (slow, 60), (slow, 60))

    def test_bad_operation_times_are_refused(self):
        for seconds in (-1, float('nan'), float('inf'), True, '30', 601):
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                retry.DEFAULT.worst_case_seconds(seconds)


class AttemptTests(unittest.TestCase):
    def run_attempts(self, failures, policy=retry.DEFAULT, error=None):
        calls, waits, retries = [], [], []

        def operation(n):
            calls.append(n)
            if len(calls) <= failures:
                raise error or retry.Transient('synthetic outage')
            return 'ok'
        result = retry.attempt(operation, policy, sleep=waits.append, rand=lambda: MIDDLE,
                               on_retry=lambda n, e, seconds: retries.append((n, seconds)))
        return result, calls, waits, retries

    def test_success_first_time_does_not_wait(self):
        result, calls, waits, _ = self.run_attempts(0)
        self.assertEqual(result, retry.Done('ok', 1))
        self.assertEqual((calls, waits), ([1], []))

    def test_success_after_transient_failures_reports_the_attempt(self):
        result, calls, waits, retries = self.run_attempts(2)
        self.assertEqual(result, retry.Done('ok', 3))
        self.assertEqual(calls, [1, 2, 3])
        self.assertEqual(waits, [1.0, 5.0])
        self.assertEqual(retries, [(1, 1.0), (2, 5.0)])

    def test_exhaustion_reports_the_real_count_and_the_cause_code(self):
        result, calls, waits, _ = self.run_attempts(10, error=retry.Transient('down', 'retry_exhausted'))
        self.assertIsInstance(result, retry.Exhausted)
        self.assertEqual((result.attempts, result.failure_code), (4, 'retry_exhausted'))
        self.assertEqual(calls, [1, 2, 3, 4])
        self.assertEqual(waits, [1.0, 5.0, 25.0])  # No wait after the last attempt.

    def test_no_retry_policy_tries_once(self):
        result, calls, waits, _ = self.run_attempts(1, retry.NO_RETRY)
        self.assertEqual((result.attempts, result.failure_code), (1, 'dependency_unavailable'))
        self.assertEqual((calls, waits), ([1], []))

    def test_other_errors_are_raised_at_once(self):
        with self.assertRaises(KeyError):
            self.run_attempts(1, error=KeyError('bug'))

    def test_the_transient_predicate_decides(self):
        calls = []

        def operation(n):
            calls.append(n)
            raise ConnectionError('synthetic')
        result = retry.attempt(operation, retry.RetryPolicy(max_attempts=2), sleep=lambda s: None,
                               transient=lambda e: isinstance(e, ConnectionError))
        self.assertEqual((result.attempts, result.failure_code, calls), (2, 'dependency_unavailable', [1, 2]))


if __name__ == '__main__':
    unittest.main()
