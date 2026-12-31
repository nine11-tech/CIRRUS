"""Fail-closed helpers for runtime image observations (S04-10 preparation).

This module does not produce a provenance report or collect model evidence.
Callers must obtain pod and node objects from the live cluster and bind the
observation to a verified deployed commit before using it for acceptance.
"""

import argparse
import json
import posixpath
import re
import subprocess
import sys

IMAGE_ID = re.compile(r"[^\s@]+@(sha256:[a-f0-9]{64})\Z")
PLATFORMS = {"amd64", "arm64"}
MODEL_FILES = {"sface-fp32": "face_recognition_sface_2021dec.onnx",
               "yunet-fp32": "face_detection_yunet_2023mar.onnx"}
# (workload, namespace, controller kind, controller name, container name).
# The gateway is the k3s Traefik Deployment, outside the CIRRUS namespace.
WORKLOADS = tuple((name, "cirrus", "Deployment", "cirrus-" + name, name) for name in (
    "auth", "students", "attendance", "attendance-finalizer", "notifications", "recognition",
    "recognition-api", "teacher-web",
)) + (("postgresql", "cirrus", "StatefulSet", "cirrus-postgres", "postgres"),
      ("kafka", "cirrus", "StatefulSet", "cirrus-kafka", "kafka"),
      ("gateway", "kube-system", "Deployment", "traefik", "traefik"))


class ObservationError(ValueError):
    """A workload does not have one unambiguous runtime observation."""


def _controller_uid(obj, kind):
    refs = (obj.get("metadata") or {}).get("ownerReferences") or []
    owners = [ref for ref in refs if ref.get("controller") is True and ref.get("kind") == kind]
    return owners[0].get("uid") if len(owners) == 1 else None


def select_controller_pods(controller, pods, replicasets=()):
    """Select pods owned by a named Deployment or StatefulSet, rejecting incomplete rollouts.

    The caller must retrieve the named controller, all relevant ReplicaSets, and pods from the
    live API in the same namespace. Deployment pods belong to ReplicaSets, not the Deployment.
    The result is a snapshot and must be rechecked before acceptance evidence is written.
    """
    metadata, spec = controller.get("metadata") or {}, controller.get("spec") or {}
    status = controller.get("status") or {}
    uid, namespace = metadata.get("uid"), metadata.get("namespace")
    kind = controller.get("kind")
    generation, observed = metadata.get("generation"), status.get("observedGeneration")
    desired = spec.get("replicas", 1)
    if kind not in ("Deployment", "StatefulSet") or not uid or not namespace:
        raise ObservationError("missing controller identity or unsupported kind")
    if type(desired) is not int or desired < 1 or type(generation) is not int or type(observed) is not int:
        raise ObservationError("missing controller generation or positive replica count")
    if (observed < generation or status.get("readyReplicas", 0) != desired
            or status.get("updatedReplicas", 0) != desired):
        raise ObservationError("controller has not observed its generation or is not fully ready")
    if kind == "Deployment" and status.get("availableReplicas", 0) != desired:
        raise ObservationError("deployment replicas are not all available")
    if kind == "StatefulSet" and (not status.get("currentRevision")
                                  or status.get("currentRevision") != status.get("updateRevision")):
        raise ObservationError("statefulset revision is missing or still changing")
    if kind == "Deployment":
        owners = {rs.get("metadata", {}).get("uid") for rs in replicasets
                  if (rs.get("metadata") or {}).get("namespace") == namespace
                  and _controller_uid(rs, "Deployment") == uid}
        owners.discard(None)
        owner_kind = "ReplicaSet"
    else:
        owners, owner_kind = {uid}, "StatefulSet"
    selected = [pod for pod in pods if (pod.get("metadata") or {}).get("namespace") == namespace
                and _controller_uid(pod, owner_kind) in owners]
    if len(selected) != desired or any((pod.get("metadata") or {}).get("deletionTimestamp") for pod in selected):
        raise ObservationError("controller pod count is incomplete, ambiguous, or terminating")
    return selected


def pod_snapshot(pods, container_name):
    """Fingerprint live workload identity so collection can reject a restart or rollout.

    This does not prove which model bytes were loaded; it only detects changes in pod,
    container or image identity between two independently acquired API observations.
    """
    result = {}
    for pod in pods:
        metadata, spec, status = pod.get("metadata") or {}, pod.get("spec") or {}, pod.get("status") or {}
        uid = metadata.get("uid")
        containers = [c for c in spec.get("containers", []) if c.get("name") == container_name]
        states = [c for c in status.get("containerStatuses", []) if c.get("name") == container_name]
        if not uid or uid in result or len(containers) != 1 or len(states) != 1 or metadata.get("deletionTimestamp"):
            raise ObservationError("missing, duplicate, or terminating pod identity")
        state = states[0]
        if (status.get("phase") != "Running" or not state.get("ready")
                or not (state.get("state") or {}).get("running") or not state.get("containerID")
                or type(state.get("restartCount")) is not int or state["restartCount"] < 0):
            raise ObservationError("container identity is missing or not ready")
        if not spec.get("nodeName") or not containers[0].get("image") or not state.get("imageID"):
            raise ObservationError("pod image or node identity is missing")
        result[uid] = (spec["nodeName"], containers[0]["image"], state["imageID"],
                       state["containerID"], state["restartCount"])
    if not result:
        raise ObservationError("no pod identities observed")
    return result


def require_stable(before, after, container_name):
    if pod_snapshot(before, container_name) != pod_snapshot(after, container_name):
        raise ObservationError("pod or container identity changed during collection")


class KubectlReader:
    """Read Kubernetes objects only; no shell and no credentials in command arguments."""

    def __init__(self, context, executable="kubectl", timeout=30):
        if not isinstance(context, str) or not context or context.startswith("-"):
            raise ObservationError("an explicit kubectl context is required")
        self.context, self.executable, self.timeout = context, executable, timeout

    def get(self, kind, namespace=None, name=None):
        command = [self.executable, "--context", self.context, "get", kind]
        if name:
            command.append(name)
        if namespace:
            command += ["--namespace", namespace]
        command += ["-o", "json"]
        try:
            result = subprocess.run(command, capture_output=True, check=False, timeout=self.timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ObservationError(f"cannot read Kubernetes {kind}; no report was produced") from exc
        if result.returncode:
            raise ObservationError(f"kubectl could not read {kind}; no report was produced")
        try:
            data = json.loads(result.stdout)
        except (ValueError, RecursionError) as exc:
            raise ObservationError(f"invalid Kubernetes {kind} JSON") from exc
        if not isinstance(data, dict):
            raise ObservationError(f"invalid Kubernetes {kind} response")
        return data

    def model_file_hashes(self, namespace, pod_name, cache_path):
        """Hash known files visible to the worker; this does not prove in-memory bytes."""
        for value in (namespace, pod_name):
            if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9]([-a-z0-9.]*[a-z0-9])?", value):
                raise ObservationError("invalid pod or namespace name")
        if (not isinstance(cache_path, str) or not cache_path.startswith("/")
                or posixpath.normpath(cache_path) != cache_path or cache_path == "/"):
            raise ObservationError("invalid model cache path")
        # No shell, no filenames from the pod and no diagnostic output containing file contents.
        script = ("import hashlib,json,os,stat,sys\n"
                  "out={}\n"
                  "for key,name in " + repr(tuple(MODEL_FILES.items())) + ":\n"
                  " p=os.path.join(sys.argv[1],name); fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW)\n"
                  " with os.fdopen(fd,'rb') as f:\n"
                  "  before=os.fstat(f.fileno())\n"
                  "  if not stat.S_ISREG(before.st_mode) or before.st_size>64000000: raise ValueError('model file')\n"
                  "  h=hashlib.sha256()\n"
                  "  while chunk:=f.read(1048576): h.update(chunk)\n"
                  "  after=os.fstat(f.fileno())\n"
                  "  if (before.st_ino,before.st_size,before.st_mtime_ns)!=(after.st_ino,after.st_size,after.st_mtime_ns): raise ValueError('model changed')\n"
                  " out[key]=h.hexdigest()\n"
                  "print(json.dumps(out))\n")
        command = [self.executable, "--context", self.context, "exec", "--namespace", namespace,
                   pod_name, "-c", "recognition", "--", "python3", "-I", "-c", script, cache_path]
        try:
            result = subprocess.run(command, capture_output=True, check=False, timeout=self.timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ObservationError("model file observation failed; no report was produced") from exc
        if result.returncode:
            raise ObservationError("model file observation failed; no report was produced")
        try:
            data = json.loads(result.stdout)
        except (ValueError, RecursionError) as exc:
            raise ObservationError("invalid model file hash JSON") from exc
        if (not isinstance(data, dict) or set(data) != set(MODEL_FILES)
                or any(not isinstance(v, str) or not re.fullmatch(r"[a-f0-9]{64}", v) for v in data.values())):
            raise ObservationError("invalid model file hash observation")
        return data


def model_cache_path(pod):
    """Locate the recognition worker's read-only PVC cache from the live pod specification."""
    spec = pod.get("spec") or {}
    containers = [c for c in spec.get("containers", []) if c.get("name") == "recognition"]
    if len(containers) != 1:
        raise ObservationError("recognition container missing or ambiguous")
    container = containers[0]
    env = [e for e in container.get("env", []) if e.get("name") == "CIRRUS_RECOGNITION_MODEL_CACHE"]
    mounts = [m for m in container.get("volumeMounts", []) if m.get("name") == "model-cache"]
    volumes = [v for v in spec.get("volumes", []) if v.get("name") == "model-cache"]
    if (len(env) != 1 or len(mounts) != 1 or len(volumes) != 1 or env[0].get("value") != mounts[0].get("mountPath")
            or mounts[0].get("readOnly") is not True or not (volumes[0].get("persistentVolumeClaim") or {}).get("claimName")):
        raise ObservationError("recognition model cache is not the expected read-only PVC mount")
    return env[0]["value"]


def _image_snapshot(reader):
    """Collect one cluster-wide observation; later collection must revalidate it."""
    nodes = reader.get("nodes")
    if not isinstance(nodes.get("items"), list):
        raise ObservationError("invalid Kubernetes node list")
    node_map = {}
    for item in nodes["items"]:
        name = (item.get("metadata") or {}).get("name")
        if not name or name in node_map:
            raise ObservationError("missing or duplicate node name")
        node_map[name] = item
    result = {}
    for workload, namespace, kind, name, container in WORKLOADS:
        controller = reader.get(kind.lower(), namespace, name)
        meta = controller.get("metadata") or {}
        if controller.get("kind") != kind or meta.get("name") != name or meta.get("namespace") != namespace:
            raise ObservationError(f"{workload}: unexpected controller identity")
        pod_list = reader.get("pods", namespace)
        rs_list = reader.get("replicasets", namespace) if kind == "Deployment" else {"items": []}
        if not isinstance(pod_list.get("items"), list) or not isinstance(rs_list.get("items"), list):
            raise ObservationError(f"{workload}: invalid pod or ReplicaSet list")
        selected = select_controller_pods(controller, pod_list["items"], rs_list["items"])
        image = observe_workload(workload, selected, node_map, container)
        result[workload] = ((meta.get("uid"), meta.get("generation")), selected, image)
    return result


def _compare_image_snapshots(before, after):
    result = []
    for workload, _, _, _, container in WORKLOADS:
        if before[workload][0] != after[workload][0] or before[workload][2] != after[workload][2]:
            raise ObservationError(f"{workload}: controller changed during collection")
        require_stable(before[workload][1], after[workload][1], container)
        result.append(after[workload][2])
    return result


def collect_images(reader):
    """Read the whole workload set twice; this is not a complete provenance report."""
    return _compare_image_snapshots(_image_snapshot(reader), _image_snapshot(reader))


def _current_model_files(reader, snapshot):
    hashes = []
    for pod in snapshot["recognition"][1]:
        meta = pod.get("metadata") or {}
        if meta.get("namespace") != "cirrus" or not meta.get("name"):
            raise ObservationError("recognition pod identity is incomplete")
        hashes.append(reader.model_file_hashes("cirrus", meta["name"], model_cache_path(pod)))
    if not hashes or any(item != hashes[0] for item in hashes[1:]):
        raise ObservationError("recognition replica model files disagree")
    return hashes[0]


def _require_stable_model_mounts(before, after):
    def mounts(snapshot):
        result = {}
        for pod in snapshot["recognition"][1]:
            uid = (pod.get("metadata") or {}).get("uid")
            path = model_cache_path(pod)
            spec = pod["spec"]
            container = next(c for c in spec["containers"] if c.get("name") == "recognition")
            result[uid] = (path, container.get("volumeMounts"), spec.get("volumes"))
        return result

    if mounts(before) != mounts(after):
        raise ObservationError("recognition model mount changed during collection")


def collect_diagnostics(reader):
    """Observe images and current mounted files, refusing unstable pods or changing files.

    This intentionally does not emit a runner report: current on-disk hashes are not proof
    of the bytes loaded in a running process, and deployed-Y identity is not established.
    """
    before = _image_snapshot(reader)
    hashes_before = _current_model_files(reader, before)
    middle = _image_snapshot(reader)
    _compare_image_snapshots(before, middle)
    _require_stable_model_mounts(before, middle)
    hashes_after = _current_model_files(reader, middle)
    after = _image_snapshot(reader)
    images = _compare_image_snapshots(before, after)
    _require_stable_model_mounts(middle, after)
    if hashes_before != hashes_after:
        raise ObservationError("recognition model files changed during collection")
    return {"images": images, "current_model_file_hashes_not_loaded_evidence": hashes_after}


def observe_workload(workload, pods, nodes, container_name):
    """Observe all selected pods; selection/ownership must be established by the caller.

    Require every selected pod to be running, ready, and on a known Linux node.
    Reject mixed digests, references or architectures rather than selecting one.
    """
    if not pods:
        raise ObservationError(f"{workload}: no pods observed")
    seen = set()
    identities = []
    for pod in pods:
        metadata = pod.get("metadata") or {}
        spec, status = pod.get("spec") or {}, pod.get("status") or {}
        uid, node = metadata.get("uid"), spec.get("nodeName")
        if not uid or uid in seen or metadata.get("deletionTimestamp"):
            raise ObservationError(f"{workload}: missing or duplicate pod UID")
        seen.add(uid)
        matches = [item for item in spec.get("containers", []) if item.get("name") == container_name]
        states = [item for item in status.get("containerStatuses", []) if item.get("name") == container_name]
        if status.get("phase") != "Running" or len(matches) != 1 or len(states) != 1:
            raise ObservationError(f"{workload}: container is missing or pod not running")
        state = states[0]
        if not state.get("ready") or not (state.get("state") or {}).get("running"):
            raise ObservationError(f"{workload}: container is not ready and running")
        image, reference = state.get("imageID"), matches[0].get("image")
        parsed = IMAGE_ID.fullmatch(image) if isinstance(image, str) else None
        if not parsed or not isinstance(reference, str) or not reference.strip() or reference != reference.strip():
            raise ObservationError(f"{workload}: missing digest-bearing imageID or spec reference")
        node_info = ((nodes.get(node) or {}).get("status") or {}).get("nodeInfo") or {}
        architecture = node_info.get("architecture")
        if node_info.get("operatingSystem") != "linux" or architecture not in PLATFORMS:
            raise ObservationError(f"{workload}: missing or unsupported node platform")
        container_id = state.get("containerID")
        if not container_id:
            raise ObservationError(f"{workload}: missing runtime container ID")
        identities.append((uid, reference, image, parsed.group(1), f"linux/{architecture}"))
    if len({(reference, digest, platform) for _, reference, _, digest, platform in identities}) != 1:
        raise ObservationError(f"{workload}: replicas disagree on reference, digest or platform")
    _, reference, image, digest, platform = min(identities)
    return {"workload": workload, "reference": reference, "image": image, "digest": digest, "platform": platform}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Observe a cluster for diagnostics, not acceptance provenance.")
    parser.add_argument("--context", required=True, help="Explicit kubectl context to inspect")
    args = parser.parse_args(argv)
    try:
        observed = collect_diagnostics(KubectlReader(args.context))
    except Exception:
        print("FAIL: cluster observation incomplete or unstable; no diagnostic emitted", file=sys.stderr)
        return 1
    result = {"kind": "cirrus.runtime-observation-diagnostic", "acceptanceEvidence": False,
              "limitations": ["current model files are not proof of bytes loaded by the running process",
                              "deployed commit is not established"], **observed}
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
