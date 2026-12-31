"""Unit checks for the incomplete S04-10 runtime observation helpers."""

from copy import deepcopy
import contextlib
import hashlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from scripts.checks.runtime_provenance_observations import (
    KubectlReader, MODEL_FILES, ObservationError, WORKLOADS, collect_diagnostics, collect_images, model_cache_path,
    observe_workload, require_stable, select_controller_pods,
)

DIGEST = "sha256:" + "a" * 64


def pod(uid="pod-a"):
    return {"metadata": {"uid": uid}, "spec": {"nodeName": "node-a", "containers": [
        {"name": "worker", "image": "example/worker:tag@" + DIGEST}]},
        "status": {"phase": "Running", "containerStatuses": [{"name": "worker", "ready": True,
            "image": "docker.io/a-different-status-image:tag",
            "state": {"running": {"startedAt": "2026-12-28T00:00:00Z"}},
            "containerID": "containerd://123", "restartCount": 0, "imageID": "example/worker@" + DIGEST}]}}


NODES = {"node-a": {"status": {"nodeInfo": {"operatingSystem": "linux", "architecture": "amd64"}}}}


class Observations(unittest.TestCase):
    def test_reports_runtime_id_and_spec_reference(self):
        observed = observe_workload("recognition", [pod(), pod("pod-b")], NODES, "worker")
        self.assertEqual(observed["reference"], "example/worker:tag@" + DIGEST)
        self.assertEqual(observed["image"], "example/worker@" + DIGEST)
        self.assertEqual(observed["digest"], DIGEST)
        self.assertEqual(observed["platform"], "linux/amd64")

    def test_missing_and_bare_image_ids_fail_closed(self):
        for image in (None, DIGEST, "example/worker:latest"):
            changed = pod()
            changed["status"]["containerStatuses"][0]["imageID"] = image
            with self.subTest(image=image), self.assertRaises(ObservationError):
                observe_workload("recognition", [changed], NODES, "worker")

    def test_disagreeing_replicas_fail(self):
        changed = pod("pod-b")
        changed["status"]["containerStatuses"][0]["imageID"] = "example/worker@sha256:" + "b" * 64
        with self.assertRaises(ObservationError):
            observe_workload("recognition", [pod(), changed], NODES, "worker")

    def test_runtime_repository_names_may_differ_with_same_digest(self):
        changed = pod("pod-b")
        changed["status"]["containerStatuses"][0]["imageID"] = "other-runtime-name@" + DIGEST
        first = observe_workload("recognition", [pod(), changed], NODES, "worker")
        self.assertEqual(first["digest"], DIGEST)
        self.assertEqual(first, observe_workload("recognition", [changed, pod()], NODES, "worker"))

    def test_unready_or_unknown_platform_fails(self):
        changed = pod()
        changed["status"]["containerStatuses"][0]["ready"] = False
        with self.assertRaises(ObservationError):
            observe_workload("recognition", [changed], NODES, "worker")
        unknown = deepcopy(NODES)
        del unknown["node-a"]["status"]["nodeInfo"]["architecture"]
        with self.assertRaises(ObservationError):
            observe_workload("recognition", [pod()], unknown, "worker")

    def test_windows_node_and_missing_container_identity_are_refused(self):
        windows = deepcopy(NODES)
        windows["node-a"]["status"]["nodeInfo"]["operatingSystem"] = "windows"
        with self.assertRaises(ObservationError):
            observe_workload("recognition", [pod()], windows, "worker")
        changed = pod()
        del changed["status"]["containerStatuses"][0]["containerID"]
        with self.assertRaises(ObservationError):
            observe_workload("recognition", [changed], NODES, "worker")

    def test_rejects_restart_or_replacement_during_collection(self):
        original = pod()
        require_stable([original], [deepcopy(original)], "worker")
        for field, value in (("containerID", "containerd://new"), ("restartCount", 1),
                             ("imageID", "another@" + DIGEST)):
            changed = deepcopy(original)
            changed["status"]["containerStatuses"][0][field] = value
            with self.subTest(field=field), self.assertRaises(ObservationError):
                require_stable([original], [changed], "worker")
        with self.assertRaises(ObservationError):
            require_stable([original], [pod("replacement")], "worker")


class ControllerSelection(unittest.TestCase):
    def setUp(self):
        self.controller = {"kind": "Deployment", "metadata": {"uid": "deployment-uid", "namespace": "cirrus",
            "generation": 2}, "spec": {"replicas": 1}, "status": {"observedGeneration": 2, "readyReplicas": 1,
            "updatedReplicas": 1, "availableReplicas": 1}}
        self.replicaset = {"metadata": {"uid": "rs-uid", "namespace": "cirrus", "ownerReferences": [
            {"kind": "Deployment", "uid": "deployment-uid", "controller": True}]}}
        self.pod = pod()
        self.pod["metadata"].update({"namespace": "cirrus", "ownerReferences": [
            {"kind": "ReplicaSet", "uid": "rs-uid", "controller": True}]})

    def test_selects_owned_pod_not_label_impostor(self):
        other = deepcopy(self.pod)
        other["metadata"]["uid"] = "unowned"
        other["metadata"]["ownerReferences"][0]["uid"] = "foreign-rs"
        self.assertEqual(select_controller_pods(self.controller, [self.pod, other], [self.replicaset]), [self.pod])

    def test_rejects_rolling_or_incomplete_pods(self):
        old = deepcopy(self.pod)
        old["metadata"].update({"uid": "old", "deletionTimestamp": "2026-12-28T00:00:00Z"})
        for pods in ([], [self.pod, old], [old]):
            with self.subTest(pods=len(pods)), self.assertRaises(ObservationError):
                select_controller_pods(self.controller, pods, [self.replicaset])

    def test_rejects_controller_not_fully_observed(self):
        self.controller["status"]["observedGeneration"] = 1
        with self.assertRaises(ObservationError):
            select_controller_pods(self.controller, [self.pod], [self.replicaset])

    def test_rejects_old_ready_replica_during_rollout(self):
        self.controller["status"]["updatedReplicas"] = 0
        with self.assertRaises(ObservationError):
            select_controller_pods(self.controller, [self.pod], [self.replicaset])

    def test_statefulset_direct_ownership(self):
        self.controller["kind"] = "StatefulSet"
        self.controller["status"].update({"currentRevision": "rev-a", "updateRevision": "rev-a"})
        self.pod["metadata"]["ownerReferences"] = [{"kind": "StatefulSet", "uid": "deployment-uid", "controller": True}]
        self.assertEqual(select_controller_pods(self.controller, [self.pod]), [self.pod])

    def test_availability_stateful_revision_and_namespace_are_enforced(self):
        changed = deepcopy(self.controller)
        changed["status"]["availableReplicas"] = 0
        with self.assertRaises(ObservationError):
            select_controller_pods(changed, [self.pod], [self.replicaset])
        changed["kind"] = "StatefulSet"
        changed["status"].update(currentRevision="old", updateRevision="new")
        owned = deepcopy(self.pod)
        owned["metadata"]["ownerReferences"] = [
            {"kind": "StatefulSet", "uid": "deployment-uid", "controller": True}]
        with self.assertRaisesRegex(ObservationError, "statefulset revision"):
            select_controller_pods(changed, [owned])
        changed["status"]["updateRevision"] = "old"
        self.assertEqual(select_controller_pods(changed, [owned]), [owned])
        foreign = deepcopy(self.pod)
        foreign["metadata"]["namespace"] = "other"
        with self.assertRaises(ObservationError):
            select_controller_pods(self.controller, [foreign], [self.replicaset])

    def test_replicaset_owned_by_another_deployment_is_refused(self):
        foreign = deepcopy(self.replicaset)
        foreign["metadata"]["ownerReferences"][0]["uid"] = "other-deployment"
        with self.assertRaises(ObservationError):
            select_controller_pods(self.controller, [self.pod], [foreign])


class LiveImageCollection(unittest.TestCase):
    class Reader:
        def __init__(self):
            self.calls = []
            self.break_second_read = False
            self.change_model_file = False
            self.pod_reads = 0
            self.model_reads = 0

        def model_file_hashes(self, namespace, pod_name, cache_path):
            self.model_reads += 1
            byte = "b" if self.change_model_file and self.model_reads > 1 else "a"
            return {key: byte * 64 for key in MODEL_FILES}

        def get(self, kind, namespace=None, name=None):
            self.calls.append((kind, namespace, name))
            if kind == "nodes":
                return {"items": [{"metadata": {"name": "node-a"}, **deepcopy(NODES["node-a"])}]}
            if kind in ("deployment", "statefulset"):
                self.name = name
                is_deployment = kind == "deployment"
                return {"kind": "Deployment" if is_deployment else "StatefulSet",
                    "metadata": {"uid": name, "name": name, "namespace": namespace, "generation": 1},
                    "spec": {"replicas": 1}, "status": {"observedGeneration": 1, "readyReplicas": 1,
                        "updatedReplicas": 1, "availableReplicas": 1, "currentRevision": "v1", "updateRevision": "v1"}}
            if kind == "replicasets":
                return {"items": [{"metadata": {"uid": "rs-" + self.name, "namespace": namespace,
                    "ownerReferences": [{"kind": "Deployment", "uid": self.name, "controller": True}]}}]}
            if kind == "pods":
                self.pod_reads += 1
                workload = next(x for x in WORKLOADS if x[3] == self.name and x[1] == namespace)
                value = pod("pod-" + self.name)
                owner_kind = "ReplicaSet" if workload[2] == "Deployment" else "StatefulSet"
                owner = "rs-" + self.name if owner_kind == "ReplicaSet" else self.name
                value["metadata"].update({"name": "pod-" + self.name, "namespace": namespace, "ownerReferences": [
                    {"kind": owner_kind, "uid": owner, "controller": True}]})
                value["spec"]["containers"][0]["name"] = workload[4]
                value["status"]["containerStatuses"][0]["name"] = workload[4]
                if workload[0] == "recognition":
                    value["spec"]["containers"][0].update({"env": [
                        {"name": "CIRRUS_RECOGNITION_MODEL_CACHE", "value": "/cache"}],
                        "volumeMounts": [{"name": "model-cache", "mountPath": "/cache", "readOnly": True}]})
                    value["spec"]["volumes"] = [{"name": "model-cache", "persistentVolumeClaim": {"claimName": "models"}}]
                if self.break_second_read and self.pod_reads == 12:
                    value["status"]["containerStatuses"][0]["restartCount"] = 1
                return {"items": [value]}
            raise AssertionError(kind)

    def test_collects_eleven_workloads_from_live_observations(self):
        reader = self.Reader()
        result = collect_images(reader)
        self.assertEqual(len(result), 11)
        self.assertEqual({x["workload"] for x in result}, {x[0] for x in WORKLOADS})
        self.assertIn(("deployment", "kube-system", "traefik"), reader.calls)

    def test_refuses_restart_between_reads(self):
        reader = self.Reader()
        reader.break_second_read = True
        with self.assertRaises(ObservationError):
            collect_images(reader)

    def test_diagnostics_do_not_claim_loaded_model_evidence(self):
        result = collect_diagnostics(self.Reader())
        self.assertIn("current_model_file_hashes_not_loaded_evidence", result)
        self.assertNotIn("models", result)
        self.assertNotIn("commitSha", result)

    def test_refuses_model_file_change(self):
        reader = self.Reader()
        reader.change_model_file = True
        with self.assertRaises(ObservationError):
            collect_diagnostics(reader)

    def test_changed_controller_identity_generation_and_mount_are_refused(self):
        for change in ("identity", "generation", "mount"):
            with self.subTest(change=change):
                reader = self.Reader()
                real_get = reader.get
                reads = 0

                def get(kind, namespace=None, name=None):
                    nonlocal reads
                    result = real_get(kind, namespace, name)
                    if kind == "nodes":
                        reads += 1
                    if change == "identity" and kind == "deployment":
                        result["metadata"]["name"] = "different"
                    if change == "generation" and kind == "deployment" and reads > 1:
                        result["metadata"]["generation"] = 2
                        result["status"]["observedGeneration"] = 2
                    if change == "mount" and kind == "pods" and reader.name == "cirrus-recognition" and reads > 1:
                        result["items"][0]["spec"]["volumes"][0]["persistentVolumeClaim"]["claimName"] = "changed"
                    return result

                reader.get = get
                with self.assertRaises(ObservationError):
                    collect_diagnostics(reader)


class KubectlBoundary(unittest.TestCase):
    def test_context_is_required_and_no_shell_is_used(self):
        for context in ("", "--server=host", None):
            with self.subTest(context=context), self.assertRaises(ObservationError):
                KubectlReader(context)
        with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, b'{"kind":"PodList"}', b'')) as run:
            self.assertEqual(KubectlReader("lab").get("pods", "cirrus")["kind"], "PodList")
        command = run.call_args.args[0]
        self.assertEqual(command, ["kubectl", "--context", "lab", "get", "pods", "--namespace", "cirrus", "-o", "json"])
        self.assertNotIn("shell", run.call_args.kwargs)

    def test_errors_do_not_echo_kubectl_stderr(self):
        failed = subprocess.CompletedProcess([], 1, b'', b'synthetic-sensitive-error')
        with mock.patch("subprocess.run", return_value=failed), self.assertRaises(ObservationError) as error:
            KubectlReader("lab").get("pods", "cirrus")
        self.assertNotIn("synthetic-sensitive-error", str(error.exception))

    def test_invalid_json_and_non_object_are_refused(self):
        for stdout in (b"not json", b"[]"):
            with self.subTest(stdout=stdout), mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout, b'')):
                with self.assertRaises(ObservationError):
                    KubectlReader("lab").get("pods", "cirrus")


class ModelFileObservations(unittest.TestCase):
    def worker(self):
        result = pod()
        result["spec"]["containers"] = [{"name": "recognition", "env": [
            {"name": "CIRRUS_RECOGNITION_MODEL_CACHE", "value": "/var/cache/cirrus-models"}],
            "volumeMounts": [{"name": "model-cache", "mountPath": "/var/cache/cirrus-models", "readOnly": True}]}]
        result["spec"]["volumes"] = [{"name": "model-cache", "persistentVolumeClaim": {"claimName": "models"}}]
        return result

    def test_requires_matching_read_only_pvc(self):
        self.assertEqual(model_cache_path(self.worker()), "/var/cache/cirrus-models")
        for change in ("writable", "different-path", "no-pvc"):
            changed = self.worker()
            if change == "writable":
                changed["spec"]["containers"][0]["volumeMounts"][0]["readOnly"] = False
            elif change == "different-path":
                changed["spec"]["containers"][0]["env"][0]["value"] = "/elsewhere"
            else:
                changed["spec"]["volumes"][0].pop("persistentVolumeClaim")
            with self.subTest(change=change), self.assertRaises(ObservationError):
                model_cache_path(changed)

    def test_replica_model_hash_disagreement_is_refused(self):
        from scripts.checks.runtime_provenance_observations import _current_model_files

        first, second = self.worker(), self.worker()
        first["metadata"].update(namespace="cirrus", name="worker-a")
        second["metadata"].update(namespace="cirrus", name="worker-b")
        reader = mock.Mock()
        reader.model_file_hashes.side_effect = [dict.fromkeys(MODEL_FILES, "a" * 64),
                                                dict.fromkeys(MODEL_FILES, "b" * 64)]
        with self.assertRaisesRegex(ObservationError, "replica model files disagree"):
            _current_model_files(reader, {"recognition": (None, [first, second], None)})

    def test_remote_hash_fstat_change_is_refused(self):
        real_run = subprocess.run
        with tempfile.TemporaryDirectory() as folder:
            for name in MODEL_FILES.values():
                (Path(folder) / name).write_bytes(b"synthetic model")

            def fake_kubectl(command, **kwargs):
                index = command.index("-c", command.index("--") + 1)
                harness = ("import os,types\noriginal=os.fstat\ncalls=0\n"
                           "def changed(fd):\n global calls\n calls+=1\n value=original(fd)\n"
                           " return types.SimpleNamespace(st_mode=value.st_mode,st_size=value.st_size,"
                           "st_ino=value.st_ino,st_mtime_ns=value.st_mtime_ns+(calls%2))\n"
                           "os.fstat=changed\n")
                return real_run([sys.executable, "-I", "-c", harness + command[index + 1], command[index + 2]], **kwargs)

            with mock.patch("subprocess.run", side_effect=fake_kubectl), \
                    self.assertRaisesRegex(ObservationError, "model file observation failed"):
                KubectlReader("lab").model_file_hashes("cirrus", "worker-a", folder)

    def test_diagnostics_refuse_changed_model_mount(self):
        from scripts.checks.runtime_provenance_observations import _require_stable_model_mounts

        original = self.worker()
        changed = deepcopy(original)
        changed["spec"]["volumes"][0]["persistentVolumeClaim"]["claimName"] = "other-models"
        before = {"recognition": (None, [original], None)}
        after = {"recognition": (None, [changed], None)}
        with self.assertRaises(ObservationError):
            _require_stable_model_mounts(before, after)

    def test_remote_hash_command_reads_current_files_not_pins(self):
        real_run = subprocess.run
        with tempfile.TemporaryDirectory() as folder:
            for name in MODEL_FILES.values():
                (Path(folder) / name).write_bytes(name.encode())

            def fake_kubectl(command, **kwargs):
                index = command.index("-c", command.index("--") + 1)
                return real_run([sys.executable, "-I", "-c", command[index + 1], command[index + 2]], **kwargs)

            with mock.patch("subprocess.run", side_effect=fake_kubectl):
                hashes = KubectlReader("lab").model_file_hashes("cirrus", "worker-a", folder)
            self.assertEqual(hashes, {key: hashlib.sha256(name.encode()).hexdigest() for key, name in MODEL_FILES.items()})

    def test_model_file_symlink_is_refused(self):
        real_run = subprocess.run
        with tempfile.TemporaryDirectory() as folder:
            for name in MODEL_FILES.values():
                (Path(folder) / name).write_bytes(b"synthetic")
            target = Path(folder) / MODEL_FILES["sface-fp32"]
            target.unlink()
            target.symlink_to(Path(folder) / MODEL_FILES["yunet-fp32"])

            def fake_kubectl(command, **kwargs):
                index = command.index("-c", command.index("--") + 1)
                return real_run([sys.executable, "-I", "-c", command[index + 1], command[index + 2]], **kwargs)

            with mock.patch("subprocess.run", side_effect=fake_kubectl), self.assertRaises(ObservationError):
                KubectlReader("lab").model_file_hashes("cirrus", "worker-a", folder)

    def test_oversized_model_file_and_wrong_remote_keys_are_refused(self):
        real_run = subprocess.run
        with tempfile.TemporaryDirectory() as folder:
            for name in MODEL_FILES.values():
                (Path(folder) / name).write_bytes(b"synthetic")
            with (Path(folder) / MODEL_FILES["sface-fp32"]).open("r+b") as stream:
                stream.truncate(64000001)

            def fake_kubectl(command, **kwargs):
                index = command.index("-c", command.index("--") + 1)
                return real_run([sys.executable, "-I", "-c", command[index + 1], command[index + 2]], **kwargs)

            with mock.patch("subprocess.run", side_effect=fake_kubectl), self.assertRaises(ObservationError):
                KubectlReader("lab").model_file_hashes("cirrus", "worker-a", folder)
        import json
        for values in ({"sface-fp32": "a" * 64}, {**dict.fromkeys(MODEL_FILES, "a" * 64), "extra": "b" * 64}):
            with self.subTest(keys=list(values)), mock.patch("subprocess.run", return_value=
                    subprocess.CompletedProcess([], 0, json.dumps(values).encode(), b"")), self.assertRaises(ObservationError):
                KubectlReader("lab").model_file_hashes("cirrus", "worker-a", "/cache")


class DiagnosticCommand(unittest.TestCase):
    def test_output_is_explicitly_not_acceptance_and_omits_unknown_fields(self):
        from scripts.checks import runtime_provenance_observations as module

        observed = {"images": [], "current_model_file_hashes_not_loaded_evidence": {}}
        output = io.StringIO()
        with mock.patch.object(module, "collect_diagnostics", return_value=observed), contextlib.redirect_stdout(output):
            self.assertEqual(module.main(["--context", "lab"]), 0)
        import json
        result = json.loads(output.getvalue())
        self.assertEqual(result["kind"], "cirrus.runtime-observation-diagnostic")
        self.assertIs(result["acceptanceEvidence"], False)
        self.assertNotIn("models", result)
        self.assertNotIn("commitSha", result)

    def test_failure_emits_no_partial_result_or_sensitive_error(self):
        from scripts.checks import runtime_provenance_observations as module

        output, errors = io.StringIO(), io.StringIO()
        with mock.patch.object(module, "collect_diagnostics", side_effect=ObservationError("sensitive")), \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            self.assertEqual(module.main(["--context", "lab"]), 1)
        self.assertEqual(output.getvalue(), "")
        self.assertNotIn("sensitive", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
