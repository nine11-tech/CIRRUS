import hashlib
import importlib.util
import json
import re
from pathlib import Path
from copy import deepcopy
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("k3s_plan", ROOT / "scripts/bootstrap/k3s_plan.py")
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.inventory = json.loads((ROOT / "tests/fixtures/k3s/nova-valid.json").read_text())
        self.plan = bootstrap.plan(self.inventory)

    def test_budget_pin_and_addresses_come_from_inventory(self):
        self.assertEqual([n["ram_mib"] for n in self.plan["nodes"]], [4096, 6144, 8192])
        self.assertEqual([n["vcpus"] for n in self.plan["nodes"]], [2, 2, 4])
        self.assertFalse(self.plan["deployment_performed"])
        control, general, recognition = self.plan["nodes"]
        self.assertEqual(control["config"]["write-kubeconfig-mode"], "0600")
        self.assertTrue(control["config"]["node-taint"])
        self.assertEqual(general["config"]["server"], "https://10.20.0.10:6443")
        self.assertNotIn("token", general["config"])
        self.inventory["heat_outputs"]["control_address"] = "172.16.8.10"
        changed = bootstrap.plan(self.inventory)
        self.assertEqual(changed["nodes"][1]["config"]["server"], "https://172.16.8.10:6443")
        self.assertEqual(recognition["config"]["node-label"], ["cirrus.nine11.tech/pool=recognition"])
        self.assertEqual(recognition["config"]["node-taint"], ["cirrus.nine11.tech/pool=recognition:NoSchedule"])
        self.assertIn("cirrus.nine11.tech/pool=general", general["config"]["node-label"])
        self.assertIn("svccontroller.k3s.cattle.io/enablelb=true", general["config"]["node-label"])
        self.assertNotIn("node-label", control["config"])
        self.assertNotIn("disable", control["config"])

    def test_incorrect_budget_status_names_and_addresses_fail(self):
        edits = [
            lambda x: x["servers"][0].update(ram_mib=8192),
            lambda x: x["servers"][2].update(vcpus=True),
            lambda x: x["servers"][1].update(status="SHUTOFF"),
            lambda x: x["servers"][1].update(name="bad;command"),
            lambda x: x["servers"][1].update(name="cirrus-control"),
            lambda x: x["heat_outputs"].update(control_address="8.8.8.8"),
            lambda x: x["heat_outputs"].update(control_address="::1"),
            lambda x: x["heat_outputs"].update(control_address="10.20.0.11"),
            lambda x: x["heat_outputs"].update(control_id="unknown"),
            lambda x: x["servers"].pop(),
        ]
        for edit in edits:
            inventory = deepcopy(self.inventory)
            edit(inventory)
            with self.subTest(edit=edit), self.assertRaises(bootstrap.BootstrapError):
                bootstrap.plan(inventory)

    def health(self):
        return {"kind": "NodeList", "items": [
            {"metadata": {"name": n["name"]}, "status": {
                "conditions": [{"type": "Ready", "status": "True"}],
                "nodeInfo": {"kubeletVersion": self.plan["k3s_version"]}}}
            for n in self.plan["nodes"]]}

    def test_health_requires_all_nodes_ready_at_selected_version(self):
        self.assertEqual(bootstrap.check_health(self.plan, self.health())["ready_nodes"], 3)
        for edit in (
            lambda h: h["items"].pop(),
            lambda h: h["items"].append(deepcopy(h["items"][0])),
            lambda h: h["items"][0]["status"]["conditions"][0].update(status="False"),
            lambda h: h["items"][0]["status"]["conditions"].append({"type":"MemoryPressure","status":"True"}),
            lambda h: h["items"][0]["status"]["nodeInfo"].update(kubeletVersion="v0.0.0"),
            lambda h: h["items"][0].update(status=[]),
            lambda h: h["items"][0]["status"].update(conditions=None),
        ):
            health = self.health()
            edit(health)
            with self.assertRaises(bootstrap.BootstrapError):
                bootstrap.check_health(self.plan, health)

    def test_bootstrap_is_idempotent_in_disposable_root_and_restarts_on_change(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            binary = root / "staged-k3s"
            binary.write_bytes(b"synthetic executable contents")
            digest = hashlib.sha256(binary.read_bytes()).hexdigest()
            calls = []

            def runner(args, **kwargs):
                calls.append(args)
                output = "k3s version " + self.plan["k3s_version"] + " (fixture)\n" if args[-1] == "--version" else ""
                return subprocess.CompletedProcess(args, 0, output, "")

            node = self.plan["nodes"][0]
            first = bootstrap.bootstrap_node(node, self.plan["k3s_version"], binary, digest, root=root, runner=runner)
            self.assertTrue(first["changed"])
            self.assertEqual((root / "usr/local/bin/k3s").read_bytes(), b"synthetic executable contents")
            self.assertIn(["systemctl", "restart", "k3s.service"], calls)
            calls.clear()
            second = bootstrap.bootstrap_node(node, self.plan["k3s_version"], binary, digest, root=root, runner=runner)
            self.assertFalse(second["changed"])
            self.assertNotIn(["systemctl", "restart", "k3s.service"], calls)
            config = root / "etc/rancher/k3s/config.yaml"
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            node = deepcopy(node)
            node["config"]["node-label"] = ["cirrus.io/workload=control", "cirrus.io/test=changed"]
            calls.clear()
            self.assertTrue(bootstrap.bootstrap_node(node, self.plan["k3s_version"], binary, digest,
                                                   root=root, runner=runner)["changed"])
            self.assertIn(["systemctl", "restart", "k3s.service"], calls)

    def test_bad_binary_and_missing_agent_token_prevent_system_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            binary = root / "staged-k3s"
            binary.write_bytes(b"fixture")
            calls = []

            def runner(args, **kwargs):
                calls.append(args)
                return subprocess.CompletedProcess(args, 0, "k3s version " + self.plan["k3s_version"] + " fixture", "")

            with self.assertRaises(bootstrap.BootstrapError):
                bootstrap.bootstrap_node(self.plan["nodes"][0], self.plan["k3s_version"], binary, "0" * 64,
                                         root=root, runner=runner)
            self.assertEqual(calls, [])
            with self.assertRaisesRegex(bootstrap.BootstrapError, "token file"):
                bootstrap.bootstrap_node(self.plan["nodes"][1], self.plan["k3s_version"], binary,
                                         hashlib.sha256(binary.read_bytes()).hexdigest(), root=root, runner=runner)
            self.assertFalse((root / "usr/local/bin/k3s").exists())

    def test_role_budget_matches_canonical_architecture_plan(self):
        architecture = json.loads((ROOT / "infrastructure/architecture/single-host-plan.json").read_text())
        self.assertEqual([(n["ram_mib"], n["vcpus"]) for n in self.plan["nodes"]],
                         [(n["ram_gib"] * 1024, n["vcpus"]) for n in architecture["guests"]])

    def test_wrong_version_unmanaged_config_and_service_failure_are_reported(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            binary = root / "staged-k3s"
            binary.write_bytes(b"fixture")
            digest = hashlib.sha256(binary.read_bytes()).hexdigest()
            node = self.plan["nodes"][0]
            def wrong(args, **kw):
                return subprocess.CompletedProcess(args, 0, "k3s version v0.0.0", "")
            with self.assertRaisesRegex(bootstrap.BootstrapError, "version"):
                bootstrap.bootstrap_node(node, self.plan["k3s_version"], binary, digest, root=root, runner=wrong)
            config = root / "etc/rancher/k3s/config.yaml"
            config.parent.mkdir(parents=True)
            config.write_text("operator-owned")

            def failure(args, **kwargs):
                if args[-1] == "--version":
                    return subprocess.CompletedProcess(args, 0, "k3s version " + self.plan["k3s_version"], "")
                return subprocess.CompletedProcess(args, 1, "", "sensitive diagnostic withheld")

            with self.assertRaisesRegex(bootstrap.BootstrapError, "unmanaged"):
                bootstrap.bootstrap_node(node, self.plan["k3s_version"], binary, digest, root=root, runner=failure)
            self.assertEqual(config.read_text(), "operator-owned")
            config.unlink()
            with self.assertRaisesRegex(bootstrap.BootstrapError, "command returned an error") as caught:
                bootstrap.bootstrap_node(node, self.plan["k3s_version"], binary, digest, root=root, runner=failure)
            self.assertNotIn("sensitive", str(caught.exception))

    def test_agent_requires_private_token_then_uses_agent_service(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            binary = root / "staged-k3s"
            binary.write_bytes(b"fixture")
            digest = hashlib.sha256(binary.read_bytes()).hexdigest()
            token = root / "etc/rancher/k3s/join-token"
            token.parent.mkdir(parents=True)
            token.write_text("synthetic-only")
            token.chmod(0o644)
            calls = []

            def runner(args, **kwargs):
                calls.append(args)
                return subprocess.CompletedProcess(args, 0, "k3s version " + self.plan["k3s_version"], "")

            with self.assertRaises(bootstrap.BootstrapError):
                bootstrap.bootstrap_node(self.plan["nodes"][1], self.plan["k3s_version"], binary, digest,
                                         root=root, runner=runner)
            token.chmod(0o600)
            result = bootstrap.bootstrap_node(self.plan["nodes"][1], self.plan["k3s_version"], binary, digest,
                                              root=root, runner=runner)
            self.assertEqual(result["service"], "k3s-agent.service")
            self.assertNotIn("synthetic-only", json.dumps(calls))

    def test_symlinked_destination_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            binary = root / "staged-k3s"
            binary.write_bytes(b"fixture")
            (root / "etc").symlink_to(root / "redirect")
            def runner(args, **kw):
                return subprocess.CompletedProcess(args, 0, "k3s version " + self.plan["k3s_version"], "")
            with self.assertRaisesRegex(bootstrap.BootstrapError, "symlinks"):
                bootstrap.bootstrap_node(self.plan["nodes"][0], self.plan["k3s_version"], binary,
                                         hashlib.sha256(binary.read_bytes()).hexdigest(), root=root, runner=runner)

    def test_worker_labels_match_release_chart_pool_selectors(self):
        chart = ROOT / "infrastructure/kubernetes/charts/cirrus/values.yaml"
        if not chart.exists():
            chart = ROOT / "tests/fixtures/k3s/release-pools.yaml"
        text = chart.read_text()
        for node, pool in zip(self.plan["nodes"][1:], ("general", "recognition")):
            block = re.search(r"(?ms)^  " + pool + r":\n(.*?)(?=^  [A-Za-z]|^\S|\Z)", text)
            self.assertIsNotNone(block)
            selector = re.search(r"(?m)^      (cirrus\.[^:]+): (\S+)\s*$", block[1])
            self.assertIsNotNone(selector)
            self.assertIn(selector[1] + "=" + selector[2], node["config"]["node-label"])

    def test_partial_first_install_can_be_retried(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            binary = root / "staged-k3s"
            binary.write_bytes(b"fixture")
            digest = hashlib.sha256(binary.read_bytes()).hexdigest()
            real_replace = bootstrap.os.replace

            def fail_unit(source, destination):
                if Path(destination).suffix == ".service":
                    raise OSError("injected unit write failure")
                return real_replace(source, destination)

            def runner(args, **kwargs):
                return subprocess.CompletedProcess(args, 0, "k3s version " + self.plan["k3s_version"], "")

            with patch.object(bootstrap.os, "replace", side_effect=fail_unit), self.assertRaises(OSError):
                bootstrap.bootstrap_node(self.plan["nodes"][0], self.plan["k3s_version"], binary,
                                         digest, root=root, runner=runner)
            self.assertTrue((root / "var/lib/cirrus/k3s-bootstrap.json").exists())
            self.assertTrue(bootstrap.bootstrap_node(self.plan["nodes"][0], self.plan["k3s_version"], binary,
                                                     digest, root=root, runner=runner)["changed"])

    def test_marker_identity_and_final_active_check_are_enforced(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            binary = root / "staged-k3s"
            binary.write_bytes(b"fixture")
            digest = hashlib.sha256(binary.read_bytes()).hexdigest()

            def runner(args, **kwargs):
                return subprocess.CompletedProcess(args, 1 if "is-active" in args else 0,
                                                   "k3s version " + self.plan["k3s_version"], "")

            with self.assertRaisesRegex(bootstrap.BootstrapError, "command returned"):
                bootstrap.bootstrap_node(self.plan["nodes"][0], self.plan["k3s_version"], binary,
                                         digest, root=root, runner=runner)
            marker = root / "var/lib/cirrus/k3s-bootstrap.json"
            marker.write_text(json.dumps({"name": "other-node", "command": "server"}))
            with self.assertRaisesRegex(bootstrap.BootstrapError, "identity differs"):
                bootstrap.bootstrap_node(self.plan["nodes"][0], self.plan["k3s_version"], binary,
                                         digest, root=root, runner=runner)

    def test_nonregular_empty_and_wrong_owner_agent_token_are_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            binary = root / "staged-k3s"
            binary.write_bytes(b"fixture")
            digest = hashlib.sha256(binary.read_bytes()).hexdigest()
            join_path = root / "etc/rancher/k3s/join-token"
            join_path.parent.mkdir(parents=True)
            join_path.mkdir(mode=0o600)

            def runner(args, **kwargs):
                return subprocess.CompletedProcess(args, 0, "k3s version " + self.plan["k3s_version"], "")

            def invoke():
                return bootstrap.bootstrap_node(self.plan["nodes"][1], self.plan["k3s_version"], binary,
                                                digest, root=root, runner=runner)

            with self.assertRaisesRegex(bootstrap.BootstrapError, "token file"):
                invoke()
            join_path.rmdir()
            join_path.touch(mode=0o600)
            with self.assertRaisesRegex(bootstrap.BootstrapError, "token file"):
                invoke()
            join_path.write_text("synthetic-only")
            with patch.object(bootstrap.os, "geteuid", return_value=join_path.stat().st_uid + 1):
                with self.assertRaisesRegex(bootstrap.BootstrapError, "token file"):
                    invoke()

    def test_floating_version_target_is_refused(self):
        with patch.object(bootstrap.tomllib, "loads", return_value={"kubernetes": {"k3s": {"target": "latest", "status": "candidate"}}}):
            with self.assertRaisesRegex(bootstrap.BootstrapError, "exact k3s"):
                bootstrap.plan(self.inventory)

    def test_existing_unmanaged_binary_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            staged = root / "staged-k3s"
            staged.write_bytes(b"new fixture")
            existing = root / "usr/local/bin/k3s"
            existing.parent.mkdir(parents=True)
            existing.write_bytes(b"operator-owned installation")

            def runner(args, **kwargs):
                return subprocess.CompletedProcess(args, 0, "k3s version " + self.plan["k3s_version"], "")

            with self.assertRaisesRegex(bootstrap.BootstrapError, "unmanaged"):
                bootstrap.bootstrap_node(self.plan["nodes"][0], self.plan["k3s_version"], staged,
                                         hashlib.sha256(staged.read_bytes()).hexdigest(), root=root, runner=runner)
            self.assertEqual(existing.read_bytes(), b"operator-owned installation")
            self.assertFalse((root / "var/lib/cirrus/k3s-bootstrap.json").exists())

    def test_failed_activation_retries_reload_and_restart_then_becomes_idempotent(self):
        for failed_command in ("daemon-reload", "enable", "restart", "is-active"):
            with self.subTest(command=failed_command), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                binary = root / "staged-k3s"
                binary.write_bytes(b"fixture")
                digest = hashlib.sha256(binary.read_bytes()).hexdigest()
                calls = []
                fail = True

                def runner(args, **kwargs):
                    calls.append(args)
                    return subprocess.CompletedProcess(args, int(fail and failed_command in args),
                                                       "k3s version " + self.plan["k3s_version"], "")

                def invoke():
                    return bootstrap.bootstrap_node(self.plan["nodes"][0], self.plan["k3s_version"], binary,
                                                    digest, root=root, runner=runner)

                with self.assertRaises(bootstrap.BootstrapError):
                    invoke()
                marker = root / "var/lib/cirrus/k3s-bootstrap.json"
                self.assertIs(json.loads(marker.read_text())["activation_pending"], True)
                calls.clear()
                fail = False
                self.assertTrue(invoke()["changed"])
                self.assertIn(["systemctl", "daemon-reload"], calls)
                self.assertIn(["systemctl", "restart", "k3s.service"], calls)
                self.assertIs(json.loads(marker.read_text())["activation_pending"], False)
                calls.clear()
                self.assertFalse(invoke()["changed"])
                self.assertNotIn(["systemctl", "daemon-reload"], calls)
                self.assertNotIn(["systemctl", "restart", "k3s.service"], calls)


if __name__ == "__main__":
    unittest.main()
