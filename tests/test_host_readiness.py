import copy
import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("host_preflight", ROOT / "scripts/checks/preflight.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
FIXTURES = ROOT / "tests/fixtures/host-readiness"
BUDGET = json.loads((ROOT / "config/host-readiness-budget.json").read_text())
CAPABLE = json.loads((FIXTURES / "capable.json").read_text())


def blocked(result):
    return {item["name"] for item in result["checks"] if item["status"] == "BLOCK"}


class HostReadinessTests(unittest.TestCase):
    def test_capable_profile_is_ready_and_uses_physical_backing_limit(self):
        result = probe.evaluate(copy.deepcopy(CAPABLE), BUDGET)
        self.assertEqual(result["status"], "READY")
        self.assertEqual(result["storage"]["effective_free_gib"], 114)
        self.assertEqual({item["status"] for item in result["checks"]}, {"PASS"})
        self.assertIn("less than 25% margin", " ".join(result["warnings"]))

    def test_undersized_profile_blocks_required_capacities(self):
        result = probe.evaluate(probe.load_json(FIXTURES / "undersized.json"), BUDGET)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertTrue({"vcpu_budget", "ram_budget", "current_ram_headroom", "disk_budget",
                         "nested_virtualization"}.issubset(blocked(result)))

    def test_missing_physical_capacity_blocks_thin_provisioned_profile(self):
        profile = copy.deepcopy(CAPABLE)
        profile["physical_backing_free_gib"] = None
        result = probe.evaluate(profile, BUDGET)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertTrue({"physical_storage_known", "disk_budget"}.issubset(blocked(result)))

    def test_missing_or_unmeasurable_data_path_blocks(self):
        profile = copy.deepcopy(CAPABLE)
        profile["data_path_exists"] = False
        profile["data_path_free_gib"] = None
        result = probe.evaluate(profile, BUDGET)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertTrue({"devstack_data_path", "disk_budget"}.issubset(blocked(result)))

    def test_saved_capacity_must_match_effective_data_path(self):
        profile = copy.deepcopy(CAPABLE)
        profile["data_path"] = "/tmp/other-filesystem"
        result = probe.evaluate(profile, BUDGET)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertTrue({"devstack_data_path_binding", "devstack_data_path",
                         "disk_budget"}.issubset(blocked(result)))

    def test_planned_nova_reservation_must_leave_headroom(self):
        budget = copy.deepcopy(BUDGET)
        budget["nova_guest_reserved_memory_mib"] = 25000
        result = probe.evaluate(copy.deepcopy(CAPABLE), budget)
        self.assertIn("planned_ram_headroom", blocked(result))

    def test_available_memory_cannot_exceed_total_memory(self):
        profile = copy.deepcopy(CAPABLE)
        profile["memory_available_mib"] = profile["memory_total_mib"] + 1
        with self.assertRaisesRegex(ValueError, "cannot exceed"):
            probe.evaluate(profile, BUDGET)

    def test_wsl_profile_is_not_a_supported_designated_host(self):
        profile = copy.deepcopy(CAPABLE)
        profile["wsl"] = True
        result = probe.evaluate(profile, BUDGET)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("wsl", blocked(result))

    def test_kvm_device_and_flags_are_insufficient_without_successful_probe(self):
        profile = copy.deepcopy(CAPABLE)
        profile["kvm_usable"] = False
        result = probe.evaluate(profile, BUDGET)
        self.assertIn("nested_virtualization", blocked(result))

    def test_live_kvm_probe_requires_successful_api_and_vm_creation(self):
        failed = subprocess.CompletedProcess([], 1)
        with mock.patch.object(probe.Path, "exists", return_value=True), \
                mock.patch.object(probe.os, "access", return_value=True), \
                mock.patch.object(probe.subprocess, "run", return_value=failed) as run:
            present, accessible, usable, detail = probe._kvm_probe(["svm"])
        self.assertTrue(present)
        self.assertFalse(accessible)
        self.assertFalse(usable)
        self.assertIn("KVM API", detail)
        self.assertEqual(run.call_args.kwargs["timeout"], 5)
        self.assertIn("KVM_CREATE_VM", run.call_args.args[0][2])

    def test_live_collection_does_not_round_storage_into_a_pass(self):
        gib = 1024 ** 3
        usage = shutil._ntuple_diskusage(total=200 * gib, used=(200 - 99.999) * gib,
                                         free=99.999 * gib)
        memory = {"MemTotal": 32000 * 1024 ** 2, "MemAvailable": 20000 * 1024 ** 2}
        with mock.patch.object(probe.Path, "is_dir", return_value=True), \
                mock.patch.object(probe.shutil, "disk_usage", return_value=usage), \
                mock.patch.object(probe, "_meminfo", return_value=memory), \
                mock.patch.object(probe, "_virtualization_flags", return_value=["svm"]), \
                mock.patch.object(probe, "_kvm_probe", return_value=(True, True, True, "functional")), \
                mock.patch.object(probe.Path, "exists", return_value=True):
            profile = probe.collect("/opt/stack/data", storage_backing_type="physical")
        result = probe.evaluate(profile, BUDGET)
        self.assertEqual(result["storage"]["data_path_free_gib"], 100.0)
        self.assertIn("disk_budget", blocked(result))

    def test_exact_capacity_boundaries_pass(self):
        profile = copy.deepcopy(CAPABLE)
        profile["vcpu_count"] = BUDGET["minimum_vcpus"]
        profile["memory_total_mib"] = BUDGET["minimum_memory_mib"]
        profile["memory_available_mib"] = BUDGET["minimum_memory_mib"] * 0.15
        profile["data_path_free_gib"] = BUDGET["minimum_effective_free_disk_gib"]
        profile["physical_backing_free_gib"] = BUDGET["minimum_effective_free_disk_gib"]
        budget = copy.deepcopy(BUDGET)
        budget["control_plane_reserved_memory_mib"] = 9500
        budget["nova_guest_reserved_memory_mib"] = 16000
        self.assertEqual(probe.evaluate(profile, budget)["status"], "READY")

    def test_invalid_and_incomplete_profiles_fail_with_controlled_errors(self):
        cases = []
        missing = copy.deepcopy(CAPABLE)
        missing.pop("memory_total_mib")
        cases.append(missing)
        wrong_type = copy.deepcopy(CAPABLE)
        wrong_type["vcpu_count"] = "eight"
        cases.append(wrong_type)
        nonfinite = copy.deepcopy(CAPABLE)
        nonfinite["data_path_free_gib"] = float("nan")
        cases.append(nonfinite)
        bad_flags = copy.deepcopy(CAPABLE)
        bad_flags["virtualization_flags"] = ["unknown"]
        cases.append(bad_flags)
        nested_flags = copy.deepcopy(CAPABLE)
        nested_flags["virtualization_flags"] = [{"flag": "svm"}]
        cases.append(nested_flags)
        nested_kernel = copy.deepcopy(CAPABLE)
        nested_kernel["kernel"] = {"internal_password": "must-not-appear"}
        cases.append(nested_kernel)
        wrong_wsl = copy.deepcopy(CAPABLE)
        wrong_wsl["wsl"] = "false"
        cases.append(wrong_wsl)
        for profile in cases:
            with self.subTest(profile=profile), self.assertRaises(ValueError):
                probe.evaluate(profile, BUDGET)

    def test_report_uses_allowlist_and_drops_untrusted_extra_fields(self):
        profile = copy.deepcopy(CAPABLE)
        profile["password"] = "must-not-appear"
        profile["tools"]["unexpected-tool"] = True
        with self.assertRaisesRegex(ValueError, "known tool"):
            probe.evaluate(profile, BUDGET)
        profile["tools"].pop("unexpected-tool")
        result = probe.evaluate(profile, BUDGET)
        self.assertNotIn("password", result["observed"])
        self.assertNotIn("must-not-appear", json.dumps(result))

        budget = copy.deepcopy(BUDGET)
        budget["internal_password"] = "budget-must-not-appear"
        result = probe.evaluate(copy.deepcopy(CAPABLE), budget)
        self.assertNotIn("internal_password", result["budget"])
        self.assertNotIn("budget-must-not-appear", json.dumps(result))

    def test_cli_writes_report_and_returns_blocking_status(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "report.json"
            status = probe.main(["--profile", str(FIXTURES / "undersized.json"),
                                 "--output", str(output), "--enforce"])
            self.assertEqual(status, 2)
            self.assertEqual(json.loads(output.read_text())["status"], "BLOCKED")

    def test_cli_blocks_mismatched_saved_path_unless_explicitly_overridden(self):
        with tempfile.TemporaryDirectory() as temp:
            profile = copy.deepcopy(CAPABLE)
            profile["data_path"] = "/tmp/other-filesystem"
            profile_path = Path(temp) / "profile.json"
            profile_path.write_text(json.dumps(profile))
            blocked_output = Path(temp) / "blocked.json"
            status = probe.main(["--profile", str(profile_path), "--output",
                                 str(blocked_output), "--enforce"])
            self.assertEqual(status, 2)
            self.assertIn("devstack_data_path_binding",
                          blocked(json.loads(blocked_output.read_text())))

            override_output = Path(temp) / "override.json"
            status = probe.main(["--profile", str(profile_path), "--data-path",
                                 "/tmp/other-filesystem", "--output", str(override_output),
                                 "--enforce"])
            result = json.loads(override_output.read_text())
            self.assertEqual(status, 0)
            self.assertEqual(result["status"], "READY")
            self.assertEqual(result["budget"]["devstack_data_path"],
                             "/tmp/other-filesystem")

    def test_cli_reports_nested_virtualization_flag_as_controlled_input_error(self):
        with tempfile.TemporaryDirectory() as temp:
            profile = copy.deepcopy(CAPABLE)
            profile["virtualization_flags"] = [{"flag": "svm"}]
            profile_path = Path(temp) / "profile.json"
            profile_path.write_text(json.dumps(profile))
            result = subprocess.run(
                ["python3", str(ROOT / "scripts/checks/preflight.py"), "--profile",
                 str(profile_path), "--budget", str(ROOT / "config/host-readiness-budget.json")],
                check=False, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("virtualization_flags must be a list", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_cli_rejects_oversized_profile_and_budget_numbers_without_traceback(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            cases = []
            profile = copy.deepcopy(CAPABLE)
            profile["vcpu_count"] = 10 ** 400
            profile_path = temp / "profile.json"
            profile_path.write_text(json.dumps(profile))
            cases.append(("--profile", profile_path, "vcpu_count"))

            budget = copy.deepcopy(BUDGET)
            budget["minimum_memory_mib"] = 10 ** 400
            budget_path = temp / "budget.json"
            budget_path.write_text(json.dumps(budget))
            cases.append(("--budget", budget_path, "minimum_memory_mib"))

            for option, path, field in cases:
                args = ["python3", str(ROOT / "scripts/checks/preflight.py"),
                        option, str(path)]
                if option == "--budget":
                    args += ["--profile", str(FIXTURES / "capable.json")]
                result = subprocess.run(args, check=False, capture_output=True, text=True)
                with self.subTest(field=field):
                    self.assertEqual(result.returncode, 2)
                    self.assertIn(field, result.stderr)
                    self.assertNotIn("Traceback", result.stderr)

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
