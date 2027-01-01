"""The model fill rehearsal reads the README Job and builds synthetic pins. No Docker needed;
`scripts/checks/model_fill_rehearsal.py --image <local image>` runs the containers."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import tracemalloc
import unittest
from unittest import mock
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('rehearsal', ROOT / 'scripts/checks/model_fill_rehearsal.py')
rehearsal = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rehearsal)

README = (ROOT / rehearsal.README).read_text(encoding='utf-8')
LOCK = json.loads((ROOT / rehearsal.EXPERIMENTS / 'models.lock.json').read_text(encoding='utf-8'))
VALUES = (ROOT / 'infrastructure/kubernetes/charts/cirrus/values.yaml').read_text(encoding='utf-8')


class FillJobTests(unittest.TestCase):
    def test_readme_job_matches_the_chart_and_the_worker(self):
        job = rehearsal.fill_job(README)
        uid = int(re.search(r'serviceSecurity:\n  runAsUser: (\d+)\n  runAsGroup: (\d+)\n  fsGroup: (\d+)',
                            VALUES).group(1))
        self.assertEqual((job['user'], job['group'], job['fs_group']), (uid, uid, uid))
        self.assertTrue(job['read_only_root'])
        self.assertEqual(job['memory'], '128Mi')
        self.assertEqual(job['command'][:3], ['python3', '-B', '-c'])
        # It downloads into the claim it mounts, through the verifier the worker uses.
        self.assertIn(f"feasibility.artifacts(download=True, cache='{job['mount']}')", job['command'][3])
        self.assertIn(f'CIRRUS_RECOGNITION_MODEL_CACHE: {rehearsal.MODEL_CACHE}', VALUES)

    def test_a_readme_without_the_job_or_with_an_ambiguous_one_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'no cirrus-recognition-models-fill Job'):
            rehearsal.fill_job(README.replace('cirrus-recognition-models-fill}', 'other}'))
        doubled = README.replace('runAsUser: 10001,', 'runAsUser: 10001, runAsUser: 0,', 1)
        with self.assertRaisesRegex(ValueError, 'runAsUser'):
            rehearsal.fill_job(doubled)
        with self.assertRaisesRegex(ValueError, 'readOnlyRootFilesystem'):
            rehearsal.fill_job(README.replace('readOnlyRootFilesystem: true, ', ''))


class ImageTests(unittest.TestCase):
    def test_the_working_directory_is_the_recognition_images(self):
        dockerfile = (ROOT / 'infrastructure/docker/recognition/Dockerfile').read_text(encoding='utf-8')
        self.assertIn(f'WORKDIR {rehearsal.WORKDIR}\n', dockerfile)
        self.assertEqual(rehearsal.WORKDIR, '/opt/cirrus')


class ShimTests(unittest.TestCase):
    """The shim streams: a corrupt download of the largest pinned file stays far below the Job's
    128 MiB (it used to hold three copies of the file at once)."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder)
        (self.folder / 'upstream').mkdir()
        self.size = max(m['size_bytes'] for m in LOCK['models'] if m['id'] in LOCK['selected'])
        self.data = rehearsal.synthetic_bytes(b'shim', self.size)
        (self.folder / 'upstream' / 'model.onnx').write_bytes(self.data)
        (self.folder / 'served.json').write_text(json.dumps({'https://example.invalid/model.onnx': 'model.onnx'}))
        self.namespace = {'__file__': str(self.folder / 'sitecustomize.py'), '__name__': 'sitecustomize'}
        original = urllib.request.urlopen
        self.addCleanup(setattr, urllib.request, 'urlopen', original)
        exec(compile(rehearsal.SHIM, 'sitecustomize.py', 'exec'), self.namespace)

    def read(self, **env):
        with mock.patch.dict(os.environ, env):
            tracemalloc.start()
            try:
                out = hashlib.sha256()
                with self.namespace['_urlopen']('https://example.invalid/model.onnx', timeout=60) as response:
                    for chunk in iter(lambda: response.read(1024 * 1024), b''):  # as feasibility.download reads
                        out.update(chunk)
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
        return out.hexdigest(), peak

    def test_a_plain_download_streams_the_file(self):
        digest, peak = self.read()
        self.assertEqual(digest, hashlib.sha256(self.data).hexdigest())
        self.assertLess(peak, 8 * 1024 * 1024)

    def test_a_corrupt_download_flips_one_byte_and_streams(self):
        digest, peak = self.read(REHEARSAL_CORRUPT='model.onnx')
        self.assertEqual(digest, hashlib.sha256(bytes([self.data[0] ^ 1]) + self.data[1:]).hexdigest())
        self.assertLess(peak, 8 * 1024 * 1024, f'{peak} bytes for a {self.size}-byte file')

    def test_refusals(self):
        with mock.patch.dict(os.environ, {'REHEARSAL_SERVE': 'none'}), self.assertRaisesRegex(OSError, 'refused'):
            self.namespace['_urlopen']('https://example.invalid/model.onnx')
        with self.assertRaisesRegex(OSError, 'unexpected URL'):
            self.namespace['_urlopen']('https://example.invalid/other')


class SyntheticLockTests(unittest.TestCase):
    def test_selected_files_get_synthetic_bytes_of_the_pinned_size(self):
        lock, files = rehearsal.synthetic_lock(LOCK)
        selected = [m for m in LOCK['models'] if m['id'] in LOCK['selected']]
        names = {m['filename'] for m in selected} | {m['id'] + '.LICENSE' for m in selected}
        self.assertEqual(set(files), names)
        for original, synthetic in zip(LOCK['models'], lock['models']):
            if original['id'] not in LOCK['selected']:
                self.assertEqual(original, synthetic)
                continue
            data, licence = files[original['filename']], files[original['id'] + '.LICENSE']
            self.assertEqual(len(data), original['size_bytes'])
            self.assertEqual(len(licence), original['license_size_bytes'])
            self.assertEqual(synthetic['sha256'], hashlib.sha256(data).hexdigest())
            self.assertEqual(synthetic['license_sha256'], hashlib.sha256(licence).hexdigest())
            # Never the real pins: a synthetic file can never pass for a real model.
            self.assertNotEqual(synthetic['sha256'], original['sha256'])
            for key in ('filename', 'repository', 'revision', 'size_bytes'):
                self.assertEqual(synthetic[key], original[key])

    def test_served_urls_are_the_pinned_ones(self):
        urls = rehearsal.served_urls(LOCK)
        self.assertEqual(len(urls), 2 * len(LOCK['selected']))
        for model in (m for m in LOCK['models'] if m['id'] in LOCK['selected']):
            base = f"https://huggingface.co/{model['repository']}/resolve/{model['revision']}/"
            self.assertEqual(urls[base + model['filename']], model['filename'])
            self.assertEqual(urls[base + 'LICENSE'], model['id'] + '.LICENSE')

    def test_synthetic_bytes_are_deterministic(self):
        self.assertEqual(rehearsal.synthetic_bytes(b'x', 5000), rehearsal.synthetic_bytes(b'x', 5000))
        self.assertNotEqual(rehearsal.synthetic_bytes(b'x', 64), rehearsal.synthetic_bytes(b'y', 64))
        self.assertEqual(len(rehearsal.synthetic_bytes(b'x', 0)), 0)


if __name__ == '__main__':
    unittest.main()
