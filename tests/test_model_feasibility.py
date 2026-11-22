"""Offline failure tests; no optional runtime, weights or network required."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / 'services/recognition/experiments'
spec = importlib.util.spec_from_file_location('feasibility', HERE / 'feasibility.py')
experiment = importlib.util.module_from_spec(spec)
spec.loader.exec_module(experiment)


class ModelExperimentTests(unittest.TestCase):
    def test_measure_preserves_samples_and_matching_summaries(self):
        with patch.object(experiment.time, 'perf_counter', side_effect=[0, .002, 1, 1.004]), \
                patch.object(experiment.time, 'process_time', side_effect=[0, .001, 1, 1.003]):
            result = experiment.measure(lambda: None, 2)
        for clock in ('cpu', 'wall'):
            samples = result[clock + '_samples_ms']
            self.assertEqual(len(samples), 2)
            self.assertEqual(result[clock], experiment.summarize(samples))

    def test_cpu_identity_excludes_serial_and_handles_unavailable_fields(self):
        with patch.object(Path, 'read_text', return_value='model name : Synthetic CPU\nSerial : secret\n'), \
                patch.object(experiment.platform, 'processor', return_value=''):
            self.assertEqual(experiment.cpu_identity(), {
                'reported_processor': 'unavailable', 'exposed_fields': {'model name': 'Synthetic CPU'}})
        with patch.object(Path, 'read_text', side_effect=OSError), \
                patch.object(experiment.platform, 'processor', return_value=''):
            self.assertEqual(experiment.cpu_identity()['exposed_fields'], {})

    def test_fixture_pixels_have_fixed_hashes(self):
        hashes = {112: 'e15fc6d0c567e30fc6c26b3e8e295465d6f24151c7dcae5f98d96dd147b8b50d',
                  320: '708cd47a9f2420ca29c22ea61b9b83a762897f1983b779f92abc4cafafe3b4a0'}
        for size, expected in hashes.items():
            image = experiment.synthetic_bgr(size)
            self.assertEqual(len(image), size * size * 3)
            self.assertEqual(hashlib.sha256(image).hexdigest(), expected)

    def test_corrupt_or_missing_model_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'model.onnx'
            sha = hashlib.sha256(b'correct').hexdigest()
            with self.assertRaisesRegex(ValueError, 'Missing or corrupt'):
                experiment.verify_file(path, sha, 7)
            path.write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError, 'Missing or corrupt'):
                experiment.verify_file(path, sha, 7)
            path.write_bytes(b'correct')
            experiment.verify_file(path, sha, 7)

    def test_verified_download_and_cached_recheck(self):
        payload = b'synthetic-model-not-real-weights'
        sha = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'model.onnx'
            with patch.object(experiment.urllib.request, 'urlopen', return_value=io.BytesIO(payload)) as urlopen:
                experiment.fetch_file('https://example.invalid/model', path, sha, len(payload))
                experiment.fetch_file('https://example.invalid/model', path, sha, len(payload))
            urlopen.assert_called_once()
            path.write_bytes(b'x' * len(payload))
            with patch.object(experiment.urllib.request, 'urlopen') as urlopen:
                with self.assertRaisesRegex(ValueError, 'Missing or corrupt'):
                    experiment.fetch_file('https://example.invalid/model', path, sha, len(payload))
            urlopen.assert_not_called()

    def test_failed_download_never_leaves_a_usable_or_partial_artifact(self):
        for payload in (b'tiny', b'too-large-payload'):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / 'model.onnx'
                with patch.object(experiment.urllib.request, 'urlopen', return_value=io.BytesIO(payload)):
                    with self.assertRaises(ValueError):
                        experiment.fetch_file('https://example.invalid/model', path, '0' * 64, 8)
                self.assertFalse(path.exists())
                self.assertFalse(path.with_suffix('.onnx.part').exists())

    def test_prepare_without_download_is_offline_and_rejects_missing_models(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(experiment, 'CACHE', Path(temp)), \
                patch.object(experiment.urllib.request, 'urlopen') as urlopen:
            with self.assertRaisesRegex(ValueError, 'Missing or corrupt'):
                experiment.artifacts(download=False)
        urlopen.assert_not_called()

    def test_model_lock_is_immutable_and_license_pinned(self):
        lock = json.loads((HERE / 'models.lock.json').read_text())
        self.assertEqual(set(lock['selected']), {'sface-fp32', 'yunet-fp32'})
        for model in lock['models']:
            self.assertRegex(model['revision'], r'^[a-f0-9]{40}$')
            for field in ('sha256', 'license_sha256'):
                self.assertRegex(model[field], r'^[a-f0-9]{64}$')
            self.assertGreater(model['size_bytes'], 0)
            self.assertIn(model['license'], ('Apache-2.0', 'MIT'))

    def test_timing_summary_uses_nearest_rank_p95(self):
        summary = experiment.summarize(list(range(1, 21)))
        self.assertEqual(summary, {'samples': 20, 'mean_ms': 10.5, 'p50_ms': 10.5, 'p95_ms': 19})
        for samples in ([], [-1], [float('nan')], [float('inf')]):
            with self.assertRaises(ValueError):
                experiment.summarize(samples)

    def test_wrong_runtime_dependencies_are_rejected_before_importing_opencv(self):
        with patch.object(experiment.sys, 'platform', 'linux'), \
                patch.object(experiment.sys, 'version_info', (3, 12)), \
                patch.object(experiment.importlib.metadata, 'version', return_value='unexpected'):
            with self.assertRaisesRegex(ValueError, 'exact hashed'):
                experiment.benchmark({}, 1)

    def test_unmeasured_runtime_is_rejected_before_loading_models(self):
        with patch.object(experiment.sys, 'version_info', (3, 13)):
            with self.assertRaisesRegex(ValueError, 'CPython 3.12'):
                experiment.benchmark({}, 1)


if __name__ == '__main__':
    unittest.main()
