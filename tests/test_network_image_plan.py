import importlib.util
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "network_image_plan", ROOT / "scripts/checks/network_image_plan.py"
)
planner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(planner)


class NetworkImagePlanTests(unittest.TestCase):
    def setUp(self):
        self.values = planner.load("network-image-valid.json")

    def test_valid_fixture_produces_private_restricted_plan(self):
        self.assertEqual(planner.module_errors(), [])
        plan = planner.mock_plan(self.values)
        self.assertFalse(plan["network"]["shared"])
        self.assertFalse(plan["network"]["external"])
        self.assertEqual(plan["security_group"]["rules"], [{
            "direction": "ingress", "protocol": "tcp", "port": 22,
            "remote_ip_prefix": "192.0.2.10/32",
        }])
        self.assertEqual(plan["image"]["visibility"], "private")
        self.assertTrue(plan["image"]["protected"])

    def test_invalid_network_fixture_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "private IPv4 /24"):
            planner.mock_plan(planner.load("network-image-invalid-range.json"))

    def test_public_ssh_is_rejected(self):
        values = deepcopy(self.values)
        values["admin_cidr"] = "0.0.0.0/0"
        with self.assertRaisesRegex(ValueError, "whole internet"):
            planner.mock_plan(values)

    def test_checksum_mismatch_and_malformed_digest_are_rejected(self):
        values = deepcopy(self.values)
        values["calculated_image_sha256"] = "3" * 64
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            planner.mock_plan(values)
        values = deepcopy(self.values)
        values["image_sha256"] = "not-a-digest"
        with self.assertRaisesRegex(ValueError, "64 lowercase"):
            planner.mock_plan(values)


if __name__ == "__main__":
    unittest.main()
