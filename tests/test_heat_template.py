import importlib.util
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("heat_template", ROOT / "scripts/checks/heat_template.py")
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)


class HeatTemplateTests(unittest.TestCase):
    def setUp(self):
        self.template = checks.load(checks.TEMPLATE)
        self.fixture = checks.load(checks.FIXTURE)

    def test_repository_template_and_fixture_pass(self):
        result = checks.validate()
        self.assertEqual(result["servers"], ["control", "general_worker", "recognition_worker"])
        self.assertEqual(result["lifecycle"], ["CREATE", "NOOP", "UPDATE", "DELETE", "NOOP"])

    def test_every_host_value_must_be_parameterized(self):
        changed = deepcopy(self.template)
        changed["resources"]["control"]["properties"]["image"] = "fixture-image-id"
        self.assertIn("control.image must be parameterized", checks.template_errors(changed, self.fixture))

    def test_hard_coded_ip_is_rejected(self):
        changed = deepcopy(self.template)
        changed["resources"]["control"]["properties"]["networks"] = [{"fixed_ip": "10.20.0.10"}]
        self.assertIn("template contains a hard-coded IPv4 address or range",
                      checks.template_errors(changed, self.fixture))

    def test_missing_parameter_and_output_are_rejected(self):
        fixture = deepcopy(self.fixture)
        del fixture["parameters"]["network_id"]
        fixture["expected_outputs"].remove("network_id")
        errors = checks.template_errors(self.template, fixture)
        self.assertIn("fixture must supply every template parameter exactly once", errors)
        self.assertIn("fixture output contract is incomplete or unexpected", errors)

    def test_lifecycle_actions_are_idempotent(self):
        desired = "1" * 64
        self.assertEqual(checks.lifecycle_action(None, desired), "CREATE")
        self.assertEqual(checks.lifecycle_action(desired, desired), "NOOP")
        self.assertEqual(checks.lifecycle_action("2" * 64, desired), "UPDATE")
        self.assertEqual(checks.lifecycle_action(desired, desired, delete=True), "DELETE")
        self.assertEqual(checks.lifecycle_action(None, desired, delete=True), "NOOP")


if __name__ == "__main__":
    unittest.main()
