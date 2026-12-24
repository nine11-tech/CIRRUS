"""Measure provisional matching behavior on fixed synthetic face-group variants."""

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


def cosine_similarity(left, right):
    if len(left) != len(right) or not left:
        raise ValueError("Embedding vectors must have the same non-zero dimension")
    if any(not math.isfinite(value) for value in (*left, *right)):
        raise ValueError("Embedding values must be finite")
    def normalize(values):
        scale = max(abs(x) for x in values)
        if scale == 0:
            raise ValueError("Embedding vectors must have a positive norm")
        scaled = [x / scale for x in values]
        norm = math.hypot(*scaled)
        return [x / norm for x in scaled]
    score = math.fsum(a * b for a, b in zip(normalize(left), normalize(right)))
    return max(-1.0, min(1.0, score))


def match_gallery(gallery, queries, threshold):
    """Match indexed query embeddings to a small known-identity gallery."""
    if (not gallery or isinstance(threshold, bool) or not isinstance(threshold, (int, float))
            or not math.isfinite(threshold) or threshold < -1 or threshold > 1):
        raise ValueError("A non-empty gallery and finite threshold in [-1, 1] are required")
    if not queries:
        raise ValueError("At least one query embedding is required")
    matches = []
    for expected_identity, embedding in queries:
        if (expected_identity is not None and (isinstance(expected_identity, bool)
                or not isinstance(expected_identity, int) or not 0 <= expected_identity < len(gallery))):
            raise ValueError("Expected identity must index the gallery")
        scores = [cosine_similarity(embedding, reference) for reference in gallery]
        predicted_identity = max(range(len(scores)), key=scores.__getitem__)
        score = scores[predicted_identity]
        accepted = score >= threshold
        matches.append({
            "expected_identity": expected_identity,
            "predicted_identity": predicted_identity if accepted else None,
            "top1_identity": predicted_identity,
            "score": score,
            "accepted": accepted,
            "correct": accepted and predicted_identity == expected_identity,
            "false_match": accepted and predicted_identity != expected_identity,
            "miss": expected_identity is not None and not accepted,
            "correct_rejection": expected_identity is None and not accepted,
        })
    return matches


def run(model_cache, image_path, expected_sha256, expected_faces=2):
    if isinstance(expected_faces, bool) or not isinstance(expected_faces, int) or expected_faces < 2:
        raise ValueError("expected_faces must be an integer of at least two")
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
        if len(faces) != expected_faces:
            raise ValueError(f"Expected {expected_faces} detected faces in {name}, got {len(faces)}")
        features[name] = [tuple(float(value) for value in face.embedding) for face in faces]

    # Calibrate on two variants and report matching on different variants. The
    # split is still from one source image, so it is only a smoke experiment.
    calibration_names = ("original", "bright")
    genuine, impostor = [], []
    left_name, right_name = calibration_names
    known = expected_faces - 1 if expected_faces >= 3 else expected_faces
    for left_id, left_embedding in enumerate(features[left_name][:known]):
        for right_id, right_embedding in enumerate(features[right_name][:known]):
            score = cosine_similarity(left_embedding, right_embedding)
            (genuine if left_id == right_id else impostor).append(score)
    threshold_result = choose_threshold(genuine, impostor)
    threshold = threshold_result["selected"]["threshold"]
    gallery = features["original"][:known]
    evaluation_names = ("dark", "blur")
    queries = [(identity if identity < known else None, embedding)
               for name in evaluation_names
               for identity, embedding in enumerate(features[name])]
    results = match_gallery(gallery, queries, threshold)
    matching = {
        "gallery_identities": known,
        "unknown_identities": expected_faces - known,
        "unknown_queries": sum(row["expected_identity"] is None for row in results),
        "correct_unknown_rejections": sum(row["correct_rejection"] for row in results),
        "calibration_variants": list(calibration_names),
        "evaluation_variants": list(evaluation_names),
        "calibration_genuine_pairs": len(genuine),
        "calibration_impostor_pairs": len(impostor),
        "evaluation_queries": len(results),
        "correct_matches": sum(row["correct"] for row in results),
        "false_matches": sum(row["false_match"] for row in results),
        "misses": sum(row["miss"] for row in results),
        "top1_errors": sum(row["expected_identity"] is not None
                           and row["top1_identity"] != row["expected_identity"] for row in results),
        "query_results": results,
    }
    return {"issue": "S03-08", "evaluator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "fixture_sha256": hashlib.sha256(data).hexdigest(),
            "model_provenance": runner.provenance,
            "variant_sha256": {name: hashlib.sha256(frame.tobytes()).hexdigest()
                               for name, frame in variants.items()},
            "dataset": {"fixture_images": 1, "fictional_identities": expected_faces,
                        "variants": list(variants),
                        "total_face_observations": expected_faces * len(variants)},
            "latency_ms": summarize(latencies),
            "threshold": threshold_result,
            "matching": matching,
            "limitations": [
                "One synthetic group image; every variant shares source pixels",
                "Identity labels are left-to-right positions, not real identities",
                "Unknown holdout uses one fictional position only when at least three faces exist",
                "Results cannot establish classroom accuracy, demographic bias safety, or a production threshold",
            ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-cache", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--fixture-sha256", required=True)
    parser.add_argument("--expected-faces", type=int, default=2)
    args = parser.parse_args()
    if args.expected_faces < 2:
        parser.error("--expected-faces must be at least 2")
    print(json.dumps(run(args.model_cache, args.fixture, args.fixture_sha256,
                         expected_faces=args.expected_faces), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
