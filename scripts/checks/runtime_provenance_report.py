"""Collect the checkpoint's explicitly indirect runtime-provenance report (#71).

The witness record is a human attestation, not a signature verified by this tool.
Current model files and startup logs do not prove the exact bytes in memory.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.checks import runtime_provenance_observations as observations  # noqa: E402

Error = observations.ObservationError
IDENT = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
COMMIT = re.compile(r"[a-f0-9]{40}\Z")
STARTUP = "Recognition consumer joined its group and received a partition assignment"
PINS = {"auth": "cirrus-auth", "students": "cirrus-students", "attendance": "cirrus-attendance",
        "attendance-finalizer": "cirrus-attendance", "notifications": "cirrus-notifications",
        "recognition": "cirrus-recognition", "recognition-api": "cirrus-recognition",
        "teacher-web": "cirrus-teacher-web", "postgresql": "postgres", "kafka": "kafka",
        "gateway": "traefik"}
LIMITATIONS = ["Witness identity and the installation event are human attestations, not independently authenticated by this tool.",
               "Stable model-file hashes and the worker startup log are indirect evidence; they do not prove exact bytes in memory.",
               "This runtime report does not establish all brief requirements or a successful workflow/burst run."]
SAFE_REFUSALS = {
    "deployment checkout is not clean": "deployment checkout is not clean",
    "deployment checkout does not match Y": "deployment checkout does not match Y",
    "deployment checkout must be the repository root": "deployment checkout must be the repository root",
    "a full checkout is required": "a full checkout is required",
    "cannot verify the deployment checkout": "cannot verify the deployment checkout",
    "Helm release is not deployed with the expected Y description":
        "Helm release must be deployed with description Y=<full approved Y SHA>",
    "cannot read the Helm release": "cannot read the Helm release; check context and namespace permissions",
    "witness record does not match the observed installation": "witness record does not match the observed installation",
    "model observation changed during collection": "model observation changed during collection",
    "Helm installation timestamp is missing or invalid": "Helm installation timestamp is missing or invalid",
    "unexpected selected model set": "unexpected selected model set",
    "installation changed during collection": "installation changed during collection",
    "worker startup observation is missing": "worker startup observation is missing",
    "witness time is before the observed Helm installation":
        "witnessedAt must not be before Helm last_deployed",
    "witness record does not match Helm last_deployed":
        "helmLastDeployed must equal Helm info.last_deployed exactly as printed",
    "deployment chart has ignored or hidden changes":
        "deployment chart has ignored files or Git-hidden changes",
    "report must be outside the deployment checkout": "report must be outside the deployment checkout",
}


def require(condition, message):
    if not condition:
        raise Error(message)


def utc(value):
    require(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z", value),
            "a UTC timestamp ending in Z is required")
    try:
        result = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise Error("invalid UTC timestamp") from exc
    require(result.utcoffset().total_seconds() == 0, "invalid UTC timestamp")
    return result


def git(checkout, *args):
    # Caller Git overrides must not redirect observations to another repository
    # or hide changes through an alternate index/work tree.
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith("GIT_")}
    environment["GIT_NO_LAZY_FETCH"] = "1"
    # Repository-local config can also hide changes: an fsmonitor hook can report "nothing
    # changed" and the untracked cache can skip a scan. Observe without either.
    result = subprocess.run(["git", "--no-replace-objects", "-c", "core.fsmonitor=false",
                             "-c", "core.untrackedCache=false", "-C", str(checkout), *args],
                            capture_output=True, check=False, timeout=30,
                            env=environment)
    require(result.returncode == 0, "cannot verify the deployment checkout")
    return result.stdout.decode("utf-8").strip()


def checkout_identity(checkout, commit):
    checkout = Path(checkout).resolve(strict=True)
    require(isinstance(commit, str) and COMMIT.fullmatch(commit), "invalid deployed commit")
    require(Path(git(checkout, "rev-parse", "--show-toplevel")).resolve() == checkout,
            "deployment checkout must be the repository root")
    require(git(checkout, "rev-parse", "--is-shallow-repository") == "false", "a full checkout is required")
    require(git(checkout, "rev-parse", "HEAD") == commit, "deployment checkout does not match Y")
    require(not git(checkout, "status", "--porcelain", "--untracked-files=normal"),
            "deployment checkout is not clean")
    # Helm renders every file under the chart, including ones Git ignores, and Git status
    # hides edits to files marked skip-worktree or assume-unchanged (ls-files -v: not "H").
    require(not git(checkout, "status", "--porcelain", "--ignored", "--untracked-files=all", "--",
                    "infrastructure/kubernetes/charts")
            and all(line.startswith("H ") for line in git(checkout, "ls-files", "-v").splitlines()),
            "deployment chart has ignored or hidden changes")
    return checkout


class RuntimeReader(observations.KubectlReader):
    def helm_status(self):
        command = ["helm", "--kube-context", self.context, "status", "cirrus", "--namespace", "cirrus", "-o", "json"]
        result = subprocess.run(command, capture_output=True, check=False, timeout=self.timeout)
        require(result.returncode == 0, "cannot read the Helm release")
        value = json.loads(result.stdout)
        require(isinstance(value, dict), "invalid Helm status")
        return value

    def startup_log(self, pod_name, started_at):
        utc(started_at)
        require(isinstance(pod_name, str) and re.fullmatch(r"[a-z0-9]([-a-z0-9.]*[a-z0-9])?", pod_name),
                "invalid recognition pod name")
        command = [self.executable, "--context", self.context, "logs", "--namespace", "cirrus",
                   pod_name, "--container", "recognition", "--since-time", started_at,
                   "--timestamps=true", "--limit-bytes=262144"]
        result = subprocess.run(command, capture_output=True, check=False, timeout=self.timeout)
        require(result.returncode == 0 and STARTUP.encode() in result.stdout, "worker startup observation is missing")
        return hashlib.sha256(result.stdout).hexdigest()


def release_identity(value, commit):
    require(isinstance(value, dict) and value.get("name") == "cirrus" and value.get("namespace") == "cirrus",
            "unexpected Helm release identity")
    info = value.get("info") or {}
    require(info.get("status") == "deployed" and info.get("description") in (commit, "Y=" + commit),
            "Helm release is not deployed with the expected Y description")
    revision = value.get("version")
    require(type(revision) is int and revision > 0, "Helm release revision is missing")
    deployed = info.get("last_deployed")
    require(isinstance(deployed, str) and re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})", deployed),
        "Helm installation timestamp is missing or invalid")
    try:
        deployed_at = datetime.fromisoformat(deployed.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError as exc:
        raise Error("Helm installation timestamp is missing or invalid") from exc
    return {"name": "cirrus", "namespace": "cirrus", "revision": revision,
            "description": info["description"], "lastDeployed": deployed_at.isoformat().replace("+00:00", "Z"),
            "lastDeployedRaw": deployed}


def witness_record(value, *, commit, installation_id, context, namespace_uid, revision, deployed_at,
                   deployed_raw, now):
    fields = {"schemaVersion", "kind", "commitSha", "installationId", "context", "namespaceUid",
              "helmRevision", "helmLastDeployed", "witnessedAt", "operator", "witness", "cleanCheckout",
              "evidenceReference"}
    require(isinstance(value, dict) and set(value) == fields, "invalid installation witness record")
    require(type(value["schemaVersion"]) is int and value["schemaVersion"] == 1
            and value["kind"] == "cirrus.witnessed-install", "invalid witness schema")
    require(value["commitSha"] == commit and value["installationId"] == installation_id
            and value["context"] == context and value["namespaceUid"] == namespace_uid
            and type(value["helmRevision"]) is int and value["helmRevision"] == revision,
            "witness record does not match the observed installation")
    require(value["cleanCheckout"] is True and utc(value["witnessedAt"]) <= now,
            "witness record must describe a past clean-checkout installation")
    # Bound to the observed installation by value, not by a time window: post-install Jobs can
    # run longer than any fixed window. witnessedAt records when the operator saw it complete.
    require(isinstance(value["helmLastDeployed"], str) and value["helmLastDeployed"] == deployed_raw,
            "witness record does not match Helm last_deployed")
    require(utc(value["witnessedAt"]) >= utc(deployed_at).replace(microsecond=0),
            "witness time is before the observed Helm installation")
    require(all(isinstance(value[key], str) and IDENT.fullmatch(value[key]) for key in ("operator", "witness"))
            and value["operator"] != value["witness"], "a distinct human witness is required")
    reference = value["evidenceReference"]
    require(isinstance(reference, str) and reference.startswith("https://github.com/nine11-tech/CIRRUS/issues/61#issuecomment-")
            and reference.rsplit("-", 1)[-1].isdigit(), "witness evidence must reference a recorded #61 installation event")


def checked_models(checkout):
    lock = json.loads((checkout / "services/recognition/experiments/models.lock.json").read_bytes())
    selected = lock.get("selected", [])
    require(len(selected) == len(observations.MODEL_FILES) and set(selected) == set(observations.MODEL_FILES),
            "unexpected selected model set")
    records = [item for item in lock["models"] if item["id"] in selected]
    require(len(records) == len(selected), "selected model entries are missing or repeated")
    models = {item["id"]: item["sha256"] for item in records}
    require(set(models) == set(observations.MODEL_FILES)
            and all(isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) for value in models.values()),
            "invalid model lock")
    return models


def check_pins(checkout, images):
    pins = tomllib.loads((checkout / "infrastructure/versions.toml").read_text())["images"]
    require(len(images) == len(PINS) and {image["workload"] for image in images} == set(PINS),
            "runtime workload set is incomplete")
    mismatches = []
    for image in images:
        pin = pins[PINS[image["workload"]]]
        match = observations.IMAGE_ID.fullmatch(pin.get("current", ""))
        reference = pin.get("k3s_reference") if image["workload"] == "gateway" else pin.get("current")
        require(match and match.group(1) != "sha256:" + "0" * 64 and reference,
                "a release image is not pinned")
        for field, expected in (("digest", match.group(1)), ("reference", reference)):
            if image[field] != expected:
                mismatches.append({"workload": image["workload"], "field": field})
    return mismatches


def brief_requirement_fields(checkout):
    policy = json.loads((checkout / "config/release-checklist.json").read_bytes())
    requirements = policy.get("brief_requirements")
    require(isinstance(requirements, dict) and requirements, "brief requirement map is missing")
    return {key: {"briefLines": lines,
                  "bundleField": "deployments[].brief_observations." + key,
                  "requiredFields": ["status", "observation"]}
            for key, lines in requirements.items()}


def worker_startup(reader, pods):
    logs = []
    for pod in pods:
        container = next(item for item in pod["spec"]["containers"] if item["name"] == "recognition")
        require(not container.get("envFrom") and not container.get("args"), "worker startup configuration is not explicit")
        command = container.get("command")
        require(not command or command == ["python3", "-B", "-m", "services.recognition.consumer"],
                "unexpected worker entry point")
        factory = [item for item in container.get("env", []) if item.get("name") == "CIRRUS_RECOGNITION_FACTORY"]
        require(not factory or (len(factory) == 1 and factory[0].get("value") == "services.recognition.runtime:build"
                                and "valueFrom" not in factory[0]), "unexpected worker model factory")
        state = next(item for item in pod["status"]["containerStatuses"] if item["name"] == "recognition")
        started_at = state["state"]["running"].get("startedAt")
        logs.append({"podUid": pod["metadata"]["uid"], "containerId": state["containerID"],
                     "startedAt": started_at,
                     "startupLogSha256": reader.startup_log(pod["metadata"]["name"], started_at)})
    return logs


def collect_report(reader, checkout, witness, *, witness_bytes, commit, installation_id, run_id, now=None):
    require(isinstance(witness_bytes, bytes) and json.loads(witness_bytes) == witness,
            "witness bytes do not match the parsed record")
    require(all(isinstance(value, str) and IDENT.fullmatch(value) for value in (installation_id, run_id)),
            "invalid run or installation identifier")
    now = now or datetime.now(timezone.utc)
    checkout = checkout_identity(checkout, commit)
    release_before = release_identity(reader.helm_status(), commit)
    namespace_before = reader.get("namespace", name="cirrus")["metadata"]["uid"]
    require(isinstance(namespace_before, str) and namespace_before, "missing namespace UID")
    witness_record(witness, commit=commit, installation_id=installation_id, context=reader.context,
                   namespace_uid=namespace_before, revision=release_before["revision"],
                   deployed_at=release_before["lastDeployed"], deployed_raw=release_before["lastDeployedRaw"],
                   now=now)
    before = observations._image_snapshot(reader)
    models_before = observations._current_model_files(reader, before)
    startup = worker_startup(reader, before["recognition"][1])
    middle = observations._image_snapshot(reader)
    observations._compare_image_snapshots(before, middle)
    observations._require_stable_model_mounts(before, middle)
    models_after = observations._current_model_files(reader, middle)
    after = observations._image_snapshot(reader)
    images = observations._compare_image_snapshots(before, after)
    observations._require_stable_model_mounts(middle, after)
    require(models_before == models_after, "model observation changed during collection")
    expected_models = checked_models(checkout)
    image_mismatches = check_pins(checkout, images)
    require(release_identity(reader.helm_status(), commit) == release_before
            and reader.get("namespace", name="cirrus")["metadata"]["uid"] == namespace_before,
            "installation changed during collection")
    checkout_identity(checkout, commit)
    return {"schemaVersion": 1, "kind": "cirrus.runtime-provenance",
            "collectedAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "runId": run_id,
            "installationId": installation_id, "commitSha": commit,
            "models": [{"id": ident, "sha256": models_after[ident]} for ident in sorted(models_after)],
            "images": images, "evidence": {"method": "witnessed-install-and-model-file-startup-observations",
                "limitations": LIMITATIONS,
                "helm": {key: value for key, value in release_before.items() if key != "lastDeployedRaw"},
                "namespaceUid": namespace_before,
                "witnessRecordSha256": hashlib.sha256(witness_bytes).hexdigest(),
                "workerStartup": startup, "briefRequirementFields": brief_requirement_fields(checkout),
                "observedMismatches": {"images": image_mismatches,
                    "models": [ident for ident in sorted(models_after)
                               if models_after[ident] != expected_models[ident]]}}}


def write_report(path, report):
    path = Path(path)
    parent = path.parent.resolve(strict=True)
    require(parent.stat().st_uid == os.geteuid() and not parent.stat().st_mode & 0o022,
            "report directory must be owned by the operator and not writable by others")
    require(not path.is_symlink(), "report output may not be a symlink")
    descriptor, temporary = tempfile.mkstemp(prefix="." + path.name + ".", dir=parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(report, stream, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, parent / path.name)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True)
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--witness-record", required=True, type=Path)
    parser.add_argument("--commit-sha", required=True)
    parser.add_argument("--installation-id", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        require(not args.output.resolve().is_relative_to(args.checkout.resolve()), "report must be outside the deployment checkout")
        witness_bytes = args.witness_record.read_bytes()
        witness = json.loads(witness_bytes)
        report = collect_report(RuntimeReader(args.context), args.checkout, witness,
                                witness_bytes=witness_bytes, commit=args.commit_sha,
                                installation_id=args.installation_id, run_id=args.run_id)
        write_report(args.output, report)
    except Error as exc:
        # Only fixed, reviewed messages may leave the process; do not expose
        # arbitrary exception text, Kubernetes output, paths or credentials.
        reason = SAFE_REFUSALS.get(str(exc), "incomplete, invalid or unstable observations")
        print(f"FAIL: {reason}; no report accepted", file=sys.stderr)
        return 1
    except Exception:
        print("FAIL: incomplete, invalid or unstable observations; no report accepted", file=sys.stderr)
        return 1
    print("Runtime report written using the checkpoint's explicitly limited indirect evidence method.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
