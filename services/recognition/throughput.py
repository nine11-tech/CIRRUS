"""S04-09 full CPU inference benchmark on fixed synthetic images."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import time

from services.recognition.baseline import CPUBaseline, read_synthetic_png
from services.recognition.experiments.feasibility import cpu_identity, summarize


ROOT = Path(__file__).resolve().parents[2]
TARGETS = ROOT / "tests/fixtures/recognition/s04-09-targets.json"


def evaluate(latencies_ms, elapsed_seconds, target):
    if len(latencies_ms) < 2 or elapsed_seconds <= 0:
        raise ValueError("Incomplete benchmark sample")
    latency = summarize(latencies_ms)
    throughput = len(latencies_ms) / elapsed_seconds
    return {"samples": len(latencies_ms), "latency_ms": latency, "photos_per_second": throughput,
            "frozen_targets": target,
            "passes_frozen_targets": latency["p95_ms"] <= target["max_p95_latency_ms"]
                                     and throughput >= target["min_photos_per_second"]}


def run(model_cache, image_path, expected_sha256):
    targets_bytes = TARGETS.read_bytes()
    targets = json.loads(targets_bytes)
    runner = CPUBaseline(model_cache, similarity_threshold=0.5)
    np, cv2 = runner.np, runner.cv2
    data = read_synthetic_png(image_path, expected_sha256)
    two_faces = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if two_faces is None:
        raise ValueError("Fixed PNG failed to decode")
    tiled = np.tile(two_faces, (4, 4, 1))
    class_sized = cv2.resize(tiled, (3548, 1774), interpolation=cv2.INTER_AREA)
    workloads = {"two_face": (two_faces, 2),
                 "class_sized": (class_sized, targets["targets"]["class_sized"]["expected_faces"])}
    results = {}
    for name, (frame, expected_faces) in workloads.items():
        target = targets["targets"][name]
        for _ in range(targets["warmup_per_workload"]):
            warm = runner.infer(frame)
            if len(warm.faces) != expected_faces:
                raise ValueError(f"{name}: expected {expected_faces} faces, got {len(warm.faces)} during warmup")
        timings, counts = [], []
        total_start = time.perf_counter()
        for _ in range(targets["samples_per_workload"]):
            start = time.perf_counter()
            result = runner.infer(frame)
            timings.append((time.perf_counter() - start) * 1000)
            counts.append(len(result.faces))
        elapsed = time.perf_counter() - total_start
        if counts != [expected_faces] * targets["samples_per_workload"]:
            raise ValueError(f"{name}: unexpected face counts {sorted(set(counts))}")
        results[name] = {"expected_faces": expected_faces,
                         "fixture_sha256": hashlib.sha256(frame.tobytes()).hexdigest(),
                         **evaluate(timings, elapsed, target)}
    return {"issue": "S04-09", "targets": targets,
            "targets_sha256": hashlib.sha256(targets_bytes).hexdigest(),
            "fixture_sha256": hashlib.sha256(data).hexdigest(),
            "model_provenance": runner.provenance,
            "host": {"architecture": platform.machine(), "cpu_identity": cpu_identity(),
                     "opencv_threads": cv2.getNumThreads(), "logical_cpus": __import__("os").cpu_count()},
            "measurements": results,
            "limitations": ["Class-sized workload is a tiled synthetic image, not a real class photo",
                            "No Kafka, Swift, queueing, autoscaling, or classroom throughput measured"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-cache", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--fixture-sha256", required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.model_cache, args.fixture, args.fixture_sha256), indent=2))


if __name__ == "__main__":
    main()
