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
preflight_spec = importlib.util.spec_from_file_location(
    "preflight", ROOT / "scripts/checks/preflight.py"
)
preflight = importlib.util.module_from_spec(preflight_spec)
preflight_spec.loader.exec_module(preflight)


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
        plan["guests"][2]["ram_gib"] += 4
        plan["host"]["minimum_visible_ram_mib"] = 30000
        errors = self.validate(plan)
        self.assertTrue(any("RAM budget" in error for error in errors))
        self.assertIn("minimum visible RAM must retain at least 15% after planned allocation", errors)

    def test_reduced_protected_reserve_is_rejected(self):
        plan = deepcopy(self.plan)
        plan["host"]["reserved_headroom_ram_gib"] = 4
        self.assertIn(
            "protected RAM reserve must be at least 5 GiB",
            self.validate(plan),
        )

    def test_deployment_claim_and_incomplete_classification_are_rejected(self):
        plan = deepcopy(self.plan)
        plan["status"] = "deployed"
        plan["components"][0]["reason"] = ""
        errors = self.validate(plan)
        self.assertIn("plan must not claim deployment evidence", errors)
        self.assertTrue(any("incomplete component classification" in error for error in errors))

    def test_negative_and_non_numeric_capacity_are_rejected_without_crashing(self):
        for value in (-1, "six", 2.5, True):
            with self.subTest(value=value):
                plan = deepcopy(self.plan)
                plan["guests"][1]["ram_gib"] = value
                self.assertTrue(any("positive whole numbers" in error for error in self.validate(plan)))

    def test_guest_names_roles_and_count_are_fixed(self):
        plan = deepcopy(self.plan)
        plan["guests"].append({"name": "extra", "role": "worker", "ram_gib": 1, "vcpus": 1})
        self.assertTrue(any("exactly the named" in error for error in self.validate(plan)))
        plan = deepcopy(self.plan)
        plan["guests"][1]["role"] = "k3s-server"
        self.assertTrue(any("exactly the named" in error for error in self.validate(plan)))

    def test_control_plane_rejects_application_workloads(self):
        plan = deepcopy(self.plan)
        postgresql = next(item for item in plan["components"] if item["name"] == "PostgreSQL")
        postgresql["placement"] = "cirrus-control"
        self.assertTrue(any("PostgreSQL" in error for error in self.validate(plan)))

    def test_infrastructure_service_model_is_pinned(self):
        plan = deepcopy(self.plan)
        keystone = next(item for item in plan["components"] if item["name"] == "Keystone")
        keystone["model"] = "SaaS"
        self.assertTrue(any("Keystone" in error for error in self.validate(plan)))

    def test_vcpu_reserve_and_physical_capacity_are_enforced(self):
        plan = deepcopy(self.plan)
        plan["host"]["openstack_vm_vcpus"] = 11
        self.assertIn(
            "guest and DevStack vCPU budget exceeds the OpenStack VM allocation",
            self.validate(plan),
        )
        plan = deepcopy(self.plan)
        plan["host"]["physical_cpu_threads"] = 8
        self.assertIn("OpenStack VM vCPUs exceed physical CPU threads", self.validate(plan))

    def test_vm_ram_and_visible_ram_cannot_exceed_backing_capacity(self):
        plan = deepcopy(self.plan)
        plan["host"]["openstack_vm_ram_gib"] = 65
        self.assertIn("OpenStack VM RAM exceeds physical host RAM", self.validate(plan))
        plan = deepcopy(self.plan)
        plan["host"]["minimum_visible_ram_mib"] = 40000
        self.assertIn(
            "minimum visible RAM exceeds the configured OpenStack VM RAM",
            self.validate(plan),
        )

    def test_protected_reserve_and_minimum_capacity(self):
        plan = deepcopy(self.plan)
        plan["host"]["minimum_visible_ram_mib"] = 32767
        self.assertIn("minimum visible RAM must cover planned allocation and protected reserve", self.validate(plan))
        plan["host"]["host_and_devstack_vcpus"] = 1
        self.assertIn("Ubuntu and DevStack require at least 4 reserved vCPUs", self.validate(plan))
        for index in range(3):
            plan = deepcopy(self.plan)
            plan["guests"][index]["ram_gib"] = 1
            self.assertTrue(any("requires at least" in error for error in self.validate(plan)))
            plan = deepcopy(self.plan)
            plan["guests"][index]["vcpus"] = 1
            self.assertTrue(any("requires at least" in error for error in self.validate(plan)))

    def test_malformed_names_and_justifications_are_rejected(self):
        for collection in ("guests", "components"):
            for value in ([], {}, None, " "):
                with self.subTest(collection=collection, value=value):
                    plan = deepcopy(self.plan)
                    plan[collection][0]["name"] = value
                    self.assertTrue(any("names must be nonempty strings" in e for e in self.validate(plan)))
        for value in (None, [], 1, "  "):
            plan = deepcopy(self.plan)
            plan["components"][0]["reason"] = value
            self.assertTrue(any("incomplete component classification" in e for e in self.validate(plan)))

    def test_unexpected_component_is_rejected(self):
        plan = deepcopy(self.plan)
        plan["components"].append({"name": "unexpected"})
        self.assertIn("unexpected components: unexpected", self.validate(plan))

    def test_proposed_readiness_gate_matches_plan_and_rejects_old_host(self):
        budget = json.loads((ROOT / "config/host-readiness-s01-16-proposed.json").read_text())
        host = self.plan["host"]
        self.assertEqual(budget["minimum_vcpus"], host["openstack_vm_vcpus"])
        self.assertEqual(budget["minimum_memory_mib"], host["minimum_visible_ram_mib"])
        self.assertEqual(budget["control_plane_reserved_memory_mib"], host["host_and_devstack_ram_gib"] * 1024)
        self.assertEqual(budget["nova_guest_reserved_memory_mib"], sum(g["ram_gib"] for g in self.plan["guests"]) * 1024)
        profile = json.loads((ROOT / "tests/fixtures/host-readiness/capable.json").read_text())
        self.assertEqual(preflight.evaluate(profile, budget)["status"], "BLOCKED")
        profile["vcpu_count"] = 12
        profile["memory_total_mib"] = 32768
        self.assertEqual(preflight.evaluate(profile, budget)["status"], "READY")

    def test_physical_host_and_vm_minimums_and_host_headroom(self):
        cases = (
            ("physical_cpu_threads", 12, "physical host CPU threads must be at least 16"),
            ("physical_ram_gib", 34, "physical host RAM (GiB) must be at least 64"),
            ("openstack_vm_ram_gib", 32, "DevStack VM RAM (GiB) must be at least 34"),
            ("openstack_vm_ram_gib", 35, "physical host must retain at least 30 GiB nominal RAM outside the VM"),
            ("openstack_vm_vcpus", 13, "physical host must retain at least 4 CPU threads outside the VM"),
        )
        for field, value, message in cases:
            with self.subTest(field=field, value=value):
                plan = deepcopy(self.plan)
                plan["host"][field] = value
                self.assertIn(message, self.validate(plan))


if __name__ == "__main__":
    unittest.main()
