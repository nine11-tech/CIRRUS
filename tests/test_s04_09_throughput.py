import unittest

from services.recognition.throughput import evaluate


TARGETS = {"samples": 4, "max_p95_latency_ms": 1000, "min_photos_per_second": 1}


class ThroughputTests(unittest.TestCase):
    def test_frozen_target_pass_and_fail(self):
        self.assertTrue(evaluate([10, 20, 30, 40], 1, TARGETS)["passes_frozen_targets"])
        self.assertFalse(evaluate([10, 20, 30, 1001], 1, TARGETS)["passes_frozen_targets"])
        self.assertFalse(evaluate([10, 20, 30, 40], 5, TARGETS)["passes_frozen_targets"])

    def test_incomplete_or_invalid_sample_fails(self):
        for samples, elapsed in (([10], 1), ([10, 20, 30, 40], 0),
                                 ([10, -1, 30, 40], 1)):
            with self.subTest(samples=samples, elapsed=elapsed), self.assertRaises(ValueError):
                evaluate(samples, elapsed, TARGETS)
