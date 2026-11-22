import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('pins', ROOT / 'scripts/checks/pins.py')
pins = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pins)

DIGEST = 'sha256:' + 'a' * 64
IMAGE = f'python:3.12.16-slim@{DIGEST}'
SHA = 'b' * 40
VALID = f'''schema_version = 1
[images.python]
current = "{IMAGE}"
target = "{IMAGE}"
evidence = "S01-06"
owner = "R5"
status = "approved"
[ci.checkout]
current = "actions/checkout@{SHA}"
target = "actions/checkout@{SHA}"
evidence = "S01-06"
owner = "R5"
status = "approved"
[cloud.devstack]
current = "master"
target = "TBD"
evidence = "#89"
owner = "R2"
status = "tbd"
[models.sface-fp32]
current = "opencv/face_recognition_sface@{'c' * 40}"
target = "opencv/face_recognition_sface@{'c' * 40}"
evidence = "#82"
owner = "R4"
status = "candidate"
'''


class PinTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.write('infrastructure/versions.toml', VALID)
        self.write('app/Dockerfile', f'FROM {IMAGE} AS base\nFROM base\n')
        self.write('.github/workflows/ci.yml', f'steps:\n  - uses: actions/checkout@{SHA}\n')
        self.write('requirements.lock', 'numpy==2.2.6 \\\n    --hash=sha256:' + 'd' * 64 + '\n')

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def errors(self):
        return pins.check(self.root)

    def assertRejects(self, fragment):
        errors = self.errors()
        self.assertTrue(any(fragment in e for e in errors), errors)

    def test_valid_repository_passes(self):
        self.assertEqual(self.errors(), [])

    def test_real_repository_passes(self):
        self.assertEqual(pins.check(ROOT), [])

    def test_dockerfile_tag_without_digest_is_rejected(self):
        self.write('app/Dockerfile', 'FROM python:3.12.16-slim\n')
        self.assertRejects('must be name:tag@sha256')

    def test_latest_tag_is_rejected_even_with_digest(self):
        self.write('app/Dockerfile', f'FROM python:latest@{DIGEST}\n')
        self.assertRejects('must be name:tag@sha256')

    def test_image_missing_from_manifest_is_rejected(self):
        self.write('app/Dockerfile', f'FROM postgres:18.7@{DIGEST}\n')
        self.assertRejects('not listed in')

    def test_compose_image_is_checked(self):
        self.write('infrastructure/docker/compose.yaml', 'services:\n  db:\n    image: postgres:18\n')
        self.assertRejects('compose.yaml: image "postgres:18"')

    def test_action_pinned_by_tag_is_rejected(self):
        self.write('.github/workflows/ci.yml', 'steps:\n  - uses: actions/checkout@v4\n')
        self.assertRejects('full commit SHA')

    def test_unhashed_lock_entry_is_rejected(self):
        self.write('requirements.lock', 'numpy==2.2.6\n')
        self.assertRejects('has no --hash')

    def test_unpinned_lock_entry_is_rejected(self):
        self.write('requirements.lock', 'numpy>=2 --hash=sha256:' + 'd' * 64 + '\n')
        self.assertRejects('must be pinned with ==')

    def test_tbd_requires_tbd_status(self):
        self.write('infrastructure/versions.toml', VALID.replace('status = "tbd"', 'status = "candidate"'))
        self.assertRejects('go together')

    def test_latest_in_manifest_is_rejected(self):
        self.write('infrastructure/versions.toml', VALID.replace(
            'target = "TBD"\nevidence = "#89"\nowner = "R2"\nstatus = "tbd"',
            'target = "latest"\nevidence = "#89"\nowner = "R2"\nstatus = "candidate"'))
        self.assertRejects('floating "latest"')

    def test_missing_evidence_and_bad_owner_are_rejected(self):
        self.write('infrastructure/versions.toml', VALID.replace('evidence = "#89"', 'evidence = "asked Khalid"')
                   .replace('owner = "R2"', 'owner = "Khalid"'))
        errors = self.errors()
        self.assertTrue(any('evidence must cite' in e for e in errors), errors)
        self.assertTrue(any('owner must be R1..R5' in e for e in errors), errors)

    def test_missing_field_is_rejected(self):
        self.write('infrastructure/versions.toml', VALID.replace('current = "master"\n', ''))
        self.assertRejects('missing current')

    def test_model_lock_must_match_manifest(self):
        lock = {'models': [{'id': 'sface-fp32', 'repository': 'opencv/face_recognition_sface',
                            'revision': 'e' * 40}]}
        self.write('services/recognition/experiments/models.lock.json', json.dumps(lock))
        self.assertRejects('differs from')

    def test_unreadable_manifest_fails_closed(self):
        self.write('infrastructure/versions.toml', 'schema_version = [')
        self.assertRejects('cannot read')

    def test_local_and_venv_directories_are_ignored(self):
        self.write('.venv/lib/requirements.lock', 'anything>=1\n')
        self.write('.local/Dockerfile', 'FROM python:latest\n')
        self.assertEqual(self.errors(), [])


if __name__ == '__main__':
    unittest.main()
