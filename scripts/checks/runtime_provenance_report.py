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
    result = subprocess.run(["git", "--no-replace-objects", "-C", str(checkout), *args],
                            capture_output=True, check=False, timeout=30,
                            env={**os.environ, "GIT_NO_LAZY_FETCH": "1"})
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
    return {"name": "cirrus", "namespace": "cirrus", "revision": revision,
            "description": info["description"]}


def witness_record(value, *, commit, installation_id, context, namespace_uid, revision, now):
    fields = {"schemaVersion", "kind", "commitSha", "installationId", "context", "namespaceUid",
              "helmRevision", "witnessedAt", "operator", "witness", "cleanCheckout", "evidenceReference"}
    require(isinstance(value, dict) and set(value) == fields, "invalid installation witness record")
    require(type(value["schemaVersion"]) is int and value["schemaVersion"] == 1
            and value["kind"] == "cirrus.witnessed-install", "invalid witness schema")
    require(value["commitSha"] == commit and value["installationId"] == installation_id
            and value["context"] == context and value["namespaceUid"] == namespace_uid
            and type(value["helmRevision"]) is int and value["helmRevision"] == revision,
            "witness record does not match the observed installation")
    require(value["cleanCheckout"] is True and utc(value["witnessedAt"]) <= now,
            "witness record must describe a past clean-checkout installation")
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
    for image in images:
        pin = pins[PINS[image["workload"]]]
        match = observations.IMAGE_ID.fullmatch(pin.get("current", ""))
        reference = pin.get("k3s_reference") if image["workload"] == "gateway" else pin.get("current")
        require(match and match.group(1) != "sha256:" + "0" * 64 and reference,
                "a release image is not pinned")
        require(image["digest"] == match.group(1) and image["reference"] == reference,
                "observed runtime image differs from the release pin")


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


def collect_report(reader, checkout, witness, *, commit, installation_id, run_id, now=None):
    require(all(isinstance(value, str) and IDENT.fullmatch(value) for value in (installation_id, run_id)),
            "invalid run or installation identifier")
    now = now or datetime.now(timezone.utc)
    checkout = checkout_identity(checkout, commit)
    release_before = release_identity(reader.helm_status(), commit)
    namespace_before = reader.get("namespace", name="cirrus")["metadata"]["uid"]
    require(isinstance(namespace_before, str) and namespace_before, "missing namespace UID")
    witness_record(witness, commit=commit, installation_id=installation_id, context=reader.context,
                   namespace_uid=namespace_before, revision=release_before["revision"], now=now)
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
    require(models_before == models_after == checked_models(checkout), "model observation changed or differs from the lock")
    check_pins(checkout, images)
    require(release_identity(reader.helm_status(), commit) == release_before
            and reader.get("namespace", name="cirrus")["metadata"]["uid"] == namespace_before,
            "installation changed during collection")
    checkout_identity(checkout, commit)
    return {"schemaVersion": 1, "kind": "cirrus.runtime-provenance",
            "collectedAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "runId": run_id,
            "installationId": installation_id, "commitSha": commit,
            "models": [{"id": ident, "sha256": models_after[ident]} for ident in sorted(models_after)],
            "images": images, "evidence": {"method": "witnessed-install-and-model-file-startup-observations",
                "limitations": LIMITATIONS, "helm": release_before, "namespaceUid": namespace_before,
                "witnessRecordSha256": hashlib.sha256(json.dumps(witness, sort_keys=True).encode()).hexdigest(),
                "workerStartup": startup, "briefRequirementFields": brief_requirement_fields(checkout)}}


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
        witness = json.loads(args.witness_record.read_bytes())
        report = collect_report(RuntimeReader(args.context), args.checkout, witness, commit=args.commit_sha,
                                installation_id=args.installation_id, run_id=args.run_id)
        write_report(args.output, report)
    except Exception:
        print("FAIL: incomplete, invalid or unstable observations; no report accepted", file=sys.stderr)
        return 1
    print("Runtime report written using the checkpoint's explicitly limited indirect evidence method.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
