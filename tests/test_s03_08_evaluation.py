import math
import unittest

from services.recognition.evaluate import choose_threshold


class EvaluationTests(unittest.TestCase):
    def test_selects_measured_tradeoff_with_false_match_priority(self):
        result = choose_threshold([0.8, 0.9], [0.2, 0.4])
        self.assertEqual(result["selected"], {"threshold": 0.6000000000000001,
                                               "false_matches": 0, "misses": 0})
        self.assertTrue(any(row["false_matches"] > 0 for row in result["tradeoff"]))
        self.assertTrue(any(row["misses"] > 0 for row in result["tradeoff"]))

    def test_rejects_missing_or_invalid_scores(self):
        for genuine, impostor in (([], [0.2]), ([0.8], []), ([math.nan], [0.2]),
                                   ([0.8], [math.inf]), ([1.1], [0.2])):
            with self.subTest(genuine=genuine, impostor=impostor), self.assertRaises(ValueError):
                choose_threshold(genuine, impostor)
