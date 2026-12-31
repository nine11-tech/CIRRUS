"""Synthetic checks of the explicitly indirect checkpoint report, never live evidence."""

from copy import deepcopy
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock
from contextlib import redirect_stderr, redirect_stdout

from scripts.checks import runtime_provenance_report as report
from tests import test_runtime_provenance_observations as fixtures

NOW = datetime(2026, 12, 31, 9, tzinfo=timezone.utc)
DIGEST = fixtures.DIGEST
REFERENCE = "example/worker:tag@" + DIGEST


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.checkout = self.folder / "checkout"
        self.checkout.mkdir()
        model_path = self.checkout / "services/recognition/experiments/models.lock.json"
        model_path.parent.mkdir(parents=True)
        model_path.write_text(json.dumps({"selected": list(report.observations.MODEL_FILES),
            "models": [{"id": ident, "sha256": "a" * 64} for ident in report.observations.MODEL_FILES]}))
        version_path = self.checkout / "infrastructure/versions.toml"
        version_path.parent.mkdir()
        version_path.write_text("\n".join(f'[images.{key}]\ncurrent = "{REFERENCE}"\n'
            + (f'k3s_reference = "{REFERENCE}"\n' if key == "traefik" else "")
            for key in sorted(set(report.PINS.values()))))
        policy_path = self.checkout / "config/release-checklist.json"
        policy_path.parent.mkdir()
        policy_path.write_bytes((report.ROOT / "config/release-checklist.json").read_bytes())
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.name=Synthetic Tester", "-c", "user.email=synthetic@example.invalid",
                 "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "commit", "-qm", "synthetic fixture")
        self.commit = self.git("rev-parse", "HEAD")
        outer = self

        class Reader(fixtures.LiveImageCollection.Reader):
            context = "synthetic-lab"

            def __init__(self):
                super().__init__()
                self.helm_reads = 0
                self.namespace_reads = 0
                self.change_release = False
                self.change_namespace = False
                self.bad_factory = False

            def helm_status(self):
                self.helm_reads += 1
                return {"name": "cirrus", "namespace": "cirrus",
                        "version": 2 if self.change_release and self.helm_reads > 1 else 1,
                        "info": {"status": "deployed", "description": "Y=" + outer.commit}}

            def startup_log(self, pod_name, started_at):
                report.utc(started_at)
                return "b" * 64

            def get(self, kind, namespace=None, name=None):
                if kind == "namespace":
                    self.namespace_reads += 1
                    return {"metadata": {"uid": "new" if self.change_namespace and self.namespace_reads > 1 else "namespace-a"}}
                result = super().get(kind, namespace, name)
                if kind == "pods" and self.bad_factory and self.name == "cirrus-recognition":
                    result["items"][0]["spec"]["containers"][0]["env"].append(
                        {"name": "CIRRUS_RECOGNITION_FACTORY", "value": "synthetic.other:build"})
                return result

        self.reader = Reader()
        self.witness = {"schemaVersion": 1, "kind": "cirrus.witnessed-install", "commitSha": self.commit,
                        "installationId": "synthetic-install", "context": self.reader.context,
                        "namespaceUid": "namespace-a", "helmRevision": 1, "witnessedAt": "2026-12-31T08:00:00Z",
                        "operator": "synthetic-operator", "witness": "synthetic-witness", "cleanCheckout": True,
                        "evidenceReference": "https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-123"}

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.checkout), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def collect(self):
        return report.collect_report(self.reader, self.checkout, self.witness, commit=self.commit,
                                     installation_id="synthetic-install", run_id="synthetic-run", now=NOW)

    def test_complete_synthetic_report_discloses_the_indirect_evidence(self):
        value = self.collect()
        self.assertEqual(value["kind"], "cirrus.runtime-provenance")
        self.assertEqual(value["commitSha"], self.commit)
        self.assertEqual(value["collectedAt"], "2026-12-31T09:00:00Z")
        self.assertEqual(len(value["images"]), 11)
        self.assertEqual({item["id"] for item in value["models"]}, set(report.observations.MODEL_FILES))
        self.assertIn("do not prove exact bytes in memory", " ".join(value["evidence"]["limitations"]))
        self.assertEqual(value["evidence"]["workerStartup"][0]["startupLogSha256"], "b" * 64)
        canonical = json.loads((report.ROOT / "config/release-checklist.json").read_bytes())["brief_requirements"]
        self.assertEqual(set(value["evidence"]["briefRequirementFields"]), set(canonical))
        for key, field in value["evidence"]["briefRequirementFields"].items():
            self.assertEqual(field["bundleField"], "deployments[].brief_observations." + key)

    def test_dirty_checkout_and_wrong_commit_are_rejected(self):
        with self.assertRaises(report.Error):
            report.checkout_identity(self.checkout, "f" * 40)
        (self.checkout / "untracked").write_text("synthetic")
        with self.assertRaisesRegex(report.Error, "not clean"):
            self.collect()

    def test_witness_must_match_the_observed_installation(self):
        for field, changed in (("commitSha", "f" * 40), ("namespaceUid", "other"), ("helmRevision", True),
                               ("context", "other"), ("installationId", "other"), ("cleanCheckout", False),
                               ("witness", "synthetic-operator"), ("witnessedAt", "2027-01-01T00:00:00Z"),
                               ("evidenceReference", "https://example.invalid/not-a-witness")):
            with self.subTest(field=field):
                original = deepcopy(self.witness)
                self.witness[field] = changed
                with self.assertRaises(report.Error):
                    self.collect()
                self.witness = original

    def test_missing_witness_field_and_invalid_identifiers_are_rejected(self):
        del self.witness["witness"]
        with self.assertRaises(report.Error):
            self.collect()
        with self.assertRaises(report.Error):
            report.collect_report(self.reader, self.checkout, {}, commit=self.commit,
                                  installation_id="bad id", run_id="synthetic", now=NOW)

    def test_release_must_be_deployed_and_describe_y(self):
        for info in ({"status": "failed", "description": self.commit},
                     {"status": "deployed", "description": "not Y"}):
            with self.subTest(info=info), mock.patch.object(self.reader, "helm_status",
                    return_value={"name": "cirrus", "namespace": "cirrus", "version": 1, "info": info}), \
                    self.assertRaises(report.Error):
                self.collect()

    def test_release_or_namespace_changes_during_collection_are_rejected(self):
        for flag in ("change_release", "change_namespace"):
            with self.subTest(flag=flag):
                self.reader.helm_reads = self.reader.namespace_reads = 0
                setattr(self.reader, flag, True)
                with self.assertRaisesRegex(report.Error, "installation changed"):
                    self.collect()
                setattr(self.reader, flag, False)

    def test_model_changes_and_nonstandard_factory_are_rejected(self):
        self.reader.change_model_file = True
        with self.assertRaises(report.Error):
            self.collect()
        self.reader.change_model_file = False
        self.reader.bad_factory = True
        with self.assertRaisesRegex(report.Error, "model factory"):
            self.collect()

    def test_missing_worker_startup_or_mismatched_model_lock_is_rejected(self):
        with mock.patch.object(self.reader, "startup_log", side_effect=report.Error("missing")), self.assertRaises(report.Error):
            self.collect()
        with mock.patch.object(report, "checked_models", return_value={key: "c" * 64 for key in report.observations.MODEL_FILES}), \
                self.assertRaisesRegex(report.Error, "differs from the lock"):
            self.collect()

    def test_observed_image_reference_and_digest_must_match_the_clean_release(self):
        value = self.collect()
        for field, changed in (("reference", "foreign/image@" + DIGEST), ("digest", "sha256:" + "c" * 64)):
            invalid = deepcopy(value["images"])
            invalid[0][field] = changed
            with self.subTest(field=field), self.assertRaisesRegex(report.Error, "differs from the release"):
                report.check_pins(self.checkout, invalid)

    def test_atomic_output_keeps_old_file_when_replace_fails(self):
        path = self.folder / "report.json"
        path.write_text("previous")
        with mock.patch.object(report.os, "replace", side_effect=OSError("synthetic")), self.assertRaises(OSError):
            report.write_report(path, self.collect())
        self.assertEqual(path.read_text(), "previous")
        self.assertEqual(list(self.folder.glob(".report.json.*")), [])
        report.write_report(path, self.collect())
        self.assertEqual(json.loads(path.read_bytes())["kind"], "cirrus.runtime-provenance")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_symlink_output_is_refused(self):
        target = self.folder / "target"
        target.write_text("previous")
        path = self.folder / "report.json"
        path.symlink_to(target)
        with self.assertRaises(report.Error):
            report.write_report(path, self.collect())
        self.assertEqual(target.read_text(), "previous")

    def test_fsync_failure_keeps_existing_report_and_removes_temporary_file(self):
        path = self.folder / "report.json"
        path.write_text("previous")
        with mock.patch.object(report.os, "fsync", side_effect=OSError("synthetic full disk")), self.assertRaises(OSError):
            report.write_report(path, self.collect())
        self.assertEqual(path.read_text(), "previous")
        self.assertEqual(list(self.folder.glob(".report.json.*")), [])

    def test_date_without_time_and_duplicate_model_entries_are_rejected(self):
        with self.assertRaises(report.Error):
            report.utc("2026-12-31Z")
        path = self.checkout / "services/recognition/experiments/models.lock.json"
        lock = json.loads(path.read_bytes())
        lock["models"].append(deepcopy(lock["models"][0]))
        path.write_text(json.dumps(lock))
        with self.assertRaisesRegex(report.Error, "repeated"):
            report.checked_models(self.checkout)

    def test_cli_failure_keeps_existing_report_and_omits_raw_error(self):
        output = self.folder / "report.json"
        output.write_text("previous")
        witness = self.folder / "witness.json"
        witness.write_text(json.dumps(self.witness))
        args = ["--context", self.reader.context, "--checkout", str(self.checkout), "--witness-record", str(witness),
                "--commit-sha", self.commit, "--installation-id", "synthetic-install", "--run-id", "synthetic-run",
                "--output", str(output)]
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(report, "collect_report", side_effect=RuntimeError("private marker")), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(report.main(args), 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertNotIn("private marker", stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())
        self.assertEqual(output.read_text(), "previous")

    @unittest.skipUnless(os.environ.get("CIRRUS_RUNNER_MODULE"), "set the reviewed #179 runner module path for interop")
    def test_report_is_accepted_by_the_actual_reviewed_runner_validator(self):
        configured = {"models": {"selected": [{"id": ident, "sha256": "a" * 64}
                                               for ident in report.observations.MODEL_FILES]},
                      "images": {"entries": [{"id": key, "current": REFERENCE, "k3sReference": REFERENCE}
                                             for key in set(report.PINS.values())]}}
        payload = {"report": self.collect(), "configured": configured, "commit": self.commit}
        script = """import { pathToFileURL } from 'node:url';
import { readFileSync } from 'node:fs';
const { validateProvenance } = await import(pathToFileURL(process.argv[1]));
const input = JSON.parse(readFileSync(0, 'utf8'));
const result = validateProvenance(input.report, input.configured, input.commit,
  { requiredWorkloads: input.report.images.map(x => x.workload), now: Date.parse(input.report.collectedAt) });
if (result.status !== 'ok') { console.error(JSON.stringify(result)); process.exit(1); }
"""
        result = subprocess.run(["node", "--input-type=module", "-e", script, os.environ["CIRRUS_RUNNER_MODULE"]],
                                input=json.dumps(payload), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


class ReaderBoundaryTests(unittest.TestCase):
    def test_worker_log_is_bounded_scoped_and_not_echoed(self):
        value = subprocess.CompletedProcess([], 0, report.STARTUP.encode(), b"")
        with mock.patch.object(report.subprocess, "run", return_value=value) as run:
            digest = report.RuntimeReader("synthetic-lab").startup_log("worker-a", "2026-12-31T08:00:00Z")
        self.assertEqual(len(digest), 64)
        self.assertIn("--limit-bytes=262144", run.call_args.args[0])
        self.assertIn("--since-time", run.call_args.args[0])
        with mock.patch.object(report.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, b"", b"private")), \
                self.assertRaises(report.Error) as error:
            report.RuntimeReader("synthetic-lab").startup_log("worker-a", "2026-12-31T08:00:00Z")
        self.assertNotIn("private", str(error.exception))


class BriefBundleTests(unittest.TestCase):
    """Use the canonical full-bundle validator rather than inventing a second acceptance rule."""

    def test_complete_synthetic_bundle_and_every_missing_or_invalid_brief_field(self):
        from scripts.checks import release_acceptance as gate

        policy = gate.load_policy(gate.POLICY.read_bytes())
        complete = json.loads((gate.ROOT / "tests/fixtures/release-acceptance/complete.json").read_bytes())

        def check(bundle):
            evidence = gate.Evidence(bundle, policy, "fixture", gate.ROOT, {})
            evidence.validate()
            return evidence.outcomes

        self.assertTrue(all(status == "PASS" for _, status, _ in check(complete)))
        for key in policy["brief_requirements"]:
            for mode in ("missing", "invalid"):
                with self.subTest(requirement=key, mode=mode):
                    invalid = deepcopy(complete)
                    brief = invalid["deployments"][0]["brief_observations"]
                    if mode == "missing":
                        del brief[key]
                    else:
                        brief[key]["status"] = "unverified"
                    outcomes = check(invalid)
                    self.assertTrue(any(status == "BLOCKED" and key in detail for _, status, detail in outcomes), outcomes)
