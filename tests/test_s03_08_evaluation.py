import math
import unittest

from services.recognition.evaluate import choose_threshold, cosine_similarity, match_gallery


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

    def test_cosine_similarity_is_normalized_and_bounded(self):
        self.assertAlmostEqual(cosine_similarity((2.0, 0.0), (8.0, 0.0)), 1.0)
        self.assertAlmostEqual(cosine_similarity((1.0, 0.0), (0.0, 1.0)), 0.0)

    def test_gallery_matches_known_identities_and_flags_wrong_or_low_scores(self):
        gallery = ((1.0, 0.0), (0.0, 1.0))
        queries = ((0, (0.9, 0.1)), (1, (0.1, 0.9)), (0, (0.0, 1.0)))
        results = match_gallery(gallery, queries, 0.8)

        self.assertEqual(sum(row["correct"] for row in results), 2)
        self.assertEqual(sum(row["false_match"] for row in results), 1)
        self.assertEqual(sum(row["miss"] for row in results), 0)
        self.assertEqual(results[2]["predicted_identity"], 1)

        rejected = match_gallery(gallery, ((0, (0.9, 0.1)),), 0.999)
        self.assertFalse(rejected[0]["accepted"])
        self.assertTrue(rejected[0]["miss"])
        self.assertIsNone(rejected[0]["predicted_identity"])

    def test_gallery_rejects_invalid_inputs(self):
        for gallery, queries, threshold in (
            ((), ((0, (1.0,)),), 0.5),
            (((0.0, 0.0),), ((0, (1.0,)),), 0.5),
            (((1.0, 0.0),), ((0, (1.0,)),), float("nan")),
            (((1.0, 0.0),), ((0, (1.0, 0.0)),), True),
            (((1.0, 0.0),), ((1, (1.0, 0.0)),), 0.5),
            (((1.0, 0.0),), ((0, (1.0,)),), 0.5),
        ):
            with self.subTest(gallery=gallery, queries=queries, threshold=threshold), self.assertRaises(ValueError):
                match_gallery(gallery, queries, threshold)

        with self.assertRaises(ValueError):
            cosine_similarity((1.0, float("inf")), (1.0, 0.0))
        with self.assertRaises(ValueError):
            match_gallery(((1.0, 0.0),), (), 0.5)

    def test_cosine_remains_correct_for_extreme_finite_magnitudes(self):
        self.assertAlmostEqual(cosine_similarity((1e308, 1e308), (1e308, -1e308)), 0.0)
        self.assertAlmostEqual(cosine_similarity((1e-300, 1e-300), (1e-300, 1e-300)), 1.0)

    def test_unknown_queries_count_false_accepts_and_correct_rejections(self):
        gallery = ((1.0, 0.0),)
        rows = match_gallery(gallery, ((None, (0.0, 1.0)), (None, (1.0, 0.0))), 0.8)
        self.assertTrue(rows[0]['correct_rejection'])
        self.assertFalse(rows[0]['miss'])
        self.assertTrue(rows[1]['false_match'])
        self.assertFalse(rows[1]['correct'])
