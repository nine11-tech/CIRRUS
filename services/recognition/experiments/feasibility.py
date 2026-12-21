"""S01-04 CPU-only model experiment; no identities, services or stored embeddings.

Optional packages are isolated in requirements.lock. Standard-library tests can
import this file without installing them. Model weights stay in ignored .local/.
"""
import argparse
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import resource
import statistics
import sys
import time
import urllib.request
from datetime import datetime, timezone

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CACHE = ROOT / '.local/s01-04-models'


def digest_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def verify_file(path, sha256, size):
    if not path.is_file() or path.stat().st_size != size or digest_file(path) != sha256:
        raise ValueError(f'Missing or corrupt pinned artifact: {path.name}')


def fetch_file(url, destination, sha256, size):
    """Verify cached files too; failed downloads never become usable artifacts."""
    if destination.exists():
        verify_file(destination, sha256, size)
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(destination.suffix + '.part')
    try:
        with urllib.request.urlopen(url, timeout=60) as response, partial.open('wb') as stream:
            received = 0
            for chunk in iter(lambda: response.read(1024 * 1024), b''):
                received += len(chunk)
                if received > size:
                    raise ValueError('Artifact exceeds pinned size')
                stream.write(chunk)
        verify_file(partial, sha256, size)
        partial.replace(destination)
    finally:
        partial.unlink(missing_ok=True)


def artifacts(download=False, cache=None):
    cache = CACHE if cache is None else Path(cache)
    lock = json.loads((HERE / 'models.lock.json').read_text())
    selected = {model['id']: model for model in lock['models'] if model['id'] in lock['selected']}
    if set(selected) != set(lock['selected']):
        raise ValueError('Unknown selected model')
    for model in selected.values():
        if len(model['revision']) != 40 or any(c not in '0123456789abcdef' for c in model['revision']):
            raise ValueError('Model revision must be a full commit SHA')
        base = f"https://huggingface.co/{model['repository']}/resolve/{model['revision']}/"
        model['path'] = cache / model['filename']
        for filename, sha, size in (
                (model['filename'], model['sha256'], model['size_bytes']),
                (model['id'] + '.LICENSE', model['license_sha256'], model['license_size_bytes'])):
            destination = cache / filename
            if download:
                fetch_file(base + ('LICENSE' if filename.endswith('.LICENSE') else filename),
                           destination, sha, size)
            else:
                verify_file(destination, sha, size)
    return selected


def synthetic_bgr(size):
    """Fixed face-like RGB scene, BGR byte order, no external or real face input.

    Integer-only generation is independent of NumPy RNG versions. It is a
    deliberately artificial image, not a representative classroom photograph.
    """
    pixels = bytearray()
    for y in range(size):
        for x in range(size):
            u, v = x * 112 // size, y * 112 // size
            value = (u * 17 + v * 31 + (u * v) % 19) % 13
            bgr = (45 + value, 55 + value, 60 + value)
            if (u - 56) ** 2 * 42 ** 2 + (v - 55) ** 2 * 33 ** 2 < 33 ** 2 * 42 ** 2:
                bgr = (140 + value, 175 + value, 200 + value)
            if any((u - eye) ** 2 + (v - 43) ** 2 < 5 ** 2 for eye in (40, 72)):
                bgr = (25, 25, 25)
            if 52 <= u <= 60 and 49 <= v <= 65:
                bgr = (110, 140, 165)
            if 41 <= u <= 71 and 76 <= v <= 79:
                bgr = (55, 65, 95)
            pixels.extend(bgr)
    return bytes(pixels)


def summarize(samples):
    if not samples or any(not math.isfinite(x) or x < 0 for x in samples):
        raise ValueError('Expected finite nonnegative timing samples')
    ordered = sorted(samples)
    return {'samples': len(samples), 'mean_ms': statistics.mean(samples),
            'p50_ms': statistics.median(samples),
            'p95_ms': ordered[math.ceil(.95 * len(samples)) - 1]}


def measure(operation, repeats):
    wall, cpu = [], []
    for _ in range(repeats):
        start_wall, start_cpu = time.perf_counter(), time.process_time()
        operation()
        cpu.append((time.process_time() - start_cpu) * 1000)
        wall.append((time.perf_counter() - start_wall) * 1000)
    return {'cpu': summarize(cpu), 'wall': summarize(wall),
            'cpu_samples_ms': cpu, 'wall_samples_ms': wall}


def cpu_identity():
    """Record exposed CPU identity fields, excluding host/serial identifiers."""
    fields = {}
    allowed = {'model name', 'Hardware', 'CPU implementer', 'CPU architecture',
               'CPU variant', 'CPU part', 'CPU revision'}
    try:
        for line in Path('/proc/cpuinfo').read_text().splitlines():
            key, separator, value = line.partition(':')
            if separator and key.strip() in allowed:
                fields.setdefault(key.strip(), value.strip())
    except OSError:
        pass
    return {'reported_processor': platform.processor() or 'unavailable',
            'exposed_fields': fields}


def benchmark(models, repeats):
    if sys.platform != 'linux' or sys.version_info[:2] != (3, 12):
        raise ValueError('Measured runtime requires Linux and CPython 3.12')
    versions = {name: importlib.metadata.version(name) for name in ('numpy', 'opencv-python-headless')}
    if versions != {'numpy': '2.2.6', 'opencv-python-headless': '4.12.0.88'}:
        raise ValueError('Install the exact hashed experiment requirements.lock')
    import cv2
    import numpy as np

    cv2.setNumThreads(1)
    cv2.ocl.setUseOpenCL(False)
    detector_pixels, crop_pixels = synthetic_bgr(320), synthetic_bgr(112)
    scene = np.frombuffer(detector_pixels, dtype=np.uint8).reshape(320, 320, 3)
    crop = np.frombuffer(crop_pixels, dtype=np.uint8).reshape(112, 112, 3)
    cold_wall, cold_cpu = time.perf_counter(), time.process_time()
    detector = cv2.FaceDetectorYN.create(str(models['yunet-fp32']['path']), '', (320, 320),
                                        0.9, 0.3, 5000, cv2.dnn.DNN_BACKEND_OPENCV,
                                        cv2.dnn.DNN_TARGET_CPU)
    recognizer = cv2.FaceRecognizerSF.create(str(models['sface-fp32']['path']), '',
                                            cv2.dnn.DNN_BACKEND_OPENCV, cv2.dnn.DNN_TARGET_CPU)
    cold = {'cpu_ms': (time.process_time() - cold_cpu) * 1000,
            'wall_ms': (time.perf_counter() - cold_wall) * 1000}

    def recognition():
        feature = recognizer.feature(crop)
        if feature.size != 128 or not np.isfinite(feature).all():
            raise ValueError('Invalid recognition output')
        # Never serialize, hash or print a feature vector.

    for _ in range(3):
        detector.detect(scene)
        recognition()
    _, faces = detector.detect(scene)
    stages = {'detection_320x320': measure(lambda: detector.detect(scene), repeats),
              'recognition_prepared_112x112': measure(recognition, repeats)}
    return {
        'schema_version': 1, 'issue': 'S01-04',
        'runner_sha256': digest_file(Path(__file__)),
        'dependency_lock_sha256': digest_file(HERE / 'requirements.lock'),
        'model_lock_sha256': digest_file(HERE / 'models.lock.json'),
        'observed_at_utc': datetime.now(timezone.utc).isoformat(),
        'host': {'os': sys.platform, 'architecture': platform.machine(),
                 'cpu_identity': cpu_identity(),
                 'kernel': platform.release(), 'logical_cpus': os.cpu_count(),
                 'python': platform.python_version()},
        'runtime': versions, 'opencv_threads': 1, 'target': 'CPU',
        'warmup_per_stage': 3, 'cold_model_load': cold,
        'fixture': {'generator': 'synthetic_bgr-v1',
                    'scene_sha256': hashlib.sha256(detector_pixels).hexdigest(),
                    'crop_sha256': hashlib.sha256(crop_pixels).hexdigest(),
                    'provenance': 'integer-generated synthetic image; no real person'},
        'models': [{key: value for key, value in model.items() if key != 'path'}
                   for model in models.values()],
        'detected_faces': 0 if faces is None else len(faces),
        'recognition_input': 'Prepared synthetic crop; independent of detector output',
        'recognition_output': {'dimensions': 128, 'all_finite': True, 'persisted': False},
        'stages': stages,
        'peak_process_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        'peak_scope': 'Whole fresh process including imports, model load, warmup and both stages',
        'limitations': ['No recognition accuracy, matching threshold or bias measured',
                        'No real faces, enrollment, identity matching, Swift, Kafka or attendance',
                        'Only this host/runtime was executed; no cross-CPU or deployment claim'],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--download', action='store_true', help='Fetch and verify pinned models/licenses')
    parser.add_argument('--prepare-only', action='store_true', help='Verify artifacts without importing ML packages')
    parser.add_argument('--repeats', type=int, default=20)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    if not 1 <= args.repeats <= 1000:
        parser.error('--repeats must be between 1 and 1000')
    models = artifacts(args.download)
    if args.prepare_only:
        print('PASS: pinned model and license checksums')
        return
    report = json.dumps(benchmark(models, args.repeats), indent=2) + '\n'
    if args.output:
        destination = args.output.resolve()
        if ROOT not in destination.parents:
            parser.error('--output must be inside this repository')
        destination.write_text(report, encoding='utf-8')
    else:
        print(report, end='')


if __name__ == '__main__':
    main()
