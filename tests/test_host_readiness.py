import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("host_preflight", ROOT / "scripts/checks/preflight.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
FIXTURES = ROOT / "tests/fixtures/host-readiness"
BUDGET = json.loads((ROOT / "config/host-readiness-budget.json").read_text())


class HostReadinessTests(unittest.TestCase):
    def test_capable_profile_is_ready_and_uses_physical_backing_limit(self):
        result = probe.evaluate(probe.load_json(FIXTURES / "capable.json"), BUDGET)
        self.assertEqual(result["status"], "READY")
        self.assertEqual(result["storage"]["effective_free_gib"], 114)
        self.assertEqual({item["status"] for item in result["checks"]}, {"PASS"})
        self.assertIn("less than 25% margin", " ".join(result["warnings"]))

    def test_undersized_profile_blocks_each_required_capacity(self):
        result = probe.evaluate(probe.load_json(FIXTURES / "undersized.json"), BUDGET)
        blocked = {item["name"] for item in result["checks"] if item["status"] == "BLOCK"}
        self.assertEqual(result["status"], "BLOCKED")
        self.assertTrue({"vcpu_budget", "ram_budget", "ram_headroom", "disk_budget",
                         "nested_virtualization"}.issubset(blocked))

    def test_missing_physical_capacity_warns_about_thin_provisioning(self):
        profile = probe.load_json(FIXTURES / "capable.json")
        profile["physical_backing_free_gib"] = None
        result = probe.evaluate(profile, BUDGET)
        self.assertIn("thin-provisioned", " ".join(result["warnings"]))
        self.assertIn("guest-visible", result["storage"]["basis"])

    def test_cli_writes_report_and_returns_blocking_status(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "report.json"
            status = probe.main(["--profile", str(FIXTURES / "undersized.json"),
                                 "--output", str(output), "--enforce"])
            self.assertEqual(status, 2)
            self.assertEqual(json.loads(output.read_text())["status"], "BLOCKED")

    def test_standalone_copy_accepts_an_explicit_budget(self):
        with tempfile.TemporaryDirectory() as temp:
            script = Path(temp) / "preflight.py"
            shutil.copy2(ROOT / "scripts/checks/preflight.py", script)
            result = subprocess.run(
                ["python3", str(script), "--budget", str(ROOT / "config/host-readiness-budget.json"),
                 "--profile", str(FIXTURES / "capable.json"), "--enforce"],
                check=False, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["status"], "READY")


if __name__ == "__main__":
    unittest.main()
