import base64
import importlib.util
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "infrastructure/terraform/network-image"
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

    def test_module_uses_hex_sha256_not_base64(self):
        text = "\n".join(
            path.read_text(encoding="utf-8") for path in sorted(MODULE.glob("*.tf"))
        )
        self.assertIn("filesha256(var.image_path)", text)
        self.assertNotIn("filebase64sha256", text)
        self.assertEqual(planner.module_errors(), [])

    def test_checker_rejects_base64_module_expression(self):
        with tempfile.TemporaryDirectory() as tmp:
            module = Path(tmp)
            for path in MODULE.glob("*.tf"):
                text = path.read_text(encoding="utf-8").replace(
                    "filesha256(var.image_path)",
                    "filebase64sha256(var.image_path)",
                )
                (module / path.name).write_text(text, encoding="utf-8")
            (module / ".terraform.lock.hcl").write_text(
                (MODULE / ".terraform.lock.hcl").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            errors = planner.module_errors(module)
        self.assertTrue(any("filebase64sha256" in error for error in errors))

    def test_invalid_network_fixture_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "private IPv4 /24"):
            planner.mock_plan(planner.load("network-image-invalid-range.json"))

    def test_subnet_rejects_non_rfc1918_host_bits_and_wrong_prefix(self):
        for cidr in (
            "192.0.2.0/24",
            "172.32.0.0/24",
            "10.20.0.1/24",
            "10.20.0.0/16",
            "10.20.0.0/23",
        ):
            with self.subTest(cidr=cidr):
                values = deepcopy(self.values)
                values["subnet_cidr"] = cidr
                with self.assertRaisesRegex(ValueError, "private IPv4 /24"):
                    planner.mock_plan(values)

    def test_admin_prefix_boundaries(self):
        values = deepcopy(self.values)
        values["admin_cidr"] = "192.0.2.0/24"
        plan = planner.mock_plan(values)
        self.assertEqual(
            plan["security_group"]["rules"][0]["remote_ip_prefix"],
            "192.0.2.0/24",
        )

        values = deepcopy(self.values)
        values["admin_cidr"] = "192.0.2.10/32"
        planner.mock_plan(values)

        for cidr in ("192.0.2.0/23", "0.0.0.0/1", "128.0.0.0/1"):
            with self.subTest(cidr=cidr):
                values = deepcopy(self.values)
                values["admin_cidr"] = cidr
                with self.assertRaisesRegex(ValueError, "/24 or narrower"):
                    planner.mock_plan(values)

    def test_admin_rejects_malformed_and_open_input(self):
        for cidr in (
            "not-a-cidr",
            "192.0.2.10",
            "192.0.2.10/33",
            "192.0.2.10/24/extra",
        ):
            with self.subTest(cidr=cidr):
                values = deepcopy(self.values)
                values["admin_cidr"] = cidr
                with self.assertRaisesRegex(ValueError, "/24 or narrower"):
                    planner.mock_plan(values)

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

    def test_base64_sha256_is_rejected(self):
        values = planner.load("network-image-base64-digest.json")
        digest_bytes = bytes.fromhex("22" * 32)
        self.assertEqual(values["image_sha256"], base64.b64encode(digest_bytes).decode())
        self.assertNotEqual(values["image_sha256"], digest_bytes.hex())
        self.assertEqual(base64.b64decode(values["image_sha256"]), digest_bytes)
        with self.assertRaisesRegex(ValueError, "64 lowercase"):
            planner.mock_plan(values)


if __name__ == "__main__":
    unittest.main()
