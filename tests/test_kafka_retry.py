"""S03-05 shared retry policy: bounded attempts, exponential backoff, jitter. Offline, no waiting."""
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
