import importlib.util
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "architecture_plan", ROOT / "scripts/checks/architecture_plan.py"
)
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)


class ArchitecturePlanTests(unittest.TestCase):
    def setUp(self):
        self.plan = json.loads(checks.PLAN.read_text())

    def validate(self, plan):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "plan.json"
            path.write_text(json.dumps(plan))
            return checks.validate(path)

    def test_repository_plan_is_complete_and_within_budget(self):
        self.assertEqual(checks.validate(), [])

    def test_missing_component_is_rejected(self):
        plan = deepcopy(self.plan)
        plan["components"] = [item for item in plan["components"] if item["name"] != "Swift"]
        self.assertTrue(any("missing components: Swift" in error for error in self.validate(plan)))

    def test_ram_overcommit_and_insufficient_headroom_are_rejected(self):
        plan = deepcopy(self.plan)
        plan["guests"][2]["ram_gib"] += 2
        plan["host"]["reserved_headroom_ram_gib"] = 4
        errors = self.validate(plan)
        self.assertTrue(any("RAM budget" in error for error in errors))
        self.assertIn("reserved RAM headroom must be at least 15%", errors)

    def test_deployment_claim_and_incomplete_classification_are_rejected(self):
        plan = deepcopy(self.plan)
        plan["status"] = "deployed"
        plan["components"][0]["reason"] = ""
        errors = self.validate(plan)
        self.assertIn("plan must not claim deployment evidence", errors)
        self.assertTrue(any("incomplete component classification" in error for error in errors))


if __name__ == "__main__":
    unittest.main()
