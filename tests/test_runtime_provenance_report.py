"""Synthetic checks of the explicitly indirect checkpoint report, never live evidence."""

from copy import deepcopy
from datetime import datetime, timezone
import io
import hashlib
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
    def test_git_observations_ignore_inherited_repository_overrides(self):
        overrides = {"GIT_DIR": "/does-not-exist", "GIT_WORK_TREE": "/wrong-tree",
                     "GIT_INDEX_FILE": "/wrong-index", "GIT_CONFIG_COUNT": "1",
                     "GIT_CONFIG_KEY_0": "core.bare", "GIT_CONFIG_VALUE_0": "true"}
        with mock.patch.dict(os.environ, overrides):
            self.assertEqual(report.checkout_identity(self.checkout, self.commit), self.checkout)
            (self.checkout / "untracked.txt").write_text("synthetic modification")
            with self.assertRaisesRegex(report.Error, "not clean"):
                report.checkout_identity(self.checkout, self.commit)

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
                        "info": {"status": "deployed", "description": "Y=" + outer.commit,
                                 "last_deployed": "2026-12-31T07:59:00Z"}}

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
                        "namespaceUid": "namespace-a", "helmRevision": 1, "helmLastDeployed": "2026-12-31T07:59:00Z",
                        "witnessedAt": "2026-12-31T08:00:00Z",
                        "operator": "synthetic-operator", "witness": "synthetic-witness", "cleanCheckout": True,
                        "evidenceReference": "https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-123"}

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.checkout), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def collect(self):
        return report.collect_report(self.reader, self.checkout, self.witness, commit=self.commit,
                                     witness_bytes=json.dumps(self.witness, indent=2).encode() + b"\n",
                                     installation_id="synthetic-install", run_id="synthetic-run", now=NOW)

    def test_witness_checksum_matches_exact_retained_bytes(self):
        retained = json.dumps(self.witness, indent=2).encode() + b"\n"
        value = self.collect()
        self.assertEqual(value["evidence"]["witnessRecordSha256"], hashlib.sha256(retained).hexdigest())
        self.assertNotEqual(hashlib.sha256(retained).hexdigest(),
                            hashlib.sha256(json.dumps(self.witness, sort_keys=True).encode()).hexdigest())

    def test_different_witness_bytes_are_rejected(self):
        with self.assertRaisesRegex(report.Error, "witness bytes"):
            report.collect_report(self.reader, self.checkout, self.witness, witness_bytes=b"{}",
                                  commit=self.commit, installation_id="synthetic-install",
                                  run_id="synthetic-run", now=NOW)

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
        for field, changed in (("commitSha", "f" * 40), ("namespaceUid", "other"), ("helmRevision", True), ("helmRevision", 2),
                               ("context", "other"), ("installationId", "other"), ("cleanCheckout", False),
                               ("witness", "synthetic-operator"), ("witnessedAt", "2027-01-01T00:00:00Z"),
                               ("helmLastDeployed", "2026-12-31T07:59:01Z"), ("helmLastDeployed", None),
                               ("evidenceReference", "https://example.invalid/not-a-witness")):
            with self.subTest(field=field):
                original = deepcopy(self.witness)
                self.witness[field] = changed
                with self.assertRaises(report.Error):
                    self.collect()
                self.witness = original

    def test_witness_is_bound_to_helm_last_deployed_without_a_time_window(self):
        self.witness["witnessedAt"] = "2026-12-31T07:58:59Z"
        with self.assertRaisesRegex(report.Error, "before the observed Helm installation"):
            self.collect()
        # Post-install Jobs can run past any fixed window: a late but correct record is accepted.
        self.witness["witnessedAt"] = "2026-12-31T08:58:00Z"
        value = self.collect()
        self.assertEqual(value["evidence"]["helm"]["lastDeployed"], "2026-12-31T07:59:00Z")
        self.assertNotIn("lastDeployedRaw", value["evidence"]["helm"])
        self.witness["helmLastDeployed"] = "2026-12-31T07:59:00.000Z"
        with self.assertRaisesRegex(report.Error, "Helm last_deployed"):
            self.collect()

    def test_witness_in_the_same_second_as_a_nanosecond_last_deployed_is_accepted(self):
        raw = "2026-12-31T07:59:00.987654321+00:00"
        status = self.reader.helm_status()
        status["info"]["last_deployed"] = raw
        self.witness["helmLastDeployed"] = raw
        self.witness["witnessedAt"] = "2026-12-31T07:59:00Z"
        with mock.patch.object(self.reader, "helm_status", return_value=status):
            self.assertEqual(self.collect()["evidence"]["helm"]["lastDeployed"], "2026-12-31T07:59:00.987654Z")

    def test_witness_copies_helm_nanosecond_timestamp_exactly(self):
        raw = "2026-12-31T07:59:00.123456789Z"
        status = self.reader.helm_status()
        status["info"]["last_deployed"] = raw
        self.witness["helmLastDeployed"] = raw
        with mock.patch.object(self.reader, "helm_status", return_value=status):
            self.assertEqual(self.collect()["evidence"]["helm"]["lastDeployed"], "2026-12-31T07:59:00.123456Z")

    def test_helm_timestamp_requires_timezone_and_positive_revision(self):
        valid = self.reader.helm_status()
        for timestamp in (None, "2026-12-31T07:59:00", "not a date", "2026-99-31T07:59:00Z"):
            with self.subTest(timestamp=timestamp):
                changed = deepcopy(valid)
                changed["info"]["last_deployed"] = timestamp
                with self.assertRaisesRegex(report.Error, "timestamp"):
                    report.release_identity(changed, self.commit)
        valid["info"]["last_deployed"] = "2026-12-31T08:59:00+01:00"
        self.assertEqual(report.release_identity(valid, self.commit)["lastDeployed"], "2026-12-31T07:59:00Z")
        for revision in (0, -1, True):
            with self.subTest(revision=revision):
                valid["version"] = revision
                with self.assertRaisesRegex(report.Error, "revision"):
                    report.release_identity(valid, self.commit)

    def test_missing_witness_field_and_invalid_identifiers_are_rejected(self):
        self.witness["extra"] = "unexpected"
        with self.assertRaisesRegex(report.Error, "invalid installation witness"):
            self.collect()
        del self.witness["extra"]
        del self.witness["witness"]
        with self.assertRaises(report.Error):
            self.collect()
        with self.assertRaises(report.Error):
            report.collect_report(self.reader, self.checkout, {}, commit=self.commit,
                                  witness_bytes=b"{}",
                                  installation_id="bad id", run_id="synthetic", now=NOW)

    def test_release_must_be_deployed_and_describe_y(self):
        for info in ({"status": "failed", "description": self.commit, "last_deployed": "2026-12-31T07:59:00Z"},
                     {"status": "deployed", "description": "not Y", "last_deployed": "2026-12-31T07:59:00Z"}):
            with self.subTest(info=info), mock.patch.object(self.reader, "helm_status",
                    return_value={"name": "cirrus", "namespace": "cirrus", "version": 1, "info": info}), \
                    self.assertRaisesRegex(report.Error, "expected Y description"):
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

    def test_missing_worker_startup_is_rejected_but_stable_wrong_models_are_reported(self):
        with mock.patch.object(self.reader, "startup_log", side_effect=report.Error("missing")), self.assertRaises(report.Error):
            self.collect()
        with mock.patch.object(report, "checked_models", return_value={key: "c" * 64 for key in report.observations.MODEL_FILES}):
            value = self.collect()
        self.assertEqual({item["sha256"] for item in value["models"]}, {"a" * 64})
        self.assertEqual(set(value["evidence"]["observedMismatches"]["models"]), set(report.observations.MODEL_FILES))

    def test_observed_image_reference_and_digest_mismatches_are_reported(self):
        value = self.collect()
        for field, changed in (("reference", "foreign/image@" + DIGEST), ("digest", "sha256:" + "c" * 64)):
            invalid = deepcopy(value["images"])
            invalid[0][field] = changed
            with self.subTest(field=field):
                self.assertEqual(report.check_pins(self.checkout, invalid),
                                 [{"workload": invalid[0]["workload"], "field": field}])

    def test_collect_preserves_complete_wrong_image_observations(self):
        images = self.collect()["images"]
        images[0]["digest"] = "sha256:" + "c" * 64
        images[0]["image"] = "foreign/image@" + images[0]["digest"]
        with mock.patch.object(report.observations, "_compare_image_snapshots", return_value=images):
            value = self.collect()
        self.assertEqual(value["images"][0], images[0])
        self.assertIn({"workload": images[0]["workload"], "field": "digest"},
                      value["evidence"]["observedMismatches"]["images"])

    def test_collect_calls_pin_validation_and_reports_changed_expected_digest(self):
        path = self.checkout / "infrastructure/versions.toml"
        path.write_text(path.read_text().replace(DIGEST, "sha256:" + "c" * 64))
        self.git("add", ".")
        self.git("-c", "user.name=Synthetic Tester", "-c", "user.email=synthetic@example.invalid",
                 "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "commit", "-qm", "changed synthetic pins")
        self.commit = self.git("rev-parse", "HEAD")
        self.witness["commitSha"] = self.commit
        value = self.collect()
        self.assertEqual(len(value["evidence"]["observedMismatches"]["images"]), 22)
        self.assertEqual({entry["digest"] for entry in value["images"]}, {DIGEST})

    def test_gateway_reference_is_independent_of_current_reference(self):
        images = self.collect()["images"]
        gateway = next(item for item in images if item["workload"] == "gateway")
        gateway["reference"] = "different/gateway@" + DIGEST
        path = self.checkout / "infrastructure/versions.toml"
        path.write_text(path.read_text().replace(f'k3s_reference = "{REFERENCE}"',
                                               f'k3s_reference = "{gateway["reference"]}"'))
        self.assertEqual(report.check_pins(self.checkout, images), [])

    def test_ignored_and_git_hidden_chart_changes_are_refused(self):
        chart = self.checkout / "infrastructure/kubernetes/charts"
        chart.mkdir(parents=True, exist_ok=True)
        tracked = chart / "synthetic-template.yaml"
        tracked.write_text("kind: ConfigMap\n")
        self.git("add", "-f", str(tracked))
        self.git("-c", "user.name=Synthetic Tester", "-c", "user.email=synthetic@example.invalid",
                 "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "commit", "-qm", "synthetic chart")
        commit = self.git("rev-parse", "HEAD")
        report.checkout_identity(self.checkout, commit)
        ignored = chart / "extra.log"
        (self.checkout / ".git/info/exclude").write_text("*.log\n")
        ignored.write_text("kind: Secret\n")
        self.assertEqual(self.git("status", "--porcelain"), "")
        with self.assertRaisesRegex(report.Error, "ignored or hidden"):
            report.checkout_identity(self.checkout, commit)
        ignored.unlink()
        for flag in ("--skip-worktree", "--assume-unchanged"):
            with self.subTest(flag=flag):
                self.git("update-index", flag, str(tracked))
                tracked.write_text("kind: Secret\n")
                self.assertEqual(self.git("status", "--porcelain"), "")
                with self.assertRaisesRegex(report.Error, "ignored or hidden"):
                    report.checkout_identity(self.checkout, commit)
                self.git("update-index", flag.replace("--", "--no-"), str(tracked))
                self.git("checkout", "--", str(tracked))
        report.checkout_identity(self.checkout, commit)

    def test_fsmonitor_hook_cannot_hide_a_chart_edit(self):
        chart = self.checkout / "infrastructure/kubernetes/charts"
        chart.mkdir(parents=True, exist_ok=True)
        tracked = chart / "Chart.yaml"
        tracked.write_text("name: cirrus\n")
        self.git("add", str(tracked))
        self.git("-c", "user.name=Synthetic Tester", "-c", "user.email=synthetic@example.invalid",
                 "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "commit", "-qm", "synthetic chart")
        commit = self.git("rev-parse", "HEAD")
        hook = self.folder / "fsmonitor-quiet"
        hook.write_text("#!/bin/sh\nexit 0\n")  # protocol v1: no output means "nothing changed"
        hook.chmod(0o700)
        self.git("config", "core.fsmonitor", str(hook))
        self.git("config", "core.fsmonitorHookVersion", "1")
        self.git("update-index", "--fsmonitor")  # writes the fsmonitor index extension
        self.git("status", "--porcelain")
        tracked.write_text("name: changed\n")
        if self.git("status", "--porcelain"):
            self.skipTest("this git did not trust the fsmonitor hook")
        with self.assertRaisesRegex(report.Error, "not clean"):
            report.checkout_identity(self.checkout, commit)

    def test_subdirectory_and_shallow_repository_are_refused(self):
        with self.assertRaisesRegex(report.Error, "repository root"):
            report.checkout_identity(self.checkout / "infrastructure", self.commit)
        shallow = self.folder / "shallow"
        subprocess.run(["git", "clone", "-q", "--depth=1", self.checkout.as_uri(), str(shallow)], check=True)
        with self.assertRaisesRegex(report.Error, "full checkout"):
            report.checkout_identity(shallow, self.commit)

    def test_final_checkout_recheck_refuses_a_change_during_collection(self):
        original = self.reader.startup_log

        def mutate(*args):
            (self.checkout / "new-file").write_text("synthetic change")
            return original(*args)

        with mock.patch.object(self.reader, "startup_log", side_effect=mutate), \
                self.assertRaisesRegex(report.Error, "not clean"):
            self.collect()

    def test_worker_entrypoint_overrides_are_refused(self):
        snapshot = report.observations._image_snapshot(self.reader)
        pods = snapshot["recognition"][1]
        for field, changed in (("envFrom", [{"secretRef": {"name": "unexpected"}}]),
                               ("args", ["--other"]), ("command", ["other-worker"])):
            with self.subTest(field=field):
                modified = deepcopy(pods)
                modified[0]["spec"]["containers"][0][field] = changed
                with self.assertRaises(report.Error):
                    report.worker_startup(self.reader, modified)

    def test_selected_model_set_and_unsafe_output_directory_are_refused(self):
        path = self.checkout / "services/recognition/experiments/models.lock.json"
        lock = json.loads(path.read_bytes())
        lock["selected"] = ["sface-fp32"]
        path.write_text(json.dumps(lock))
        with self.assertRaisesRegex(report.Error, "selected model set"):
            report.checked_models(self.checkout)
        target = self.folder / "shared"
        target.mkdir(mode=0o777)
        target.chmod(0o777)
        with self.assertRaisesRegex(report.Error, "not writable by others"):
            report.write_report(target / "report.json", {})

    def test_only_middle_snapshot_change_is_refused(self):
        snapshot = report.observations._image_snapshot(self.reader)
        for change in ("container", "mount"):
            with self.subTest(change=change):
                middle = deepcopy(snapshot)
                worker = middle["recognition"][1][0]
                if change == "container":
                    worker["status"]["containerStatuses"][0]["containerID"] = "containerd://changed"
                else:
                    worker["spec"]["volumes"][0]["persistentVolumeClaim"]["claimName"] = "other-models"
                with mock.patch.object(report.observations, "_image_snapshot", side_effect=[snapshot, middle, snapshot]), \
                        self.assertRaises(report.Error):
                    self.collect()

    def test_cli_rejects_output_inside_checkout_before_collection(self):
        witness = self.folder / "witness.json"
        witness.write_text(json.dumps(self.witness))
        with mock.patch.object(report, "collect_report") as collect, redirect_stderr(io.StringIO()):
            result = report.main(["--context", "synthetic", "--checkout", str(self.checkout),
                                  "--witness-record", str(witness),
                                  "--commit-sha", self.commit, "--installation-id", "install",
                                  "--run-id", "run", "--output", str(self.checkout / "report.json")])
        self.assertEqual(result, 1)
        collect.assert_not_called()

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

    def test_cli_distinguishes_safe_refusals_without_publishing_unknown_errors(self):
        output = self.folder / "report.json"
        output.write_text("previous")
        witness = self.folder / "witness.json"
        witness.write_text(json.dumps(self.witness))
        args = ["--context", self.reader.context, "--checkout", str(self.checkout),
                "--witness-record", str(witness), "--commit-sha", self.commit,
                "--installation-id", "synthetic-install", "--run-id", "synthetic-run",
                "--output", str(output)]
        for message, expected in report.SAFE_REFUSALS.items():
            with self.subTest(reason=message):
                stderr, stdout = io.StringIO(), io.StringIO()
                with mock.patch.object(report, "collect_report", side_effect=report.Error(message)), \
                        redirect_stderr(stderr), redirect_stdout(stdout):
                    self.assertEqual(report.main(args), 1)
                self.assertIn(expected, stderr.getvalue())
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(output.read_text(), "previous")
        stderr = io.StringIO()
        with mock.patch.object(report, "collect_report", side_effect=report.Error("private marker\nraw output")), \
                redirect_stderr(stderr):
            self.assertEqual(report.main(args), 1)
        self.assertNotIn("private marker", stderr.getvalue())

    @unittest.skipUnless(os.environ.get("CIRRUS_RUNNER_MODULE"), "set the reviewed #179 runner module path for interop")
    def test_report_is_accepted_by_the_actual_reviewed_runner_validator(self):
        configured = {"models": {"selected": [{"id": ident, "sha256": "a" * 64}
                                               for ident in report.observations.MODEL_FILES]},
                      "images": {"entries": [{"id": key, "current": REFERENCE, "k3sReference": REFERENCE}
                                             for key in set(report.PINS.values())]}}
        complete = self.collect()
        cases = [(complete, "ok", None)]
        for field, changed, reason in (("digest", "sha256:" + "c" * 64, "image_digest_mismatch"),
                                       ("reference", "foreign/image@" + DIGEST, "image_reference_mismatch")):
            images = deepcopy(complete["images"])
            images[0][field] = changed
            if field == "digest":
                images[0]["image"] = "foreign/image@" + changed
            with mock.patch.object(report.observations, "_compare_image_snapshots", return_value=images):
                cases.append((self.collect(), "failed", reason))
        with mock.patch.object(report.observations, "_current_model_files",
                               return_value={key: "c" * 64 for key in report.observations.MODEL_FILES}):
            cases.append((self.collect(), "failed", "model_checksum_mismatch"))
        script = """import { pathToFileURL } from 'node:url';
import { readFileSync } from 'node:fs';
const { validateProvenance } = await import(pathToFileURL(process.argv[1]));
const input = JSON.parse(readFileSync(0, 'utf8'));
const result = validateProvenance(input.report, input.configured, input.commit,
  { requiredWorkloads: input.report.images.map(x => x.workload), now: Date.parse(input.report.collectedAt) });
if (result.status !== input.expectedStatus || (input.expectedReason && result.reason !== input.expectedReason)) {
  console.error(JSON.stringify(result)); process.exit(1);
}
"""
        for value, status, reason in cases:
            with self.subTest(status=status, reason=reason):
                payload = {"report": value, "configured": configured, "commit": self.commit,
                           "expectedStatus": status, "expectedReason": reason}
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
        with mock.patch.object(report.subprocess, "run",
                               return_value=subprocess.CompletedProcess([], 0, b"ordinary log without assignment", b"")), \
                self.assertRaisesRegex(report.Error, "startup observation"):
            report.RuntimeReader("synthetic-lab").startup_log("worker-a", "2026-12-31T08:00:00Z")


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
