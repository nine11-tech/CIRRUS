"""S04-09 full CPU inference benchmark on fixed synthetic images."""

import argparse
import hashlib
import json
from pathlib import Path
import time

from services.recognition.baseline import CPUBaseline, read_synthetic_png
from services.recognition.experiments.feasibility import summarize


ROOT = Path(__file__).resolve().parents[2]
TARGETS = ROOT / "tests/fixtures/recognition/s04-09-targets.json"


def evaluate(latencies_ms, elapsed_seconds, targets):
    if len(latencies_ms) != targets["samples"] or elapsed_seconds <= 0:
        raise ValueError("Incomplete benchmark sample")
    latency = summarize(latencies_ms)
    throughput = len(latencies_ms) / elapsed_seconds
    return {"latency_ms": latency, "photos_per_second": throughput,
            "passes_frozen_targets": latency["p95_ms"] <= targets["max_p95_latency_ms"]
                                     and throughput >= targets["min_photos_per_second"]}


def run(model_cache, image_path, expected_sha256):
    targets_bytes = TARGETS.read_bytes()
    targets = json.loads(targets_bytes)
    runner = CPUBaseline(model_cache, similarity_threshold=0.5)
    np, cv2 = runner.np, runner.cv2
    data = read_synthetic_png(image_path, expected_sha256)
    two_faces = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if two_faces is None:
        raise ValueError("Fixed PNG failed to decode")
    blank = np.zeros((320, 320, 3), dtype=np.uint8)
    frames = (two_faces, blank)
    for i in range(targets["warmup"]):
        runner.infer(frames[i % 2])
    timings, counts = [], []
    total_start = time.perf_counter()
    for i in range(targets["samples"]):
        start = time.perf_counter()
        result = runner.infer(frames[i % 2])
        timings.append((time.perf_counter() - start) * 1000)
        counts.append(len(result.faces))
    elapsed = time.perf_counter() - total_start
    if counts != [2 if i % 2 == 0 else 0 for i in range(targets["samples"])]:
        raise ValueError("Unexpected face count during benchmark")
    return {"issue": "S04-09", "targets": targets,
            "targets_sha256": hashlib.sha256(targets_bytes).hexdigest(),
            "fixture_sha256": hashlib.sha256(data).hexdigest(),
            "model_provenance": runner.provenance,
            "measurements": evaluate(timings, elapsed, targets),
            "limitations": ["One fictional two-face image and a blank scene, repeated on one CPU",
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
