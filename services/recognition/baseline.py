"""S02-09 pinned CPU detection and aligned embeddings for synthetic inputs.

CLI reports contain counts and provenance. Feature vectors stay in memory.
The similarity threshold is an explicit, uncalibrated experiment parameter.
"""
import argparse
from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
import platform
import sys
from threading import Lock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from experiments import feasibility  # noqa: E402

DETECTION_THRESHOLD = 0.9


@dataclass(frozen=True)
class Detection:
    box: tuple[float, float, float, float]
    confidence: float
    embedding: tuple[float, ...] = field(repr=False)


@dataclass(frozen=True)
class Result:
    faces: tuple[Detection, ...] = field(repr=False)
    provenance: dict

    def report(self):
        return {
            **deepcopy(self.provenance),
            'face_count': len(self.faces),
            'outcome': 'faces_detected' if self.faces else 'no_faces',
            'human_review_required': True,
            'embedding_dimensions': [len(face.embedding) for face in self.faces],
        }


def read_synthetic_png(path, expected_sha256):
    """Bound encoded and decoded dimensions before handing a fixture to OpenCV."""
    with Path(path).open('rb') as stream:
        data = stream.read(16 * 1024 * 1024 + 1)
    if len(data) > 16 * 1024 * 1024:
        raise ValueError('Fixture exceeds 16 MiB encoded size')
    if (len(data) < 33 or data[:8] != b'\x89PNG\r\n\x1a\n'
            or data[8:16] != b'\x00\x00\x00\rIHDR'):
        raise ValueError('Expected a PNG fixture with an IHDR header')
    width, height = int.from_bytes(data[16:20], 'big'), int.from_bytes(data[20:24], 'big')
    if not 1 <= width <= 4096 or not 1 <= height <= 4096:
        raise ValueError('PNG fixture exceeds supported dimensions')
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise ValueError('Synthetic fixture checksum mismatch')
    return data


class CPUBaseline:
    def __init__(self, model_cache, *, similarity_threshold):
        if (isinstance(similarity_threshold, bool)
                or not isinstance(similarity_threshold, (int, float))
                or not 0 < similarity_threshold <= 1
                or not math.isfinite(similarity_threshold)):
            raise ValueError('similarity_threshold must be finite and in (0, 1]')
        versions = {name: importlib.metadata.version(name)
                    for name in ('numpy', 'opencv-python-headless')}
        if versions != {'numpy': '2.2.6', 'opencv-python-headless': '4.12.0.88'}:
            raise ValueError('Install the hashed experiments/requirements.lock')
        models = feasibility.artifacts(cache=Path(model_cache))
        import cv2
        import numpy as np

        self.cv2, self.np = cv2, np
        cv2.setNumThreads(1)
        cv2.ocl.setUseOpenCL(False)
        self.detector = cv2.FaceDetectorYN.create(
            str(models['yunet-fp32']['path']), '', (320, 320), DETECTION_THRESHOLD, 0.3, 5000,
            cv2.dnn.DNN_BACKEND_OPENCV, cv2.dnn.DNN_TARGET_CPU)
        self.recognizer = cv2.FaceRecognizerSF.create(
            str(models['sface-fp32']['path']), '',
            cv2.dnn.DNN_BACKEND_OPENCV, cv2.dnn.DNN_TARGET_CPU)
        self._lock = Lock()
        self._provenance = {
            'issue': 'S02-09', 'target': 'CPU', 'runtime': versions,
            'architecture': platform.machine(), 'python': platform.python_version(),
            'runner_sha256': feasibility.digest_file(Path(__file__)),
            'verifier_sha256': feasibility.digest_file(Path(feasibility.__file__)),
            'model_lock_sha256': feasibility.digest_file(feasibility.HERE / 'models.lock.json'),
            'dependency_lock_sha256': feasibility.digest_file(feasibility.HERE / 'requirements.lock'),
            'models': [{key: model[key] for key in
                        ('id', 'repository', 'revision', 'sha256', 'license')}
                       for model in models.values()],
            'similarity_metric': 'cosine', 'similarity_threshold': similarity_threshold,
            'threshold_status': 'uncalibrated experiment parameter',
            'detection_threshold': DETECTION_THRESHOLD, 'nms_threshold': 0.3,
        }

    @property
    def provenance(self):
        return deepcopy(self._provenance)

    def infer(self, image):
        np = self.np
        if (not isinstance(image, np.ndarray) or image.dtype != np.uint8
                or image.ndim != 3 or image.shape[2] != 3
                or not 1 <= image.shape[0] <= 4096 or not 1 <= image.shape[1] <= 4096):
            raise ValueError('Expected a BGR uint8 image up to 4096 by 4096 pixels')
        # Snapshot the caller's buffer; backend input size and alignment are mutable.
        frame = np.ascontiguousarray(image.copy())
        faces = []
        with self._lock:
            self.detector.setInputSize((frame.shape[1], frame.shape[0]))
            _, detected = self.detector.detect(frame)
            if detected is not None:
                if detected.ndim != 2 or detected.shape[1] != 15 or not np.isfinite(detected).all():
                    raise ValueError('Invalid detector output')
                for row in detected:
                    x, y, width, height = (float(value) for value in row[:4])
                    if (width <= 0 or height <= 0 or not DETECTION_THRESHOLD <= row[14] <= 1
                            or x >= frame.shape[1] or y >= frame.shape[0]
                            or x + width <= 0 or y + height <= 0):
                        raise ValueError('Invalid detection box or confidence')
                    landmarks = row[4:14].reshape(5, 2).astype(np.float64)
                    if np.linalg.matrix_rank(landmarks - landmarks.mean(axis=0)) < 2:
                        raise ValueError('Degenerate facial landmarks')
                    aligned = self.recognizer.alignCrop(frame, row)
                    feature = self.recognizer.feature(aligned).reshape(-1)
                    norm = float(np.linalg.norm(feature))
                    if feature.size != 128 or not np.isfinite(feature).all() or not math.isfinite(norm) or norm <= 0:
                        raise ValueError('Invalid embedding')
                    faces.append(Detection((x, y, width, height), float(row[14]),
                                           tuple(float(x) for x in feature / norm)))
        return Result(tuple(faces), {
            **self.provenance, 'input_shape': list(frame.shape),
            'input_sha256': hashlib.sha256(frame.tobytes()).hexdigest(),
        })


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-cache', type=Path, required=True)
    parser.add_argument('--synthetic-image', type=Path,
                        help='Operator-provided generated PNG; omit for a zero-filled no-face scene')
    parser.add_argument('--fixture-sha256', help='Required trusted checksum for the generated PNG')
    parser.add_argument('--similarity-threshold', type=float, required=True)
    parser.add_argument('--expect-faces', type=int, required=True)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    if args.expect_faces < 0:
        parser.error('--expect-faces must be nonnegative')
    if bool(args.synthetic_image) != bool(args.fixture_sha256):
        parser.error('--synthetic-image and --fixture-sha256 must be supplied together')
    data = read_synthetic_png(args.synthetic_image, args.fixture_sha256) if args.synthetic_image else bytes(320 * 320 * 3)
    baseline = CPUBaseline(args.model_cache, similarity_threshold=args.similarity_threshold)
    if args.synthetic_image:
        image = baseline.cv2.imdecode(baseline.np.frombuffer(data, dtype=baseline.np.uint8),
                                     baseline.cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError('PNG could not be decoded')
    else:
        image = baseline.np.zeros((320, 320, 3), dtype=baseline.np.uint8)
    result = baseline.infer(image)
    if len(result.faces) != args.expect_faces:
        raise ValueError(f'Expected {args.expect_faces} faces, observed {len(result.faces)}')
    report = result.report()
    report['fixture_sha256'] = hashlib.sha256(data).hexdigest()
    report['fixture_source'] = 'operator-provided synthetic image' if args.synthetic_image else 'zero-filled BGR'
    payload = json.dumps(report, indent=2) + '\n'
    if args.output:
        args.output.write_text(payload, encoding='utf-8')
    else:
        print(payload, end='')


if __name__ == '__main__':
    main()
