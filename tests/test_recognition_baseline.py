import importlib.util
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('recognition_baseline', ROOT / 'services/recognition/baseline.py')
baseline = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = baseline
spec.loader.exec_module(baseline)


class BaselineContractTests(unittest.TestCase):
    def test_cli_rejects_unexpected_face_count_before_writing_a_report(self):
        with patch.object(baseline, 'CPUBaseline') as runner, tempfile.TemporaryDirectory() as directory:
            runner.return_value.infer.return_value = baseline.Result((), {})
            output = Path(directory) / 'report.json'
            with self.assertRaisesRegex(ValueError, 'Expected 2 faces, observed 0'):
                baseline.main(['--model-cache', directory, '--similarity-threshold', '0.5',
                               '--expect-faces', '2', '--output', str(output)])
            self.assertFalse(output.exists())

    def test_cli_rejects_negative_counts_and_unpaired_fixture_arguments(self):
        base = ['--model-cache', 'unused', '--similarity-threshold', '0.5']
        for extra in (['--expect-faces', '-1'],
                      ['--expect-faces', '2', '--synthetic-image', 'unused.png'],
                      ['--expect-faces', '2', '--fixture-sha256', '0' * 64]):
            with self.subTest(extra=extra), patch.object(baseline, 'CPUBaseline') as runner, \
                    patch('sys.stderr'), self.assertRaises(SystemExit) as error:
                baseline.main(base + extra)
            self.assertEqual(error.exception.code, 2)
            runner.assert_not_called()

    def test_corrupt_png_decode_has_a_specific_error(self):
        with patch.object(baseline, 'read_synthetic_png', return_value=b'synthetic'), \
                patch.object(baseline, 'CPUBaseline') as runner:
            runner.return_value.cv2.imdecode.return_value = None
            with self.assertRaisesRegex(ValueError, 'PNG could not be decoded'):
                baseline.main(['--model-cache', 'unused', '--similarity-threshold', '0.5',
                               '--expect-faces', '2', '--synthetic-image', 'unused.png',
                               '--fixture-sha256', '0' * 64])
            runner.return_value.infer.assert_not_called()

    def test_invalid_threshold_is_rejected_before_loading_models(self):
        for value in (True, None, '0.5', 0, -1, 2, 10 ** 400, float('nan'), float('inf')):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'similarity_threshold'):
                baseline.CPUBaseline(Path('missing'), similarity_threshold=value)

    def test_runtime_version_mismatch_fails_before_inference(self):
        with patch.object(baseline.importlib.metadata, 'version', return_value='0'):
            with self.assertRaisesRegex(ValueError, 'requirements.lock'):
                baseline.CPUBaseline(Path('missing'), similarity_threshold=0.5)

    def test_missing_models_fail_closed(self):
        versions = {'numpy': '2.2.6', 'opencv-python-headless': '4.12.0.88'}
        with patch.object(baseline.importlib.metadata, 'version', side_effect=versions.__getitem__):
            with self.assertRaisesRegex(ValueError, 'Missing or corrupt'):
                baseline.CPUBaseline(Path('missing'), similarity_threshold=0.5)

    def test_cache_override_preserves_existing_default_cache_behavior(self):
        with tempfile.TemporaryDirectory() as directory:
            default_cache = Path(directory) / 'default'
            custom_cache = Path(directory) / 'custom'
            with patch.object(baseline.feasibility, 'CACHE', default_cache), \
                    patch.object(baseline.feasibility, 'verify_file') as verify:
                baseline.feasibility.artifacts()
                self.assertTrue(all(call.args[0].parent == default_cache for call in verify.call_args_list))
                self.assertEqual(verify.call_count, 4)
                verify.reset_mock()
                baseline.feasibility.artifacts(cache=custom_cache)
                self.assertTrue(all(call.args[0].parent == custom_cache for call in verify.call_args_list))
                self.assertEqual(verify.call_count, 4)

    def test_summary_and_repr_exclude_vectors(self):
        face = baseline.Detection((1, 2, 3, 4), 0.95, (0.123456789,) * 128)
        result = baseline.Result((face,), {'similarity_threshold': 0.5})
        report = result.report()
        self.assertEqual(report['face_count'], 1)
        self.assertEqual(report['embedding_dimensions'], [128])
        self.assertTrue(report['human_review_required'])
        self.assertNotIn('0.123456789', json.dumps(report) + repr(result) + repr(face))
        empty = baseline.Result((), {}).report()
        self.assertEqual((empty['outcome'], empty['embedding_dimensions']), ('no_faces', []))

    def test_report_mutation_does_not_change_the_result(self):
        result = baseline.Result((), {'models': [{'id': 'synthetic-model'}]})
        result.report()['models'].clear()
        self.assertEqual(result.provenance['models'], [{'id': 'synthetic-model'}])

    def test_fixture_rejection_happens_before_model_loading(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / 'fixture.png'
            fixture.write_bytes(b'malformed')
            with patch.object(baseline, 'CPUBaseline') as runner:
                with self.assertRaisesRegex(ValueError, 'PNG'):
                    baseline.main(['--model-cache', directory, '--synthetic-image', str(fixture),
                                   '--fixture-sha256', '0' * 64, '--similarity-threshold', '0.5',
                                   '--expect-faces', '2'])
                runner.assert_not_called()

    def test_png_header_size_and_checksum_are_checked_before_decoding(self):
        # Header-only data exercises preflight. The real decoder still validates
        # the complete PNG structure and CRCs in the opt-in pipeline.
        header = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'
                  + (320).to_bytes(4, 'big') * 2 + bytes(9))
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / 'fixture.png'
            fixture.write_bytes(header)
            digest = hashlib.sha256(header).hexdigest()
            self.assertEqual(baseline.read_synthetic_png(fixture, digest), header)
            for corrupt in (b'BADBYTES' + header[8:], header[:12] + b'IDAT' + header[16:]):
                fixture.write_bytes(corrupt)
                with self.assertRaisesRegex(ValueError, 'IHDR'):
                    baseline.read_synthetic_png(fixture, hashlib.sha256(corrupt).hexdigest())
            fixture.write_bytes(header)
            with self.assertRaisesRegex(ValueError, 'checksum'):
                baseline.read_synthetic_png(fixture, '0' * 64)
            fixture.write_bytes(header[:16] + (4097).to_bytes(4, 'big') + header[20:])
            with self.assertRaisesRegex(ValueError, 'dimensions'):
                baseline.read_synthetic_png(fixture, digest)
            fixture.write_bytes(header + bytes(16 * 1024 * 1024))
            with self.assertRaisesRegex(ValueError, '16 MiB'):
                baseline.read_synthetic_png(fixture, digest)


@unittest.skipUnless(os.environ.get('CIRRUS_MODEL_TESTS') == '1', 'Opt-in pinned CPU model execution')
class CPUModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = baseline.CPUBaseline(Path(os.environ['CIRRUS_MODEL_CACHE']), similarity_threshold=0.5)

    def test_no_faces_returns_empty_features_and_provenance(self):
        result = self.runner.infer(self.runner.np.zeros((320, 320, 3), dtype=self.runner.np.uint8))
        self.assertEqual(result.faces, ())
        self.assertEqual(result.report()['target'], 'CPU')
        self.assertEqual(result.report()['similarity_threshold'], 0.5)
        self.assertEqual(result.report()['verifier_sha256'],
                         baseline.feasibility.digest_file(Path(baseline.feasibility.__file__)))
        manifest = json.loads((ROOT / 'tests/fixtures/recognition/baseline.json').read_text())
        self.assertEqual(result.report()['input_sha256'], manifest['no_faces']['sha256'])
        for model in result.report()['models']:
            self.assertRegex(model['revision'], '^[0-9a-f]{40}$')
            self.assertRegex(model['sha256'], '^[0-9a-f]{64}$')

    def test_generated_two_faces_are_aligned_and_embedded(self):
        fixture = Path(os.environ['CIRRUS_SYNTHETIC_IMAGE'])
        manifest = json.loads((ROOT / 'tests/fixtures/recognition/baseline.json').read_text())
        digest = os.environ.get('CIRRUS_SYNTHETIC_SHA256', manifest['two_faces']['sha256'])
        baseline.read_synthetic_png(fixture, digest)
        image = self.runner.cv2.imread(str(fixture))
        result = self.runner.infer(image)
        self.assertEqual(len(result.faces), 2)
        for face in result.faces:
            self.assertEqual(len(face.embedding), 128)
            self.assertAlmostEqual(sum(x * x for x in face.embedding), 1, places=5)
        result.provenance['models'].clear()
        self.assertEqual(len(self.runner.provenance['models']), 2)
        self.runner.provenance['models'].clear()
        self.assertEqual(len(self.runner.provenance['models']), 2)

    def test_malformed_images_are_rejected(self):
        np = self.runner.np
        for image in (None, b'bad', np.zeros((0, 10, 3), dtype=np.uint8),
                      np.zeros((10, 10), dtype=np.uint8), np.zeros((10, 10, 3)),
                      np.zeros((4097, 1, 3), dtype=np.uint8)):
            with self.subTest(shape=getattr(image, 'shape', None)), self.assertRaises(ValueError):
                self.runner.infer(image)

    def test_detector_guard_cases_are_rejected_without_a_fixture(self):
        np = self.runner.np
        image = np.zeros((32, 32, 3), dtype=np.uint8)
        valid = [0, 0, 20, 20, 5, 5, 15, 5, 10, 10, 5, 15, 15, 15, 0.95]
        for index, value in ((0, float('nan')), (2, 0), (2, -1), (3, 0), (3, -1),
                             (14, 0.5), (14, 1.1)):
            row = valid.copy()
            row[index] = value
            with self.subTest(index=index, value=value), patch.object(self.runner, 'detector') as detector, \
                    patch.object(self.runner, 'recognizer') as recognizer:
                detector.detect.return_value = (1, np.array([row], dtype=np.float32))
                with self.assertRaises(ValueError):
                    self.runner.infer(image)
                recognizer.alignCrop.assert_not_called()

    def test_feature_shape_normalization_and_frame_copy_without_a_fixture(self):
        np = self.runner.np
        image = np.zeros((32, 32, 3), dtype=np.uint8)
        row = np.array([[0, 0, 20, 20, 5, 5, 15, 5, 10, 10, 5, 15, 15, 15, 0.95]], dtype=np.float32)
        with patch.object(self.runner, 'detector') as detector, \
                patch.object(self.runner, 'recognizer') as recognizer:
            def detect(frame):
                self.assertTrue(self.runner._lock.locked())
                frame.fill(255)
                return 1, row
            detector.detect.side_effect = detect
            recognizer.feature.return_value = np.ones((1, 127), dtype=np.float32)
            with self.assertRaisesRegex(ValueError, 'embedding'):
                self.runner.infer(image)
            recognizer.feature.return_value = np.full((1, 128), 2, dtype=np.float32)
            result = self.runner.infer(image)
            self.assertAlmostEqual(sum(x*x for x in result.faces[0].embedding), 1, places=5)
            self.assertFalse(image.any())
        self.runner.provenance['models'].clear()
        self.assertEqual(len(self.runner.provenance['models']), 2)

    def test_concurrent_different_image_sizes_keep_results_isolated(self):
        image = self.runner.cv2.imread(os.environ['CIRRUS_SYNTHETIC_IMAGE'])
        empty = self.runner.np.zeros((320, 320, 3), dtype=self.runner.np.uint8)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.runner.infer, (image, empty, image, empty)))
        self.assertEqual([len(result.faces) for result in results], [2, 0, 2, 0])

    def test_invalid_detector_and_embedding_outputs_are_rejected(self):
        np = self.runner.np
        image = np.zeros((32, 32, 3), dtype=np.uint8)
        with patch.object(self.runner, 'detector') as detector:
            detector.detect.return_value = (1, np.zeros((1, 14)))
            with self.assertRaisesRegex(ValueError, 'detector output'):
                self.runner.infer(image)
            row = np.array([[0, 0, 20, 20, 5, 5, 15, 5, 10, 10, 5, 15, 15, 15, 0.95]], dtype=np.float32)
            detector.detect.return_value = (1, row)
            with patch.object(self.runner, 'recognizer') as recognizer:
                recognizer.feature.return_value = np.zeros((1, 128))
                with self.assertRaisesRegex(ValueError, 'embedding'):
                    self.runner.infer(image)
                recognizer.feature.return_value = np.full((1, 128), float('nan'))
                with self.assertRaisesRegex(ValueError, 'embedding'):
                    self.runner.infer(image)

    def test_off_image_detections_never_reach_alignment(self):
        np = self.runner.np
        image = np.zeros((32, 32, 3), dtype=np.uint8)
        for x, y in ((10000, 0), (0, 10000), (-10000, 0), (0, -10000)):
            with self.subTest(x=x, y=y), patch.object(self.runner, 'detector') as detector, \
                    patch.object(self.runner, 'recognizer') as recognizer:
                row = [x, y, 20, 20, 5, 5, 15, 5, 10, 10, 5, 15, 15, 15, 0.95]
                detector.detect.return_value = (1, np.array([row], dtype=np.float32))
                with self.assertRaisesRegex(ValueError, 'box'):
                    self.runner.infer(image)
                recognizer.alignCrop.assert_not_called()

    def test_collapsed_or_collinear_landmarks_never_reach_alignment(self):
        np = self.runner.np
        image = np.zeros((32, 32, 3), dtype=np.uint8)
        for points in ([10] * 10, [5, 5, 7, 7, 9, 9, 11, 11, 13, 13]):
            with self.subTest(points=points), patch.object(self.runner, 'detector') as detector, \
                    patch.object(self.runner, 'recognizer') as recognizer:
                detector.detect.return_value = (1, np.array([[0, 0, 20, 20] + points + [0.95]], dtype=np.float32))
                with self.assertRaisesRegex(ValueError, 'landmarks'):
                    self.runner.infer(image)
                recognizer.alignCrop.assert_not_called()
