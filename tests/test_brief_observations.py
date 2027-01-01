"""Fixture tests for the S04-10 brief observation collector."""
from contextlib import redirect_stderr, redirect_stdout
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest

from scripts.checks import brief_observations as collector
from scripts.checks import release_acceptance as gate

COMMIT = "1" * 40


class BriefObservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "evidence"
        (self.root / "logs").mkdir(parents=True)
        (self.root / "logs" / "run.txt").write_text("synthetic evidence\n")
        self.requirements = collector.requirements(collector.POLICY)
        self.manifest = {
            "schema_version": 1, "run_id": "run-1", "host_id": "designated-pc", "commit": COMMIT,
            "observations": {item: {"status": "observed", "observation": f"{item} seen in the run log",
                                    "evidence": ["logs/run.txt"]} for item in self.requirements},
        }

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, manifest, output="collector.json", root=None, artifact_id="collector-run-1"):
        path = Path(self.tmp.name) / "manifest.json"
        path.write_text(json.dumps(manifest))
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = collector.main([str(path), "--evidence-root", str(root or self.root), "--output", output,
                                   "--artifact-id", artifact_id])
        return code, out.getvalue(), err.getvalue()

    def refused(self, manifest, message):
        code, out, err = self.run_cli(manifest)
        self.assertEqual(code, 2)
        self.assertIn(message, err)
        self.assertEqual(out, "")
        self.assertFalse((self.root / "collector.json").exists(), "nothing may be written on a refusal")

    def test_policy_lists_every_brief_requirement(self):
        policy = json.loads(gate.POLICY.read_text())
        self.assertEqual(self.requirements, sorted(policy["brief_requirements"]))
        self.assertEqual(len(self.requirements), 20)

    def test_complete_bundle_is_accepted_and_matches_the_gate_shapes(self):
        code, out, _ = self.run_cli(self.manifest)
        self.assertEqual(code, 0)
        fragment = json.loads(out)
        self.assertEqual(sorted(fragment["brief_observations"]), self.requirements)
        for value in fragment["brief_observations"].values():
            gate.mapping(value, "observation", "status observation")
            self.assertEqual(value["status"], "observed")
        artifact = fragment["artifacts"]["collector-run-1"]
        self.assertEqual(artifact["origin"], gate.LIVE_ORIGIN)
        self.assertEqual(gate.local_artifact(self.root.resolve(), artifact["path"]), artifact["sha256"])
        record = json.loads((self.root / "collector.json").read_text())
        digest = hashlib.sha256(b"synthetic evidence\n").hexdigest()
        self.assertEqual(record["brief"]["autoscaling"]["evidence"], {"logs/run.txt": digest})
        self.assertEqual(os.stat(self.root / "collector.json").st_mode & 0o777, 0o600)

    def test_not_observed_is_recorded_but_exits_one(self):
        manifest = copy.deepcopy(self.manifest)
        manifest["observations"]["autoscaling"]["status"] = "not_observed"
        code, out, err = self.run_cli(manifest)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["brief_observations"]["autoscaling"]["status"], "not_observed")
        self.assertIn("NOT OBSERVED: autoscaling", err)

    def test_missing_requirement_is_refused(self):
        manifest = copy.deepcopy(self.manifest)
        del manifest["observations"]["autoscaling"]
        self.refused(manifest, "missing brief requirements: autoscaling")

    def test_unknown_requirement_is_refused(self):
        manifest = copy.deepcopy(self.manifest)
        manifest["observations"]["extra"] = manifest["observations"]["autoscaling"]
        self.refused(manifest, "unknown brief requirements: extra")

    def test_invalid_fields_are_refused(self):
        cases = [
            (("status",), "skipped", "invalid status"),
            (("observation",), "  ", "must contain an observation"),
            (("observation",), "x" * 601, "longer than 600"),
            (("observation",), "project 0123456789abcdef0123456789abcdef", "32-character hex ID"),
            (("observation",), "served on 172.24.4.34", "IPv4 address"),
            (("observation",), "served on 172.24.4.34.", "IPv4 address"),
            (("evidence",), [], "no evidence file"),
            (("evidence",), ["logs/run.txt", "logs/run.txt"], "twice"),
            (("evidence",), ["logs/none.txt"], "does not exist"),
            (("evidence",), ["/etc/passwd"], "invalid evidence"),
            (("evidence",), ["../outside.txt"], "plain path"),
            (("evidence",), ["logs"], "not a regular file"),
        ]
        for keys, value, message in cases:
            with self.subTest(message=message):
                manifest = copy.deepcopy(self.manifest)
                manifest["observations"]["autoscaling"][keys[0]] = value
                self.refused(manifest, message)

    def test_extra_or_missing_entry_fields_are_refused(self):
        manifest = copy.deepcopy(self.manifest)
        manifest["observations"]["autoscaling"]["note"] = "x"
        self.refused(manifest, "unexpected fields")
        manifest = copy.deepcopy(self.manifest)
        del manifest["observations"]["autoscaling"]["evidence"]
        self.refused(manifest, "is missing evidence")

    def test_manifest_header_is_checked(self):
        for key, value, message in [("schema_version", 2, "schema version"), ("run_id", "bad id", "run ID"),
                                    ("commit", "0" * 40, "invalid commit"), ("host_id", "", "host ID")]:
            with self.subTest(key=key):
                manifest = copy.deepcopy(self.manifest)
                manifest[key] = value
                self.refused(manifest, message)

    def test_symlinked_evidence_is_refused(self):
        os.symlink(self.root / "logs" / "run.txt", self.root / "link.txt")
        manifest = copy.deepcopy(self.manifest)
        manifest["observations"]["autoscaling"]["evidence"] = ["link.txt"]
        self.refused(manifest, "symbolic link")

    def test_existing_output_is_never_overwritten(self):
        (self.root / "collector.json").write_text("earlier run\n")
        code, _, err = self.run_cli(self.manifest)
        self.assertEqual(code, 2)
        self.assertIn("already exists", err)
        self.assertEqual((self.root / "collector.json").read_text(), "earlier run\n")

    def test_output_outside_the_evidence_folder_is_refused(self):
        for output in ("../collector.json", "sub/collector.json", ".."):
            with self.subTest(output=output):
                code, _, err = self.run_cli(self.manifest, output)
                self.assertEqual(code, 2)
                self.assertIn("directly in the evidence folder", err)

    def test_missing_evidence_root_is_a_refusal(self):
        code, out, err = self.run_cli(self.manifest, root=Path(self.tmp.name) / "absent")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("FAIL:", err)
        self.assertNotIn("Traceback", err)

    @unittest.skipIf(os.geteuid() == 0, "root reads files whatever their mode")
    def test_unreadable_evidence_is_a_refusal(self):
        (self.root / "logs" / "run.txt").chmod(0)
        self.refused(self.manifest, "FAIL:")

    def test_private_values_outside_the_observation_are_refused(self):
        hex_id = "0123456789abcdef0123456789abcdef"
        for key in ("run_id", "host_id"):
            with self.subTest(key=key):
                manifest = copy.deepcopy(self.manifest)
                manifest[key] = hex_id
                self.refused(manifest, "32-character hex ID")
        (self.root / "logs" / f"{hex_id}.txt").write_text("synthetic\n")
        (self.root / "logs" / "10.0.0.5.txt").write_text("synthetic\n")
        for name, kind in ((f"logs/{hex_id}.txt", "32-character hex ID"), ("logs/10.0.0.5.txt", "IPv4 address")):
            with self.subTest(evidence=name):
                manifest = copy.deepcopy(self.manifest)
                manifest["observations"]["autoscaling"]["evidence"] = [name]
                self.refused(manifest, kind)
        code, out, err = self.run_cli(self.manifest, artifact_id=hex_id)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("artifact ID contains a 32-character hex ID", err)
        self.assertFalse((self.root / "collector.json").exists())

    def test_dot_segment_cannot_list_a_file_twice(self):
        for evidence in (["logs/run.txt", "logs/./run.txt"], ["./logs/run.txt"], ["logs/run.txt/."]):
            with self.subTest(evidence=evidence):
                manifest = copy.deepcopy(self.manifest)
                manifest["observations"]["autoscaling"]["evidence"] = evidence
                self.refused(manifest, "plain path")


if __name__ == "__main__":
    unittest.main()
