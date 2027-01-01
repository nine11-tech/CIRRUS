"""Offline regression coverage for the S04-15 checklist and provenance boundary."""
from contextlib import redirect_stdout
import copy
import hashlib
import io
from itertools import combinations
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts.checks import release_acceptance as gate

FIXTURES = gate.ROOT / "tests/fixtures/release-acceptance"
CLI = gate.ROOT / "scripts/checks/release_acceptance.py"


def fixture():
    return json.loads((FIXTURES / "complete.json").read_bytes())


def set_field(report, path, value):
    for key in path[:-1]:
        report = report[key]
    report[path[-1]] = value


class ReportTestCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="cirrus-release-test-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.report_path = self.folder / "report.json"
        self.report = fixture()

    def write_report(self):
        self.report_path.write_text(json.dumps(self.report), encoding="utf-8")

    def run_cli(self, mode="fixture", report_path=None, *options, git_dir=None):
        return subprocess.run(
            [sys.executable, str(CLI), "--mode", mode, "--report", str(report_path or self.report_path), *options],
            cwd=gate.ROOT, capture_output=True, text=True, check=False,
            env={**os.environ, "GIT_DIR": str(git_dir)} if git_dir is not None else None,
        )

    def assert_verdict(self, run, code, reason):
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        self.assertIn(reason, run.stdout)
        self.assertEqual(run.stderr, "")


class AcceptanceTests(ReportTestCase):
    def test_supplied_fixtures(self):
        complete = FIXTURES / "complete.json"
        cases = (
            ("fixture", complete, 0, "CHECKLIST TEST PASS"),
            ("fixture", FIXTURES / "incomplete.json", 1, "S02-19 | BLOCKED | missing mandatory issue"),
            ("live", complete, 1, "mode requires designated-host evidence"),
        )
        for mode, path, expected_code, expected_detail in cases:
            with self.subTest(mode=mode, path=path.name):
                run = self.run_cli(mode, path)
                self.assert_verdict(run, expected_code, expected_detail)
                self.assertNotIn("LIVE EVIDENCE QUALIFIED", run.stdout)
                if path.name == "incomplete.json":
                    self.assertIn("S03-22 / kafka-refuses-non-tls | BLOCKED | missing mandatory check", run.stdout)

    def test_every_mandatory_issue_is_enforced(self):
        canonical = json.loads((gate.ROOT / "docs/sprints/backlog.json").read_bytes())
        dependencies = next(item["deps"] for item in canonical if item["id"] == "S04-15")
        self.assertEqual(len(dependencies), 11)
        for issue in dependencies:
            with self.subTest(issue=issue):
                self.report = fixture()
                del self.report["issues"][issue]
                self.write_report()
                self.assert_verdict(self.run_cli(), 1, f"{issue} | BLOCKED | missing mandatory issue")

    def test_each_canonical_criterion_has_enforced_checks(self):
        raw = gate.POLICY.read_bytes()
        policy = gate.load_policy(raw)
        for issue, criteria in policy["dependencies"].items():
            for criterion in criteria:
                for check in criterion["checks"]:
                    with self.subTest(issue=issue, check=check):
                        self.report = fixture()
                        del self.report["issues"][issue][check]
                        self.write_report()
                        self.assert_verdict(self.run_cli(), 1, f"{issue} / {check} | BLOCKED | missing mandatory check")

    def test_policy_drift_is_rejected(self):
        for change in ("dependency", "criterion"):
            with self.subTest(change=change):
                policy = json.loads(gate.POLICY.read_bytes())
                if change == "dependency":
                    del policy["dependencies"]["S02-17"]
                else:
                    policy["dependencies"]["S02-17"].pop()
                with self.assertRaisesRegex(gate.InputError, "differ from the canonical backlog"):
                    gate.load_policy(json.dumps(policy).encode())

    def test_unknown_issue_is_rejected(self):
        issues = self.report["issues"]
        issues["S04-99"] = copy.deepcopy(issues["S02-17"])
        self.write_report()
        self.assert_verdict(self.run_cli(), 1, "Checklist coverage | BLOCKED | report contains an unknown issue")

    def test_unknown_check_is_rejected(self):
        checks = self.report["issues"]["S02-17"]
        checks["unexpected-check"] = copy.deepcopy(checks["keystone-healthy"])
        self.write_report()
        self.assert_verdict(self.run_cli(), 1, "S02-17 | BLOCKED | report contains an unknown check")

    def test_unreferenced_artifact_is_rejected(self):
        artifacts = self.report["artifacts"]
        artifacts["extra-evidence"] = copy.deepcopy(artifacts["S02-17"])
        self.write_report()
        self.assert_verdict(
            self.run_cli(), 1, "Artifact coverage | BLOCKED | bundle contains unreferenced evidence artifacts",
        )

    def test_failed_skipped_missing_or_wrong_evidence(self):
        check = ("issues", "S02-17", "keystone-healthy")
        with self.subTest(reason="malformed check"):
            set_field(self.report, check, [])
            self.write_report()
            self.assert_verdict(self.run_cli(), 1, "check must be an object")
        cases = (
            (check + ("status",), "fail", "check status must be pass"),
            (check + ("status",), "skip", "check status must be pass"),
            (check + ("status",), True, "check status must be pass"),
            (check + ("observation",), " ", "check observation must contain an observation"),
            (check + ("artifact",), "missing", "missing artifact missing"),
            (check + ("artifact",), "S02-18", "belongs to a different issue or run"),
            (("artifacts", "S02-17", "sample"), "Changed excerpt", "artifact SHA-256 mismatch"),
            (("artifacts", "S02-17", "host_id"), "different-host", "artifact is bound to a different host"),
            (("artifacts", "S02-17", "origin"), gate.LIVE_ORIGIN, "artifact origin conflicts with validation mode"),
            (("artifacts", "S04-20", "commit"), "a" * 40, "final evidence commit differs from the candidate"),
            (("helm", "observed_image_digests", "gateway"), "sha256:" + "a" * 64, "observed Helm images differ"),
            (("release", "image_digests", "gateway"), "sha256:" + "0" * 64, "invalid observed image digests digest"),
            (("burst", "lost_jobs"), 1, "burst job counts show lost or incomplete jobs"),
            (("burst", "samples", 3, "lag"), 2, "Kafka lag did not rise and return to zero"),
            (("burst", "replica_cap"), 1, "did not scale up during the burst within the cap"),
        )
        for path, value, reason in cases:
            with self.subTest(path=path, value=value):
                self.report = fixture()
                set_field(self.report, path, value)
                self.write_report()
                run = self.run_cli()
                expected_code = 2 if path[0] == "release" else 1
                self.assert_verdict(run, expected_code, reason)

    def test_json_contract_rejects_bad_input(self):
        for raw, reason in (
            (b"{", "not valid UTF-8 JSON"),
            (b'{"origin": "fixture", "origin": "designated-host"}', "duplicate JSON keys"),
            (b'{"n": NaN}', "non-finite JSON"),
            (b'{"schema_version": true, "origin": "fixture"}', "unsupported release report schema version"),
        ):
            with self.subTest(raw=raw):
                self.report_path.write_bytes(raw)
                self.assert_verdict(self.run_cli(), 2, reason)

    def test_clean_deployment_and_rollback_mutations(self):
        first, second = self.report["deployments"]
        cases = (
            (("deployments",), [first], "exactly two clean deployment runs are required"),
            (("deployments", 1), first, "run ID or installation ID was reused"),
            (("deployments", 1, "installation_id"), first["installation_id"], "run ID or installation ID was reused"),
            (("deployments", 1, "started_at"), first["started_at"], "clean deployments overlap"),
            (("deployments", 1, "clean_start_artifact"), first["clean_start_artifact"], "belongs to a different issue or run"),
            (("deployments", 1, "runtime", "platform"), "linux/arm64", "differ from the release"),
            (("deployments", 1, "runtime", "model_checksums", "yunet-fp32"), "a" * 64, "differ from the release"),
            (("deployments", 1, "runtime", "image_digests", "recognition"), "sha256:" + "a" * 64, "differ from the release"),
            (("deployments", 1, "runtime", "commit"), "a" * 40, "differ from the release"),
            (("deployments", 1, "functional_tests", "golden-pa-export"), "skipped", "functional test golden-pa-export is failed, skipped or malformed"),
            (("deployments", 1, "brief_observations", "autoscaling", "status"), "skipped",
             "brief requirement autoscaling has no accepted observation"),
            (("deployments", 1, "export_sha256"), "a" * 64, "deployment P/A export differs from the golden CSV"),
            (("deployments", 1, "performance", "p95_ms"), 751, "missed frozen latency or throughput targets"),
            (("deployments", 1, "performance", "photos_per_minute"), 9, "missed frozen latency or throughput targets"),
            (("deployments", 1, "performance", "sample_count"), 9, "sample count differs from the frozen plan"),
            (("deployments", 1, "performance", "errors"), 1, "recorded errors"),
            (("performance_targets", "frozen_at"), first["started_at"], "targets must be frozen before"),
            (("walkthrough", "tester_id"), second["operator_id"], "tester also operated"),
            (("demo", "duration_seconds"), 600.001, "video exceeds 10 minutes"),
            (("rollback", "restored_image_digests"), self.report["release"]["image_digests"], "did not restore a distinct previous release"),
            (("rollback", "tests_passed_at"), self.report["rollback"]["restored_at"], "workflow are out of order"),
        )
        for path, value, reason in cases:
            with self.subTest(path=path):
                self.report = fixture()
                set_field(self.report, path, value)
                self.write_report()
                self.assert_verdict(self.run_cli(), 1, reason)

    def test_omitted_functional_test_or_brief_requirement(self):
        for group, key, reason in (
            ("functional_tests", "golden-pa-export", "missing mandatory functional tests: golden-pa-export"),
            ("brief_observations", "autoscaling", "missing brief requirement observations: autoscaling"),
        ):
            with self.subTest(group=group):
                self.report = fixture()
                del self.report["deployments"][1][group][key]
                self.write_report()
                self.assert_verdict(self.run_cli(), 1, reason)

    def test_run_ids_and_artifact_names_cannot_hide_reused_bytes(self):
        first, second = self.report["deployments"]
        artifacts = self.report["artifacts"]
        old = artifacts[first["clean_start_artifact"]]
        new = artifacts[second["clean_start_artifact"]]
        new.update(sha256=old["sha256"], sample=old["sample"])
        self.write_report()
        self.assert_verdict(self.run_cli(), 1, "evidence bytes were reused between runs")

    def test_artifacts_within_a_run_cannot_reuse_bytes(self):
        fields = ("clean_start_artifact", "runner_artifact", "collector_artifact")
        for source, target in combinations(fields, 2):
            with self.subTest(source=source, target=target):
                self.report = fixture()
                run = self.report["deployments"][0]
                artifacts = self.report["artifacts"]
                original = artifacts[run[source]]
                artifacts[run[target]].update(sha256=original["sha256"], sample=original["sample"])
                self.write_report()
                self.assert_verdict(self.run_cli(), 1, "clean-start, runner and collector artifacts must be distinct")

    def test_rollback_deploy_must_use_candidate_digests(self):
        self.report["rollback"]["deployed_image_digests"]["gateway"] = "sha256:" + "a" * 64
        self.write_report()
        self.assert_verdict(self.run_cli(), 1, "observed deployment differs from the approved candidate digests")

    def test_relabelled_fixture_cannot_supply_its_own_checksums(self):
        self.report["origin"] = gate.LIVE_ORIGIN
        self.write_report()
        self.assert_verdict(self.run_cli("live"), 1, "requires an independent signed trust manifest")


class SignedEvidenceTests(ReportTestCase):
    def setUp(self):
        super().setUp()
        self.key = self.folder / "test-only-private.pem"
        self.public_key = self.folder / "test-only-public.pem"
        self.bundle = self.folder / "submitted-bundle"
        self.bundle.mkdir()
        self.report_path = self.bundle / "report.json"
        self.manifest = self.folder / "approval.json"
        self.signature = self.folder / "approval.sig"
        self.openssl("genpkey", "-algorithm", "ED25519", "-out", str(self.key))
        self.openssl("pkey", "-in", str(self.key), "-pubout", "-out", str(self.public_key))
        self.options = ("--trust-manifest", str(self.manifest), "--trust-signature", str(self.signature),
                        "--trusted-public-key", str(self.public_key))
        self.git_dir = None
        self.commit = self.checkout_commit()
        # Generated test records exercise the live verifier with an ephemeral key.
        # They are deliberately outside the shipped fixtures and have no deployment authority.
        self.report["origin"] = gate.LIVE_ORIGIN
        self.report["release"]["commit"] = self.commit
        for run in self.report["deployments"]:
            run["runtime"]["commit"] = self.commit
        for ident, item in self.report["artifacts"].items():
            item["commit"] = self.commit
            item["origin"] = gate.LIVE_ORIGIN
            item["path"] = f"{ident}.txt"
            (self.bundle / item["path"]).write_text(item.pop("sample"), encoding="utf-8")
        self.approve()

    def git(self, *args, data=None):
        command = ["git", "-C", str(gate.ROOT)]
        if self.git_dir is not None:
            command.extend(["--git-dir", str(self.git_dir)])
        return subprocess.check_output([*command, *args], input=data)

    def checkout_commit(self):
        return self.git("rev-parse", "HEAD").decode().strip()

    def use_test_history(self):
        """Build three unreferenced objects in a disposable object store, independent of checkout depth."""
        baseline = {path: self.git("show", f"{self.commit}:{path}") for path in (gate.GOLDEN_CSV, gate.MODEL_LOCK)}
        self.git_dir = self.folder / "history.git"
        self.git("init", "--bare", "--quiet", "--object-format=sha1")

        def stage(path, contents):
            blob = self.git("hash-object", "-w", "--stdin", data=contents).decode().strip()
            self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")

        def snapshot(description, parent=None):
            tree = self.git("write-tree").decode().strip()
            headers = [f"tree {tree}"]
            if parent:
                headers.append(f"parent {parent}")
            for role in ("author", "committer"):
                headers.append(f"{role} Fixture <fixture@example.invalid> 1700000000 +0000")
            body = "\n".join([*headers, "", description, ""]).encode()
            return self.git("hash-object", "-w", "-t", "commit", "--stdin", data=body).decode().strip()

        for path, contents in baseline.items():
            stage(path, contents)
        stage("infrastructure/versions.toml", b'test_version = "historical"\n')
        self.older = snapshot("Historical inputs")
        stage("infrastructure/versions.toml", b'test_version = "candidate"\n')
        self.parent = snapshot("Inputs matching the candidate", self.older)
        self.commit = snapshot("Candidate with matching inputs", self.parent)
        self.report["release"]["commit"] = self.commit
        for run in self.report["deployments"]:
            run["runtime"]["commit"] = self.commit
        for artifact in self.report["artifacts"].values():
            artifact["commit"] = self.commit

    def openssl(self, *args):
        subprocess.run(["openssl", *args], check=True, capture_output=True)

    def approve(self, **overrides):
        self.write_report()
        inputs = {key: copy.deepcopy(self.report[key])
                  for key in ("release", "performance_targets", "previous_image_digests", "golden_csv_sha256")}
        trust = {
            "schema_version": 1,
            "purpose": "cirrus-s04-15-live-evidence",
            "report_sha256": hashlib.sha256(self.report_path.read_bytes()).hexdigest(),
            "checklist_sha256": hashlib.sha256(gate.POLICY.read_bytes()).hexdigest(),
            "checkpoint_compatibility": {},
            **inputs,
        }
        trust.update(overrides)
        self.manifest.write_text(json.dumps(trust), encoding="utf-8")
        self.openssl("pkeyutl", "-sign", "-inkey", str(self.key), "-rawin", "-in",
                     str(self.manifest), "-out", str(self.signature))

    def run_live(self, *options):
        return self.run_cli("live", self.report_path, *(options or self.options), git_dir=self.git_dir)

    def input_fingerprint(self, issue, commit):
        scope = json.loads(gate.POLICY.read_bytes())["checkpoint_inputs"][issue]
        captured = self.git("ls-tree", "-r", "-z", "--full-tree", commit, "--", *scope)
        return hashlib.sha256(captured).hexdigest()

    def checkpoint_approval(self, issue, before):
        artifact = self.report["artifacts"][issue]
        artifact["commit"] = before
        captured = self.input_fingerprint(issue, before)
        candidate = self.input_fingerprint(issue, self.commit)
        return {
            "issue": issue,
            "evidence_commit": before,
            "candidate_commit": self.commit,
            "evidence_inputs_sha256": captured,
            "candidate_inputs_sha256": candidate,
            "artifact_sha256": artifact["sha256"],
            "review": "Test-only independent compatibility decision for this exact input change.",
        }

    def test_independent_signature_and_unchanged_ancestral_checkpoint(self):
        self.use_test_history()
        issue = "S02-18"
        approval = self.checkpoint_approval(issue, self.parent)
        self.assertEqual(approval["evidence_inputs_sha256"], approval["candidate_inputs_sha256"])
        self.approve()
        self.assert_verdict(self.run_live(), 0, "LIVE EVIDENCE QUALIFIED")

    def test_unused_checkpoint_approval_is_rejected(self):
        self.use_test_history()
        issue = "S02-18"
        approval = self.checkpoint_approval(issue, self.parent)
        self.assertEqual(approval["evidence_inputs_sha256"], approval["candidate_inputs_sha256"])
        self.approve(checkpoint_compatibility={issue: approval})
        self.assert_verdict(self.run_live(), 1, "signed manifest contains unused compatibility approvals")

    def test_ancestry_does_not_qualify_changed_configuration(self):
        self.use_test_history()
        for issue in sorted(gate.CHECKPOINTS):
            with self.subTest(issue=issue):
                approval = self.checkpoint_approval(issue, self.older)
                self.assertNotEqual(approval["evidence_inputs_sha256"], approval["candidate_inputs_sha256"])
        self.approve()
        run = self.run_live()
        for issue in sorted(gate.CHECKPOINTS):
            self.assert_verdict(run, 1, f"{issue} checkpoint configuration changed since capture")

    def test_independent_checkpoint_approval_binds_exact_inputs_and_artifact(self):
        self.use_test_history()
        issue = "S02-17"
        approval = self.checkpoint_approval(issue, self.older)
        for field, value in (
            ("candidate_inputs_sha256", "a" * 64),
            ("evidence_commit", self.commit),
            ("artifact_sha256", "b" * 64),
        ):
            with self.subTest(field=field):
                self.approve(checkpoint_compatibility={issue: {**approval, field: value}})
                self.assert_verdict(self.run_live(), 1, "signed compatibility does not match")
        self.approve(checkpoint_compatibility={issue: approval})
        run = self.run_live()
        self.assert_verdict(run, 0, "LIVE EVIDENCE QUALIFIED")
        self.assertIn("Independently reviewed configuration change", run.stdout)

    def historical_helm_approval(self, commit):
        approval = self.checkpoint_approval("S03-21", commit)
        historical = self.report["previous_image_digests"]
        self.report["helm"]["approved_image_digests"] = historical
        self.report["helm"]["observed_image_digests"] = historical
        return {**approval, "historical_image_digests": historical,
                "candidate_image_digests": self.report["release"]["image_digests"]}

    def test_historical_helm_with_unchanged_inputs_requires_signed_image_approval(self):
        self.use_test_history()
        approval = self.historical_helm_approval(self.parent)
        self.assertEqual(approval["evidence_inputs_sha256"], approval["candidate_inputs_sha256"])
        self.approve()
        self.assert_verdict(self.run_live(), 1, "historical Helm image digests differ from the candidate")
        config_only = {key: value for key, value in approval.items() if not key.endswith("_image_digests")}
        self.approve(checkpoint_compatibility={"S03-21": config_only})
        self.assert_verdict(self.run_live(), 1, "signed checkpoint approval is missing candidate_image_digests")

    def test_historical_helm_approval_binds_both_exact_image_maps(self):
        self.use_test_history()
        approval = self.historical_helm_approval(self.parent)
        for field in ("historical_image_digests", "candidate_image_digests"):
            with self.subTest(field=field):
                altered = {**approval, field: {**approval[field], "recognition": "sha256:" + "a" * 64}}
                self.approve(checkpoint_compatibility={"S03-21": altered})
                self.assert_verdict(self.run_live(), 1, "signed compatibility does not match")
        for capture in (self.parent, self.older):
            with self.subTest(capture=capture):
                approval = self.historical_helm_approval(capture)
                self.approve(checkpoint_compatibility={"S03-21": approval})
                run = self.run_live()
                self.assert_verdict(run, 0, "LIVE EVIDENCE QUALIFIED")
                self.assertIn("Independently reviewed Helm image change", run.stdout)

    def test_candidate_helm_observations_must_match_candidate_even_with_approval(self):
        self.use_test_history()
        approval = self.historical_helm_approval(self.commit)
        self.approve(checkpoint_compatibility={"S03-21": approval})
        self.assert_verdict(self.run_live(), 1, "candidate Helm images differ from the approved release")

    def test_shallow_history_accepts_exact_candidate_but_blocks_unproven_ancestry(self):
        self.use_test_history()
        (self.git_dir / "shallow").write_text(self.commit + "\n", encoding="utf-8")
        self.assertEqual(self.git("rev-parse", "--is-shallow-repository").strip(), b"true")
        self.approve()
        self.assert_verdict(self.run_live(), 0, "LIVE EVIDENCE QUALIFIED")
        self.report["artifacts"]["S02-17"]["commit"] = self.parent
        self.approve()
        self.assert_verdict(self.run_live(), 1, "available shallow Git history cannot establish evidence commit lineage")

    def test_missing_detector_or_recognizer_blocks_even_when_signed_records_agree(self):
        canonical = copy.deepcopy(self.report["release"]["model_checksums"])
        for ident in ("yunet-fp32", "sface-fp32"):
            with self.subTest(model=ident):
                incomplete = {key: value for key, value in canonical.items() if key != ident}
                self.report["release"]["model_checksums"] = incomplete
                for deployment in self.report["deployments"]:
                    deployment["runtime"]["model_checksums"] = copy.deepcopy(incomplete)
                self.approve()
                self.assert_verdict(self.run_live(), 1, f"missing required model checksums: {ident}")

    def test_signed_agreement_cannot_replace_the_candidate_model_pin(self):
        for provenance in [self.report["release"], *(run["runtime"] for run in self.report["deployments"])]:
            provenance["model_checksums"]["yunet-fp32"] = "a" * 64
        self.approve()
        self.assert_verdict(self.run_live(), 1, "model checksums differ from the selected model lock pins")

    def test_expected_csv_is_explicitly_bound_to_signed_provenance(self):
        self.approve(golden_csv_sha256="a" * 64)
        self.assert_verdict(self.run_live(), 1, "golden_csv_sha256 differs from the signed release inputs")

    def test_modified_working_tree_csv_cannot_replace_the_candidates_blob(self):
        shadow = self.folder / "shadow-checkout"
        golden_path = shadow / gate.GOLDEN_CSV
        golden_path.parent.mkdir(parents=True)
        modified = b"fixture substitute with a different hash"
        golden_path.write_bytes(modified)
        backlog = shadow / "docs/sprints/backlog.json"
        backlog.parent.mkdir(parents=True)
        backlog.write_bytes((gate.ROOT / "docs/sprints/backlog.json").read_bytes())
        git_dir = self.git("rev-parse", "--absolute-git-dir").decode().strip()

        def shadow_verdict():
            output = io.StringIO()
            with patch.object(gate, "ROOT", shadow), patch.dict(os.environ, {"GIT_DIR": git_dir}):
                with redirect_stdout(output):
                    code = gate.main(["--mode", "live", "--report", str(self.report_path), *self.options])
            return subprocess.CompletedProcess([], code, output.getvalue(), "")

        self.assert_verdict(shadow_verdict(), 0, "LIVE EVIDENCE QUALIFIED")
        modified_sha = hashlib.sha256(modified).hexdigest()
        self.report["golden_csv_sha256"] = modified_sha
        self.report["burst"]["export_sha256"] = modified_sha
        for deployment in self.report["deployments"]:
            deployment["export_sha256"] = modified_sha
        self.approve()
        self.assert_verdict(shadow_verdict(), 1, "expected golden CSV differs from the release candidate file")

    def test_unknown_signer_and_modified_manifest_are_rejected(self):
        other = self.folder / "other.pem"
        self.openssl("genpkey", "-algorithm", "ED25519", "-out", str(other))
        self.openssl("pkeyutl", "-sign", "-inkey", str(other), "-rawin", "-in",
                     str(self.manifest), "-out", str(self.signature))
        self.assert_verdict(self.run_live(), 1, "signature did not verify")
        self.approve()
        with self.manifest.open("a", encoding="utf-8") as stream:
            stream.write("\n")
        self.assert_verdict(self.run_live(), 1, "signature did not verify")

    def test_signed_manifest_for_another_purpose_is_rejected(self):
        self.approve(purpose="cirrus-checklist-rehearsal")
        self.assert_verdict(self.run_live(), 1, "signed manifest has the wrong purpose")

    def test_reviewer_key_inside_bundle_is_rejected(self):
        supplied_key = self.bundle / self.public_key.name
        supplied_key.write_bytes(self.public_key.read_bytes())
        run = self.run_live(*self.options[:-1], str(supplied_key))
        self.assert_verdict(run, 1, "reviewer public key must come from outside")

    def test_signed_report_and_policy_bindings(self):
        self.report["issues"]["S02-17"]["keystone-healthy"]["observation"] = "Altered after approval"
        self.write_report()
        self.assert_verdict(self.run_live(), 1, "report differs from the signed evidence bundle")
        self.approve(checklist_sha256="a" * 64)
        self.assert_verdict(self.run_live(), 1, "checklist differs from the signed checklist")

    def test_signed_release_and_frozen_targets_bind_to_report(self):
        altered = {**self.report["release"], "host_id": "other-host"}
        self.approve(release=altered)
        self.assert_verdict(self.run_live(), 1, "release differs from the signed release inputs")
        altered = {**self.report["performance_targets"], "max_p95_ms": 900}
        self.approve(performance_targets=altered)
        self.assert_verdict(self.run_live(), 1, "performance_targets differs from the signed release inputs")

    def test_live_checks_actual_artifact_bytes_and_paths(self):
        artifact = self.report["artifacts"]["S02-17"]
        actual = self.bundle / artifact["path"]
        actual.write_text("changed on disk", encoding="utf-8")
        self.assert_verdict(self.run_live(), 1, "artifact SHA-256 mismatch")
        actual.unlink()
        self.assert_verdict(self.run_live(), 1, "artifact file is missing")
        actual.symlink_to(self.bundle / self.report["artifacts"]["S02-18"]["path"])
        self.assert_verdict(self.run_live(), 1, "artifact file is missing or uses a symlink")
        artifact["path"] = "../S02-17.txt"
        self.approve()
        self.assert_verdict(self.run_live(), 1, "traversal component")

    def test_even_signed_bundle_rejects_a_fixture_artifact(self):
        self.report["artifacts"]["S02-17"]["origin"] = "fixture"
        self.approve()
        self.assert_verdict(self.run_live(), 1, "artifact origin conflicts with validation mode")

    def test_signed_bundle_rejects_empty_artifact_with_matching_digest(self):
        artifact = self.report["artifacts"]["S02-17"]
        (self.bundle / artifact["path"]).write_bytes(b"")
        artifact["sha256"] = hashlib.sha256(b"").hexdigest()
        self.approve()
        self.assert_verdict(self.run_live(), 1, "Artifact / S02-17 | BLOCKED | artifact file is empty")

    def test_git_lineage_checks_existing_commit_direction(self):
        self.use_test_history()
        self.report["release"]["commit"] = self.parent
        for deployment in self.report["deployments"]:
            deployment["runtime"]["commit"] = self.parent
        for artifact in self.report["artifacts"].values():
            artifact["commit"] = self.parent
        self.report["artifacts"]["S02-17"]["commit"] = self.commit
        # The same existing object pair also exercises an actual failing ancestry check.
        self.approve()
        self.assert_verdict(self.run_live(), 1, "outside the release candidate lineage")

    def test_unavailable_git_commit_blocks_even_when_signed(self):
        self.report["artifacts"]["S02-17"]["commit"] = "1" * 40
        self.approve()
        self.assert_verdict(self.run_live(), 1, "evidence commit is unavailable in local Git")
