"""S01-06: the sample build script must never reuse an unverified builder.

A fake `docker` on PATH records every call, so no Docker daemon is needed.
"""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/build/reproducible-sample.sh'
BUILDKIT = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text())['images']['buildkit']['target']

FAKE_DOCKER = textwrap.dedent('''\
    #!/usr/bin/env python3
    import io, json, os, sys, tarfile
    args = sys.argv[1:]
    with open(os.environ['FAKE_LOG'], 'a') as log:
        log.write(' '.join(args) + '\\n')
    if args[:2] == ['buildx', 'build']:
        for arg in args:
            if arg.startswith('type=oci,dest='):
                dest = arg.split('dest=', 1)[1].split(',', 1)[0]
                data = json.dumps({'manifests': [{'digest': 'sha256:' + 'f' * 64}]}).encode()
                with tarfile.open(dest, 'w') as tar:
                    info = tarfile.TarInfo('index.json')
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
    elif args[:1] == ['inspect']:
        print(os.environ['FAKE_RUNNING_IMAGE'])
    elif args[:1] == ['run']:
        print('{"status": "ok"}')
    ''')


class ReproducibleSampleScriptTests(unittest.TestCase):
    def run_script(self, running_image):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        fake = tmp / 'bin/docker'
        fake.parent.mkdir()
        fake.write_text(FAKE_DOCKER)
        fake.chmod(0o755)
        log = tmp / 'calls.log'
        env = dict(os.environ, PATH=f'{fake.parent}{os.pathsep}{os.environ["PATH"]}',
                   FAKE_LOG=str(log), FAKE_RUNNING_IMAGE=running_image,
                   OUT=str(tmp / 'out'))
        result = subprocess.run(['bash', str(SCRIPT)], cwd=ROOT, env=env,
                                capture_output=True, text=True)
        return result, log.read_text().splitlines() if log.exists() else []

    def test_builder_is_recreated_from_pinned_image_before_building(self):
        result, calls = self.run_script(BUILDKIT)
        self.assertEqual(result.returncode, 0, result.stderr)
        first_build = next(i for i, c in enumerate(calls) if c.startswith('buildx build'))
        setup = calls[:first_build]
        self.assertTrue(any(c.startswith('buildx rm cirrus-s01-06') for c in setup), setup)
        self.assertIn(f'buildx create --name cirrus-s01-06 --driver docker-container '
                      f'--driver-opt image={BUILDKIT}', setup)
        self.assertFalse(any(c.startswith('buildx inspect cirrus-s01-06') for c in setup),
                         'must not branch on an existing builder')

    def test_builder_running_another_image_fails_before_building(self):
        result, calls = self.run_script('moby/buildkit:latest')
        self.assertEqual(result.returncode, 1)
        self.assertIn('FAIL: builder runs moby/buildkit:latest', result.stderr)
        self.assertFalse(any(c.startswith('buildx build') for c in calls), calls)


if __name__ == '__main__':
    unittest.main()
