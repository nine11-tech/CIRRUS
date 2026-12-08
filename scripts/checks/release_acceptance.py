"""Validate the S04-15 release evidence bundle offline."""
import argparse
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / "config/release-checklist.json"
GOLDEN_CSV = "tests/fixtures/attendance/expected-reviewed.csv"
MODEL_LOCK = "services/recognition/experiments/models.lock.json"
CHECKPOINTS = {"S02-17", "S02-18", "S02-19", "S03-20", "S03-21", "S03-22", "S03-23", "S03-24"}
SHA256 = r"(?!0{64}$)[0-9a-f]{64}"
COMMIT = r"(?!0{40}$)[0-9a-f]{40}"
IMAGE = "sha256:" + SHA256
IDENT = r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}"
TIMESTAMP = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"
PLATFORM = r"linux/(amd64|arm64)"
LIVE_ORIGIN = "designated-host"
RUN_ARTIFACTS = ("clean_start_artifact", "runner_artifact", "collector_artifact")
HELM_IMAGE_CHECK = "running-images-match-approved-release-digests"


class InputError(ValueError):
    """The input cannot be interpreted as evidence for this policy."""


def require(condition, message):
    if not condition:
        raise InputError(message)


def read_json(raw, label):
    def object_pairs(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), f"{label} contains duplicate JSON keys")
        return result

    def reject_constant(_value):
        raise InputError(f"{label} contains a non-finite JSON number")

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=object_pairs,
                          parse_constant=reject_constant)
    except (UnicodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
        if isinstance(exc, InputError):
            raise
        raise InputError(f"{label} is not valid UTF-8 JSON") from exc


def mapping(value, label, fields=None):
    require(isinstance(value, dict), f"{label} must be an object")
    if fields is not None:
        expected = set(fields.split())
        missing = sorted(expected - value.keys())
        require(not missing, f"{label} is missing {', '.join(missing)}")
        require(value.keys() <= expected, f"{label} contains unexpected fields")
    return value


def match(value, pattern, label):
    require(isinstance(value, str) and re.fullmatch(pattern, value), f"invalid {label}")
    return value


def note(value, label):
    require(isinstance(value, str) and value.strip(), f"{label} must contain an observation")
    return value


def number(value, label, *, positive=False, integer=False):
    valid = type(value) is int or (not integer and type(value) is float and math.isfinite(value))
    require(valid and (value > 0 if positive else value >= 0), f"invalid {label}")
    return value


def utc(value, label):
    try:
        return datetime.fromisoformat(match(value, TIMESTAMP, label))
    except ValueError as exc:
        raise InputError(f"invalid {label} (expected UTC date and time)") from exc


def version(record, label):
    require(type(record.get("schema_version")) is int and record["schema_version"] == 1,
            f"unsupported {label} schema version")


def digests(value, pattern, label, required=()):
    entries = mapping(value, label)
    require(entries and entries.keys() >= set(required), f"{label} is missing mandatory digests")
    for name, digest in entries.items():
        match(name, IDENT, f"{label} identifier")
        match(digest, pattern, f"{label} digest")
    return entries


def git(*args):
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", str(ROOT), *args],
        capture_output=True, check=False, timeout=10,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
    )


def tree_entries(commit, paths):
    result = git("ls-tree", "-r", "-z", "--full-tree", commit, "--", *paths)
    require(result.returncode == 0 and result.stdout, "selected release inputs are unavailable in local Git")
    return result.stdout


def candidate_file(commit, path):
    entries = tree_entries(commit, [path])
    entry = re.fullmatch(rb"100(?:644|755) blob ([0-9a-f]{40})\t" + re.escape(path.encode()) + b"\x00", entries)
    require(entry, f"candidate {path} must be a tracked regular file")
    result = git("cat-file", "blob", entry[1].decode())
    require(result.returncode == 0 and result.stdout, f"candidate {path} is unavailable or empty")
    return result.stdout


def pinned_models(raw):
    lock = mapping(read_json(raw, "model lock"), "model lock")
    version(lock, "model lock")
    ids = lock.get("selected")
    records = lock.get("models")
    require(isinstance(ids, list) and ids and isinstance(records, list), "model lock is missing the selected models")
    selected = {match(ident, IDENT, "selected model ID") for ident in ids}
    require(len(selected) == len(ids), "model lock repeats a selected model")
    pins, roles = {}, set()
    for record in records:
        model = mapping(record, "model lock entry")
        ident = match(model.get("id"), IDENT, "model ID")
        if ident in selected:
            require(ident not in pins, "model lock repeats a selected model entry")
            pins[ident] = match(model.get("sha256"), SHA256, f"pinned checksum for {ident}")
            roles.add(match(model.get("role"), IDENT, "model role"))
    require(pins.keys() == selected and roles >= {"detector", "recognizer"},
            "model lock must select a detector and recognizer with pinned checksums")
    return pins


def load_policy(raw):
    policy = mapping(read_json(raw, "checklist"), "checklist",
                     "schema_version issue dependencies required_image_workloads mandatory_functional_tests "
                     "brief_requirements checkpoint_inputs")
    version(policy, "checklist")
    require(policy["issue"] == "S04-15", "unexpected checklist issue")
    backlog = read_json((ROOT / "docs/sprints/backlog.json").read_bytes(), "backlog")
    canonical = {issue["id"]: issue for issue in backlog}
    dependencies = mapping(policy["dependencies"], "checklist dependencies")
    require(list(dependencies) == canonical["S04-15"]["deps"], "checklist dependencies differ from the canonical backlog")
    for issue, criteria in dependencies.items():
        require(isinstance(criteria, list), f"{issue} checklist criteria must be a list")
        texts, checks = [], []
        for criterion in criteria:
            mapping(criterion, "checklist criterion", "criterion checks")
            codes = criterion["checks"]
            require(isinstance(codes, list) and codes, f"{issue} criterion has no checks")
            checks.extend(match(code, IDENT, "checklist check ID") for code in codes)
            texts.append(criterion["criterion"])
        require(texts == canonical[issue]["accept"], f"{issue} checklist criteria differ from the canonical backlog")
        require(len(checks) == len(set(checks)), f"{issue} repeats a checklist check")
    scope = mapping(policy["checkpoint_inputs"], "historical checkpoint inputs")
    require(scope.keys() == CHECKPOINTS, "historical checkpoint inputs must cover all eight checkpoints")
    for issue, paths in scope.items():
        require(isinstance(paths, list) and paths, f"{issue} has no relevant configuration inputs")
        for path in paths:
            match(path, r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", "checkpoint input path")
            require(not {".", "..", ".git"}.intersection(path.split("/")), "invalid checkpoint input path")
        require(len(paths) == len(set(paths)), f"{issue} repeats a checkpoint input path")
    for key in ("required_image_workloads", "mandatory_functional_tests"):
        values = policy[key]
        require(isinstance(values, list) and values, f"checklist {key} is empty or invalid")
        for item in values:
            match(item, IDENT, key)
        require(len(values) == len(set(values)), f"checklist {key} contains duplicates")
    brief = mapping(policy["brief_requirements"], "brief requirements")
    require(brief, "checklist has no brief requirements")
    for item, lines in brief.items():
        match(item, IDENT, "brief requirement ID")
        note(lines, "brief reference")
    return policy


def verify_trust(args, report_raw, policy_raw, report, artifact_root):
    """Verify with the operator's pre-provisioned reviewer key, never with a report key."""
    require(args.trust_manifest and args.trust_signature and args.trusted_public_key,
            "live evidence requires an independent signed trust manifest and a pre-provisioned reviewer key")
    key = args.trusted_public_key.resolve(strict=True)
    require(not key.is_relative_to(artifact_root) and not key.is_relative_to(args.report.resolve().parent),
            "reviewer public key must come from outside the submitted report and artifact directories")
    raw = args.trust_manifest.read_bytes()
    # OpenSSL Ed25519 needs a seekable input. Verify the exact bytes we will parse.
    with tempfile.TemporaryDirectory(prefix="cirrus-release-") as scratch:
        manifest = Path(scratch) / "manifest.json"
        manifest.write_bytes(raw)
        result = subprocess.run(
            ["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(key),
             "-rawin", "-in", str(manifest), "-sigfile", str(args.trust_signature)],
            capture_output=True, check=False, timeout=10,
        )
    require(result.returncode == 0, "trust manifest signature did not verify with the provisioned reviewer key")
    trust = mapping(read_json(raw, "trust manifest"), "trust manifest",
                    "schema_version purpose report_sha256 checklist_sha256 release performance_targets "
                    "previous_image_digests golden_csv_sha256 checkpoint_compatibility")
    version(trust, "trust manifest")
    require(trust["purpose"] == "cirrus-s04-15-live-evidence", "signed manifest has the wrong purpose")
    require(trust["report_sha256"] == hashlib.sha256(report_raw).hexdigest(),
            "report differs from the signed evidence bundle")
    require(trust["checklist_sha256"] == hashlib.sha256(policy_raw).hexdigest(),
            "checklist differs from the signed checklist")
    for key in ("release", "performance_targets", "previous_image_digests", "golden_csv_sha256"):
        # The approval must match types as well as values (JSON true is not 1).
        require(json.dumps(trust[key], sort_keys=True) == json.dumps(report.get(key), sort_keys=True),
                f"{key} differs from the signed release inputs")
    return mapping(trust["checkpoint_compatibility"], "signed checkpoint compatibility")


def release_record(release, required_images):
    mapping(release, "runtime provenance", "commit host_id platform model_checksums image_digests")
    match(release["commit"], COMMIT, "full Git commit SHA")
    match(release["host_id"], IDENT, "designated host ID")
    match(release["platform"], PLATFORM, "target CPU platform")
    digests(release["model_checksums"], SHA256, "model checksums")
    digests(release["image_digests"], IMAGE, "observed image digests", required_images)


def local_artifact(root, value):
    require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", value),
            "artifact path must be relative to the evidence directory")
    path = PurePosixPath(value)
    require(not ({".", ".."} & set(value.split("/"))), "artifact path contains a traversal component")
    candidate = root.joinpath(*path.parts)
    require(candidate.resolve() == candidate and candidate.is_file(), "artifact file is missing or uses a symlink")
    with candidate.open("rb") as stream:
        require(candidate.stat().st_size > 0, "artifact file is empty")
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Evidence:
    def __init__(self, report, policy, mode, artifact_root, compatibility):
        self.report = report
        self.policy = policy
        self.mode = mode
        self.artifact_root = artifact_root.resolve()
        self.release = report["release"]
        self.artifacts = mapping(report["artifacts"], "artifacts")
        self.outcomes = []
        self.used = set()
        self.artifact_errors = {}
        self.verified_commits = set()
        self.compatibility = compatibility
        self.approvals_used = set()
        self.input_digests = {}

    def blocker(self, label, reason):
        self.outcomes.append((label, "BLOCKED", reason))

    def check(self, label, operation, *args):
        try:
            detail = operation(*args)
        except (InputError, OSError, RuntimeError) as exc:
            self.blocker(label, str(exc) if isinstance(exc, InputError) else "could not read local evidence")
        else:
            self.outcomes.append((label, "PASS", detail or ""))

    def lineage(self, commit):
        if self.mode == "fixture" or commit in self.verified_commits:
            return
        kind = git("cat-file", "-t", commit)
        require(kind.returncode == 0 and kind.stdout.strip() == b"commit", "evidence commit is unavailable in local Git")
        ancestor = git("merge-base", "--is-ancestor", commit, self.release["commit"])
        if ancestor.returncode != 0 and git("rev-parse", "--is-shallow-repository").stdout.strip() == b"true":
            raise InputError("available shallow Git history cannot establish evidence commit lineage")
        require(ancestor.returncode == 0, "evidence commit is outside the release candidate lineage")
        self.verified_commits.add(commit)

    def checkpoint_inputs(self, issue, commit):
        key = (issue, commit)
        if key not in self.input_digests:
            entries = tree_entries(commit, self.policy["checkpoint_inputs"][issue])
            self.input_digests[key] = hashlib.sha256(entries).hexdigest()
        return self.input_digests[key]

    def checkpoint_compatibility(self, ident, artifact, image_binding=None):
        issue, evidence_commit = artifact["issue"], artifact["commit"]
        candidate = self.release["commit"]
        if self.mode == "fixture" or issue not in CHECKPOINTS or evidence_commit == candidate:
            return
        previous = self.checkpoint_inputs(issue, evidence_commit)
        current = self.checkpoint_inputs(issue, candidate)
        if previous == current and image_binding is None:
            return
        difference = "historical Helm image digests differ from the candidate" if image_binding else (
            "checkpoint configuration changed since capture"
        )
        require(ident in self.compatibility,
                f"{issue} {difference}. Fresh evidence or signed compatibility required")
        self.approvals_used.add(ident)
        expected = {
            "issue": issue, "evidence_commit": evidence_commit, "candidate_commit": candidate,
            "evidence_inputs_sha256": previous, "candidate_inputs_sha256": current,
            "artifact_sha256": artifact["sha256"],
        }
        expected.update(image_binding or {})
        approval = mapping(self.compatibility[ident], "signed checkpoint approval", " ".join([*expected, "review"]))
        require(all(approval[field] == value for field, value in expected.items()),
                f"{issue} signed compatibility does not match the checkpoint artifact, commits, "
                "configuration inputs or Helm image digests")
        note(approval["review"], "independent checkpoint compatibility review")
        detail = "Independently reviewed Helm image change" if image_binding else "Independently reviewed configuration change"
        self.outcomes.append((f"Compatibility / {ident}", "PASS", detail))

    def verify_artifacts(self, helm_source):
        fixture = self.mode == "fixture"
        common = "issue scope origin host_id commit sha256"
        for ident, artifact in self.artifacts.items():
            try:
                match(ident, IDENT, "artifact ID")
                mapping(artifact, "artifact", f"{common} " + ("sample" if fixture else "path"))
                match(artifact["issue"], IDENT, "artifact issue")
                match(artifact["scope"], IDENT, "artifact scope")
                require(artifact["origin"] == ("fixture" if fixture else LIVE_ORIGIN),
                        "artifact origin conflicts with validation mode")
                require(artifact["host_id"] == self.release["host_id"], "artifact is bound to a different host")
                match(artifact["sha256"], SHA256, "artifact SHA-256")
                commit = match(artifact["commit"], COMMIT, "artifact commit")
                if artifact["issue"] not in CHECKPOINTS:
                    require(commit == self.release["commit"], "final evidence commit differs from the candidate")
                self.lineage(commit)
                if fixture:
                    sample = note(artifact["sample"], "fixture excerpt")
                    actual = hashlib.sha256(sample.encode()).hexdigest()
                else:
                    actual = local_artifact(self.artifact_root, artifact["path"])
                require(actual == artifact["sha256"], "artifact SHA-256 mismatch")
                # The Helm source also needs the runtime image comparison before any approval is evaluated.
                if ident != helm_source:
                    self.checkpoint_compatibility(ident, artifact)
            except (InputError, OSError, RuntimeError, UnicodeError) as exc:
                reason = str(exc) if isinstance(exc, InputError) else "could not read artifact"
                self.artifact_errors[ident] = reason
                label = ident if re.fullmatch(IDENT, ident) else "invalid ID"
                self.blocker(f"Artifact / {label}", reason)

    def artifact(self, ident, issue, scope="issue"):
        match(ident, IDENT, "artifact reference")
        require(ident in self.artifacts, f"missing artifact {ident}")
        require(ident not in self.artifact_errors, f"artifact {ident}: {self.artifact_errors.get(ident, '')}")
        artifact = self.artifacts[ident]
        require(artifact["issue"] == issue and artifact["scope"] == scope,
                f"artifact {ident} belongs to a different issue or run")
        self.used.add(ident)
        return artifact

    def observation(self, check, issue):
        mapping(check, "check", "status artifact observation")
        require(check["status"] == "pass", "check status must be pass (failed, skipped and unknown results block)")
        note(check["observation"], "check observation")
        self.artifact(check["artifact"], issue)
        return f"Evidence {check['artifact']}"

    def issue_checks(self):
        issues = mapping(self.report["issues"], "issues")
        if issues.keys() - self.policy["dependencies"].keys():
            self.blocker("Checklist coverage", "report contains an unknown issue")
        for issue, criteria in self.policy["dependencies"].items():
            if issue not in issues:
                self.blocker(issue, "missing mandatory issue")
                continue
            observations = issues[issue]
            if not isinstance(observations, dict):
                self.blocker(issue, "issue checks must be an object")
                continue
            codes = {code for criterion in criteria for code in criterion["checks"]}
            if observations.keys() - codes:
                self.blocker(issue, "report contains an unknown check")
            for criterion in criteria:
                for code in criterion["checks"]:
                    label = f"{issue} / {code}"
                    if code in observations:
                        self.check(label, self.observation, observations[code], issue)
                    else:
                        self.blocker(label, "missing mandatory check")

    def helm_source(self):
        checks = mapping(self.report["issues"], "issues").get("S03-21")
        if isinstance(checks, dict) and isinstance(checks.get(HELM_IMAGE_CHECK), dict):
            return checks[HELM_IMAGE_CHECK].get("artifact")
        return None

    def helm(self, ident):
        helm = mapping(self.report["helm"], "Helm evidence", "approved_image_digests observed_image_digests")
        required = self.policy["required_image_workloads"]
        approved = digests(helm["approved_image_digests"], IMAGE, "approved Helm images", required)
        observed = digests(helm["observed_image_digests"], IMAGE, "observed Helm images", required)
        require(observed == approved, "observed Helm images differ from their approved digests")
        if ident is None:
            return  # The checklist reports a missing or malformed Helm observation.
        source = self.artifact(ident, "S03-21")
        candidate = self.release["image_digests"]
        if source["commit"] == self.release["commit"]:
            require(observed == candidate, "candidate Helm images differ from the approved release")
        else:
            binding = {"historical_image_digests": observed, "candidate_image_digests": candidate}
            self.checkpoint_compatibility(ident, source, binding if observed != candidate else None)

    def burst(self, golden):
        burst = mapping(self.report["burst"], "burst",
                        "export_sha256 replica_cap submitted_jobs completed_jobs lost_jobs samples")
        require(burst["export_sha256"] == golden, "reviewed burst checkpoint export differs from the golden CSV")
        cap = number(burst["replica_cap"], "replica cap", positive=True, integer=True)
        submitted = number(burst["submitted_jobs"], "submitted jobs", positive=True, integer=True)
        completed = number(burst["completed_jobs"], "completed jobs", integer=True)
        lost = number(burst["lost_jobs"], "lost jobs", integer=True)
        require(completed == submitted and lost == 0, "burst job counts show lost or incomplete jobs")
        samples = burst["samples"]
        require(isinstance(samples, list) and len(samples) >= 3, "missing ordered lag and replica samples")
        lags, replicas = [], []
        for sample in samples:
            mapping(sample, "burst sample", "lag replicas")
            lags.append(number(sample["lag"], "Kafka lag", integer=True))
            replicas.append(number(sample["replicas"], "observed replicas", integer=True))
        require(lags[-1] == 0 and max(lags) > lags[0], "Kafka lag did not rise and return to zero")
        first_rise = next(i for i, lag in enumerate(lags) if lag > lags[0])
        require(any(replicas[i] > replicas[0] and lags[i] > 0 for i in range(first_rise, len(lags)))
                and max(replicas) <= cap,
                "recognition replicas did not scale up during the burst within the cap")

    def deployment(self, run, golden, targets, frozen):
        mapping(run, "clean deployment",
                "run_id installation_id started_at finished_at operator_id clean_start_artifact runner_artifact "
                "collector_artifact runtime functional_tests export_sha256 performance brief_observations")
        ident = match(run["run_id"], IDENT, "run ID")
        match(run["installation_id"], IDENT, "clean DevStack installation ID")
        match(run["operator_id"], IDENT, "deployment operator ID")
        start = utc(run["started_at"], "deployment start")
        end = utc(run["finished_at"], "deployment finish")
        require(frozen < start < end, "performance targets must be frozen before the clean deployment starts")
        captured = [self.artifact(run[key], "S04-18", ident)["sha256"] for key in RUN_ARTIFACTS]
        require(len(set(captured)) == len(captured), "clean-start, runner and collector artifacts must be distinct")
        release_record(run["runtime"], self.policy["required_image_workloads"])
        require(run["runtime"] == self.release, "observed commit, host, CPU, model or image digests differ from the release")
        tests = mapping(run["functional_tests"], "functional tests")
        mandatory = set(self.policy["mandatory_functional_tests"])
        missing = sorted(mandatory - tests.keys())
        require(not missing, f"missing mandatory functional tests: {', '.join(missing)}")
        for key, result in tests.items():
            match(key, IDENT, "functional test ID")
            require(result == "pass", f"functional test {key} is failed, skipped or malformed")
        require(run["export_sha256"] == golden, "deployment P/A export differs from the golden CSV")
        perf = mapping(run["performance"], "performance observations",
                       "workload sample_count p95_ms photos_per_minute peak_ram_mib errors")
        samples = number(perf["sample_count"], "performance sample count", positive=True, integer=True)
        require(perf["workload"] == targets["workload"] and samples >= targets["min_sample_count"],
                "deployment performance workload or sample count differs from the frozen plan")
        number(perf["peak_ram_mib"], "peak RAM", positive=True)
        p95 = number(perf["p95_ms"], "p95 latency", positive=True)
        throughput = number(perf["photos_per_minute"], "throughput", positive=True)
        require(number(perf["errors"], "performance errors", integer=True) == 0
                and p95 <= targets["max_p95_ms"] and throughput >= targets["min_photos_per_minute"],
                "deployment missed frozen latency or throughput targets or recorded errors")
        brief = mapping(run["brief_observations"], "brief observations")
        missing = sorted(self.policy["brief_requirements"].keys() - brief.keys())
        require(not missing, f"missing brief requirement observations: {', '.join(missing)}")
        require(brief.keys() <= self.policy["brief_requirements"].keys(), "unknown brief requirement in run bundle")
        for item, observation in brief.items():
            mapping(observation, f"brief requirement {item}", "status observation")
            require(observation["status"] == "observed", f"brief requirement {item} has no accepted observation")
            note(observation["observation"], f"brief requirement {item}")
        return start, end, set(captured)

    def deployments(self, golden):
        targets = mapping(self.report["performance_targets"], "frozen targets",
                          "frozen_at workload min_sample_count max_p95_ms min_photos_per_minute")
        note(targets["workload"], "frozen performance workload")
        number(targets["min_sample_count"], "frozen minimum sample count", positive=True, integer=True)
        frozen = utc(targets["frozen_at"], "target freeze time")
        number(targets["max_p95_ms"], "frozen p95 target", positive=True)
        number(targets["min_photos_per_minute"], "frozen throughput target", positive=True)
        runs = self.report["deployments"]
        require(isinstance(runs, list) and len(runs) == 2, "exactly two clean deployment runs are required")
        reviewed = []
        for index, run in enumerate(runs, 1):
            try:
                reviewed.append(self.deployment(run, golden, targets, frozen))
            except InputError as exc:
                self.blocker(f"S04-18 / clean deployment {index}", str(exc))
        require(len(reviewed) == 2, "both clean deployment runs must qualify")
        first, second = sorted(reviewed)
        require(runs[0]["run_id"] != runs[1]["run_id"] and runs[0]["installation_id"] != runs[1]["installation_id"],
                "clean deployment run ID or installation ID was reused")
        require(first[1] <= second[0], "clean deployments overlap on the designated host")
        require(first[2].isdisjoint(second[2]), "clean deployment evidence bytes were reused between runs")
        return "Two distinct installations with matching runtime provenance and qualifying results"

    def run_scope(self, run_id):
        match(run_id, IDENT, "clean deployment reference")
        require(isinstance(self.report["deployments"], list)
                and any(isinstance(run, dict) and run.get("run_id") == run_id for run in self.report["deployments"]),
                "reference is outside the clean deployment runs")
        return run_id

    def walkthrough(self):
        data = mapping(self.report["walkthrough"], "independent walkthrough",
                       "run_id tester_id record_artifact screenshot_artifact limitations")
        scope = self.run_scope(data["run_id"])
        tester = match(data["tester_id"], IDENT, "independent tester ID")
        require(all(isinstance(run, dict) and run.get("operator_id") != tester for run in self.report["deployments"]),
                "walkthrough tester also operated a clean deployment")
        note(data["limitations"], "deployment limitations")
        record = self.artifact(data["record_artifact"], "S04-18", scope)
        screenshots = self.artifact(data["screenshot_artifact"], "S04-18", scope)
        require(record["sha256"] != screenshots["sha256"], "walkthrough and screenshot artifacts must be distinct")
        return f"Evidence {data['record_artifact']} and {data['screenshot_artifact']}"

    def demo(self):
        data = mapping(self.report["demo"], "live demo", "run_id duration_seconds recording_artifact restore_artifact")
        scope = self.run_scope(data["run_id"])
        require(number(data["duration_seconds"], "video duration", positive=True) <= 600, "video exceeds 10 minutes")
        record = self.artifact(data["recording_artifact"], "S04-19", scope)
        restore = self.artifact(data["restore_artifact"], "S04-19", scope)
        require(record["sha256"] != restore["sha256"], "recording and restore artifacts must be distinct")
        return f"Evidence {data['recording_artifact']} and {data['restore_artifact']}"

    def rollback(self):
        fields = "tests_passed_at deployed_at restored_at post_rollback_passed_at"
        data = mapping(self.report["rollback"], "rollback", fields + " deployed_image_digests restored_image_digests")
        times = [utc(data[key], key) for key in fields.split()]
        require(times == sorted(set(times)), "CI, live deployment, restore and post-rollback workflow are out of order")
        required = self.policy["required_image_workloads"]
        deployed = digests(data["deployed_image_digests"], IMAGE, "observed deployed images", required)
        restored = digests(data["restored_image_digests"], IMAGE, "observed restored images", required)
        previous = digests(self.report["previous_image_digests"], IMAGE, "previous release images", required)
        require(deployed == self.release["image_digests"], "observed deployment differs from the approved candidate digests")
        require(restored == previous and restored != deployed,
                "rollback did not restore a distinct previous release with the approved digests")

    def validate(self):
        try:
            self.lineage(self.release["commit"])
            commit = self.release["commit"]
            if self.mode == "live":
                golden_bytes = candidate_file(commit, GOLDEN_CSV)
                model_bytes = candidate_file(commit, MODEL_LOCK)
            else:
                golden_bytes = (ROOT / GOLDEN_CSV).read_bytes()
                model_bytes = (ROOT / MODEL_LOCK).read_bytes()
            golden = hashlib.sha256(golden_bytes).hexdigest()
            match(self.report["golden_csv_sha256"], SHA256, "expected golden CSV SHA-256")
            require(golden == self.report["golden_csv_sha256"], "expected golden CSV differs from the release candidate file")
            pins = pinned_models(model_bytes)
            observed = self.release["model_checksums"]
            missing = sorted(pins.keys() - observed.keys())
            require(not missing, f"missing required model checksums: {', '.join(missing)}")
            require(observed == pins, "release model checksums differ from the selected model lock pins")
        except InputError as exc:
            self.blocker("Release inputs", str(exc))
            return
        self.outcomes.append(("Release inputs", "PASS", "Golden CSV and selected model checksums verified"))
        helm_source = self.helm_source()
        self.verify_artifacts(helm_source)
        self.issue_checks()
        self.check("S03-21 / observed Helm images", self.helm, helm_source)
        if self.compatibility.keys() - self.approvals_used:
            self.blocker("Checkpoint compatibility", "signed manifest contains unused compatibility approvals")
        self.check("S03-24 / measured burst and export", self.burst, golden)
        self.check("S04-18 / two clean deployment bundles", self.deployments, golden)
        self.check("S04-18 / independent walkthrough", self.walkthrough)
        self.check("S04-19 / recording and snapshot restore", self.demo)
        self.check("S04-20 / release and rollback digests", self.rollback)
        if self.artifacts.keys() - self.used - self.artifact_errors.keys():
            self.blocker("Artifact coverage", "bundle contains unreferenced evidence artifacts")


def print_report(mode, outcomes, code, candidate=None):
    status = {1: "BLOCKED", 2: "INPUT ERROR"}.get(code)
    if status is None:
        status = "CHECKLIST TEST PASS" if mode == "fixture" else "LIVE EVIDENCE QUALIFIED"
    print(f"# CIRRUS S04-15 — {status}\n\nValidation mode: {mode}")
    if candidate:
        print(f"\nCandidate: {candidate}")
    if mode == "fixture":
        print("\nScope: synthetic checklist test only")
    blockers = sum(verdict != "PASS" for _, verdict, _ in outcomes)
    print(f"\nBlocking findings: {blockers}")
    print("\n| Check | Result | Evidence or reason |\n| --- | --- | --- |")
    for label, verdict, detail in sorted(outcomes, key=lambda row: row[1] == "PASS"):
        print(f"| {label} | {verdict} | {detail} |")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("fixture", "live"), required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--artifact-root", type=Path, help="directory of live evidence, defaults to report directory")
    parser.add_argument("--trust-manifest", type=Path)
    parser.add_argument("--trust-signature", type=Path)
    parser.add_argument("--trusted-public-key", type=Path)
    args = parser.parse_args(argv)
    try:
        raw = args.report.read_bytes()
        report = mapping(read_json(raw, "release report"), "release report")
        version(report, "release report")
        origin = "fixture" if args.mode == "fixture" else LIVE_ORIGIN
        if report.get("origin") != origin:
            print_report(args.mode, [("Evidence origin", "BLOCKED", f"mode requires {origin} evidence")], 1)
            return 1
        policy_raw = POLICY.read_bytes()
        policy = load_policy(policy_raw)
        artifact_root = (args.artifact_root or args.report.resolve().parent).resolve()
        compatibility = {}
        if args.mode == "live":
            try:
                compatibility = verify_trust(args, raw, policy_raw, report, artifact_root)
            except InputError as exc:
                print_report(args.mode, [("Independent provenance", "BLOCKED", str(exc))], 1)
                return 1
        mapping(report, "release report",
                "schema_version origin release performance_targets previous_image_digests issues artifacts "
                "helm burst deployments walkthrough demo rollback golden_csv_sha256")
        release_record(report["release"], policy["required_image_workloads"])
        evidence = Evidence(report, policy, args.mode, artifact_root, compatibility)
        evidence.validate()
        code = int(any(verdict == "BLOCKED" for _, verdict, _ in evidence.outcomes))
        print_report(args.mode, evidence.outcomes, code, report["release"]["commit"])
        return code
    except InputError as exc:
        print_report(args.mode, [("Input", "ERROR", str(exc))], 2)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        print_report(args.mode, [("Input", "ERROR", "could not read input or execute the local verifier")], 2)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
