"""S01-06: the sample build script must use only its own pinned builder.

A fake `docker` on PATH records every call, so no Docker daemon is needed.
"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import textwrap
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/build/reproducible-sample.sh'
BUILDKIT = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text())['images']['buildkit']['target']
OWN = re.compile(r'cirrus-s01-06-\d+-\d+')

FAKE_DOCKER = textwrap.dedent('''\
    #!/usr/bin/env python3
    import io, json, os, sys, tarfile
    args = sys.argv[1:]
    state = os.environ['FAKE_STATE']
    with open(os.environ['FAKE_LOG'], 'a') as log:
        log.write(' '.join(args) + '\\n')
    existing = set(open(state).read().split()) if os.path.exists(state) else set()
    if args[:2] == ['buildx', 'inspect']:
        name = args[-1]
        sys.exit(0 if name in existing or os.environ.get('FAKE_ALL_EXIST') else 1)
    if args[:2] == ['buildx', 'create']:
        with open(state, 'a') as f:
            f.write(args[args.index('--name') + 1] + '\\n')
    elif args[:2] == ['buildx', 'build']:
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
    def run_script(self, running_image=BUILDKIT, existing=(), **extra_env):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        fake = tmp / 'bin/docker'
        fake.parent.mkdir()
        fake.write_text(FAKE_DOCKER)
        fake.chmod(0o755)
        log, state = tmp / 'calls.log', tmp / 'builders'
        state.write_text(''.join(name + '\n' for name in existing))
        env = dict(os.environ, PATH=f'{fake.parent}{os.pathsep}{os.environ["PATH"]}',
                   FAKE_LOG=str(log), FAKE_STATE=str(state),
                   FAKE_RUNNING_IMAGE=running_image, OUT=str(tmp / 'out'), **extra_env)
        result = subprocess.run(['bash', str(SCRIPT)], cwd=ROOT, env=env,
                                capture_output=True, text=True)
        return result, log.read_text().splitlines() if log.exists() else []

    def removed(self, calls):
        return [c.split()[-1] for c in calls if c.startswith('buildx rm')]

    def test_builds_only_with_own_builder_from_pinned_image(self):
        result, calls = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        creates = [c for c in calls if c.startswith('buildx create')]
        self.assertEqual(len(creates), 1, calls)
        name = creates[0].split('--name ')[1].split()[0]
        self.assertRegex(name, OWN)
        self.assertIn(f'--driver docker-container --driver-opt image={BUILDKIT}', creates[0])
        builds = [c for c in calls if c.startswith('buildx build')]
        self.assertTrue(builds)
        self.assertTrue(all(f'--builder {name} ' in c for c in builds), builds)
        self.assertEqual(self.removed(calls), [name])

    def test_existing_builders_are_preserved(self):
        result, calls = self.run_script(existing=('cirrus-s01-06', 'teammate'),
                                        BUILDER='teammate')
        self.assertEqual(result.returncode, 0, result.stderr)
        removed = self.removed(calls)
        self.assertNotIn('cirrus-s01-06', removed)
        self.assertNotIn('teammate', removed)
        self.assertFalse(any('--builder teammate ' in c or '--builder cirrus-s01-06 ' in c
                             for c in calls), calls)

    def test_name_collision_is_refused_without_changes(self):
        result, calls = self.run_script(FAKE_ALL_EXIST='1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('already exists', result.stderr)
        self.assertFalse(any(c.startswith(('buildx create', 'buildx rm', 'buildx build'))
                             for c in calls), calls)

    def test_builder_running_another_image_fails_before_building(self):
        result, calls = self.run_script('moby/buildkit:latest')
        self.assertEqual(result.returncode, 1)
        self.assertIn('FAIL: builder runs moby/buildkit:latest', result.stderr)
        self.assertFalse(any(c.startswith('buildx build') for c in calls), calls)
        # The script still removes the builder it created, and only that one.
        removed = self.removed(calls)
        self.assertEqual(len(removed), 1)
        self.assertRegex(removed[0], OWN)


if __name__ == '__main__':
    unittest.main()
