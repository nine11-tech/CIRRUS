"""Measure a provisional threshold on fixed, fictional two-face variants."""

import argparse
import hashlib
import json
import math
from pathlib import Path
import time

from services.recognition.baseline import CPUBaseline, read_synthetic_png
from services.recognition.experiments.feasibility import summarize


def choose_threshold(genuine, impostor):
    if not genuine or not impostor or any(not math.isfinite(x) or x < -1 or x > 1 for x in genuine + impostor):
        raise ValueError("Finite genuine and impostor scores in [-1, 1] are required")
    points = sorted(set(genuine + impostor))
    candidates = [-1.0, *(a + (b - a) / 2 for a, b in zip(points, points[1:])), 1.0]
    rows = [{"threshold": t, "false_matches": sum(x >= t for x in impostor),
             "misses": sum(x < t for x in genuine)} for t in candidates]
    selected = min(rows, key=lambda row: (row["false_matches"], row["misses"], -row["threshold"]))
    return {"selected": selected, "tradeoff": rows}


def run(model_cache, image_path, expected_sha256):
    runner = CPUBaseline(model_cache, similarity_threshold=0.5)
    np, cv2 = runner.np, runner.cv2
    data = read_synthetic_png(image_path, expected_sha256)
    original = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if original is None:
        raise ValueError("Fixture could not be decoded")
    variants = {"original": original, "bright": cv2.convertScaleAbs(original, alpha=1, beta=12),
                "dark": cv2.convertScaleAbs(original, alpha=1, beta=-12),
                "blur": cv2.GaussianBlur(original, (3, 3), 0)}
    features, latencies = {}, []
    for name, frame in variants.items():
        start = time.perf_counter()
        faces = sorted(runner.infer(frame).faces, key=lambda face: face.box[0])
        latencies.append((time.perf_counter() - start) * 1000)
        if len(faces) != 2:
            raise ValueError(f"Expected two detected faces in {name}, got {len(faces)}")
        features[name] = [np.array(face.embedding) for face in faces]
    genuine, impostor = [], []
    names = tuple(variants)
    for i, left in enumerate(names):
        for right in names[i + 1:]:
            for identity in (0, 1):
                genuine.append(float(np.dot(features[left][identity], features[right][identity])))
            for left_id, right_id in ((0, 1), (1, 0)):
                impostor.append(float(np.dot(features[left][left_id], features[right][right_id])))
    return {"issue": "S03-08", "fixture_sha256": hashlib.sha256(data).hexdigest(),
            "model_provenance": runner.provenance,
            "variant_sha256": {name: hashlib.sha256(frame.tobytes()).hexdigest()
                               for name, frame in variants.items()},
            "identities": 2, "variants": list(names), "genuine_pairs": len(genuine),
            "impostor_pairs": len(impostor), "latency_ms": summarize(latencies),
            "threshold": choose_threshold(genuine, impostor),
            "limitations": ["Two fictional identities from one image; variants share source pixels",
                            "Threshold is provisional and cannot establish classroom accuracy or bias safety"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-cache", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--fixture-sha256", required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.model_cache, args.fixture, args.fixture_sha256), indent=2))


if __name__ == "__main__":
    main()
