import unittest

from scripts.resource_cost import report


SAMPLE = {"observations": [{"workload": "synthetic-upload-10", "component": "swift",
                           "service_model": "IaaS", "unit": "requests", "value": 10,
                           "source": "sample fixture, not a deployment", "source_type": "sample"}],
          "assumptions": [{"component": "swift", "unit": "requests", "rate": 0.02,
                           "currency": "MAD", "basis": "illustrative rate only"}]}


class ResourceCostTests(unittest.TestCase):
    def test_separates_observed_values_from_cost_assumptions(self):
        result = report(SAMPLE)
        self.assertEqual(result["observed"][0]["value"], 10)
        self.assertEqual(result["cost_assumptions"][0]["rate"], 0.02)
        self.assertEqual(result["estimated_costs"][0]["estimate"], 0.2)

    def test_rejects_untraceable_or_invalid_measurements(self):
        for change in ({"source": ""}, {"source_type": "unknown"}, {"service_model": "unknown"}, {"value": float("nan")},
                       {"value": -1}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                report({**SAMPLE, "observations": [{**SAMPLE["observations"][0], **change}]})

    def test_rejects_duplicate_measurements_and_invalid_rates(self):
        with self.assertRaises(ValueError):
            report({**SAMPLE, "observations": SAMPLE["observations"] * 2})
        with self.assertRaises(ValueError):
            report({**SAMPLE, "assumptions": [{**SAMPLE["assumptions"][0], "rate": -1}]})

    def test_rejects_overflowing_estimate_and_duplicate_cost_basis(self):
        huge = {"observations": [{**SAMPLE["observations"][0], "value": 1e308}],
                "assumptions": [{**SAMPLE["assumptions"][0], "rate": 1e308}]}
        with self.assertRaisesRegex(ValueError, "not finite"):
            report(huge)
        duplicate = {**SAMPLE, "assumptions": SAMPLE["assumptions"] + [dict(SAMPLE["assumptions"][0])]}
        with self.assertRaisesRegex(ValueError, "Duplicate cost assumption"):
            report(duplicate)
