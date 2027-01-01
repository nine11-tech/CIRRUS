import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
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
        self.assertRejects('exact version with ==')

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

    def test_model_missing_from_lock_is_rejected(self):
        self.write('services/recognition/experiments/models.lock.json', json.dumps({'models': []}))
        self.assertRejects('models.sface-fp32: missing from')

    def test_extra_lock_models_are_allowed(self):
        lock = {'models': [
            {'id': 'sface-fp32', 'repository': 'opencv/face_recognition_sface', 'revision': 'c' * 40},
            {'id': 'sface-int8', 'repository': 'opencv/face_recognition_sface', 'revision': 'c' * 40}]}
        self.write('services/recognition/experiments/models.lock.json', json.dumps(lock))
        self.assertEqual(self.errors(), [])

    def test_arg_default_base_is_resolved_and_checked(self):
        self.write('app/Dockerfile', 'ARG BASE=python:latest\nFROM ${BASE}\n')
        self.assertRejects('"python:latest" must be')

    def test_pinned_arg_default_base_passes(self):
        self.write('app/Dockerfile', f'ARG BASE={IMAGE}\nFROM $BASE AS base\nFROM base\n')
        self.assertEqual(self.errors(), [])

    def test_stage_local_arg_does_not_hide_floating_global_base(self):
        self.write('app/Dockerfile', f'ARG BASE=python:latest\nFROM ${{BASE}} AS base\n'
                   f'ARG BASE={IMAGE}\nFROM base\n')
        self.assertRejects('"python:latest" must be')

    def test_stage_local_arg_does_not_reject_pinned_global_base(self):
        self.write('app/Dockerfile', f'ARG BASE={IMAGE}\nFROM ${{BASE}} AS base\n'
                   'ARG BASE=python:latest\nFROM base\n')
        self.assertEqual(self.errors(), [])

    def test_stage_local_default_does_not_fill_global_arg(self):
        self.write('app/Dockerfile', f'ARG BASE\nFROM ${{BASE}} AS base\n'
                   f'ARG BASE={IMAGE}\nFROM base\n')
        self.assertRejects('variable without a pinned default')

    def test_variable_without_default_is_rejected(self):
        self.write('app/Dockerfile', 'ARG BASE\nFROM ${BASE}\n')
        self.assertRejects('variable without a pinned default')

    def test_compose_variable_image_is_rejected(self):
        self.write('compose.yaml', 'services:\n  app:\n    image: ${APP_IMAGE}\n')
        self.assertRejects('variable without a pinned default')

    def test_docker_action_must_be_digest_pinned(self):
        self.write('.github/workflows/ci.yml', 'steps:\n  - uses: docker://alpine:latest\n')
        self.assertRejects('"alpine:latest" must be')

    def test_pinned_docker_action_passes(self):
        self.write('.github/workflows/ci.yml', f'steps:\n  - uses: docker://{IMAGE}\n')
        self.assertEqual(self.errors(), [])

    def test_lock_includes_are_rejected(self):
        for option in ('-r extra-requirements.txt', '--requirement=extra.txt',
                       '-c constraints.txt', '-e .'):
            with self.subTest(option=option):
                self.write('requirements-review.lock', option + '\n')
                self.write('extra-requirements.txt', 'numpy>=2\n')
                self.assertRejects('includes unchecked dependency input')

    def test_installer_options_are_allowed(self):
        self.write('requirements.lock', '--only-binary=:all:\nnumpy==2.2.6 \\\n'
                   '    --hash=sha256:' + 'd' * 64 + '\n')
        self.assertEqual(self.errors(), [])

    def test_cli_rejects_reviewer_cases(self):
        self.write('app/Dockerfile', 'ARG BASE=python:latest\nFROM ${BASE}\n')
        shutil.copytree(ROOT / 'scripts', self.root / 'scripts')
        result = subprocess.run([sys.executable, 'scripts/checks/pins.py'], cwd=self.root,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('python:latest', result.stdout)

    def test_wildcard_and_inexact_versions_are_rejected(self):
        for spec in ('numpy==2.*', 'numpy===2.2.6', 'numpy==2.2.6,<3'):
            with self.subTest(spec=spec):
                self.write('requirements.lock', f'{spec} --hash=sha256:{"d" * 64}\n')
                self.assertRejects('exact version')

    def test_malformed_hashes_are_rejected(self):
        for digest in ('sha256:invalid', 'sha256:' + 'd' * 63, 'sha256:' + 'D' * 64,
                       'md5:' + 'd' * 32):
            with self.subTest(digest=digest):
                self.write('requirements.lock', f'numpy==2.2.6 --hash={digest}\n')
                self.assertRejects('not sha256:<64 hex>')

    def test_one_bad_hash_among_good_ones_is_rejected(self):
        self.write('requirements.lock', f'numpy==2.2.6 --hash=sha256:{"d" * 64} '
                   '--hash=sha256:invalid\n')
        self.assertRejects('not sha256:<64 hex>')

    def test_environment_marker_after_exact_version_passes(self):
        self.write('requirements.lock', 'numpy==2.2.6 ; python_version >= "3.12" \\\n'
                   f'    --hash=sha256:{"d" * 64}\n')
        self.assertEqual(self.errors(), [])

    def test_compose_flow_mapping_image_is_checked(self):
        self.write('compose.yaml', 'services: {db: {image: postgres:latest}}\n')
        self.assertRejects('"postgres:latest" must be')

    def test_workflow_flow_mapping_action_is_checked(self):
        self.write('.github/workflows/ci.yml', 'steps:\n  - {uses: actions/checkout@v4}\n')
        self.assertRejects('"actions/checkout@v4" must be pinned')

    def test_flow_mapping_with_other_keys_is_checked(self):
        self.write('.github/workflows/ci.yml',
                   'steps:\n  - {name: checkout, uses: actions/checkout@v4}\n')
        self.assertRejects('"actions/checkout@v4" must be pinned')

    def test_pinned_flow_mappings_pass(self):
        self.write('compose.yaml', f'services: {{db: {{image: "{IMAGE}"}}}}\n')
        self.write('.github/workflows/ci.yml', f'steps:\n  - {{uses: actions/checkout@{SHA}}}\n')
        self.assertEqual(self.errors(), [])

    def test_quoted_compose_image_key_is_checked(self):
        for key in ('"image"', "'image'", 'image '):
            with self.subTest(key=key):
                self.write('compose.yaml', f'services: {{db: {{{key}: postgres:latest}}}}\n')
                self.assertRejects('"postgres:latest" must be')

    def test_quoted_workflow_uses_key_is_checked(self):
        for key in ("'uses'", '"uses"', 'uses '):
            with self.subTest(key=key):
                self.write('.github/workflows/ci.yml',
                           f'steps:\n  - {{{key}: actions/checkout@v4}}\n')
                self.assertRejects('"actions/checkout@v4" must be pinned')

    def test_quoted_block_style_keys_are_checked(self):
        self.write('compose.yaml', 'services:\n  db:\n    "image": postgres:latest\n')
        self.write('.github/workflows/ci.yml', "steps:\n  - 'uses': actions/checkout@v4\n")
        self.assertRejects('"postgres:latest" must be')
        self.assertRejects('"actions/checkout@v4" must be pinned')

    def test_quoted_keys_with_pinned_values_pass(self):
        self.write('compose.yaml', f'services: {{db: {{"image": "{IMAGE}"}}}}\n')
        self.write('.github/workflows/ci.yml', f"steps:\n  - {{'uses': actions/checkout@{SHA}}}\n")
        self.assertEqual(self.errors(), [])

    def test_yaml_alias_image_fails_closed(self):
        self.write('compose.yaml', 'services:\n  db:\n    image: *db_image\n')
        self.assertRejects('compose.yaml:3: "image:" must be followed by one plain reference')

    def test_multiline_flow_mapping_image_fails_closed(self):
        self.write('compose.yaml', 'services:\n  db: {"image":\n    postgres:latest}\n')
        self.assertRejects('compose.yaml:2: ""image":" must be followed by one plain reference')

    def test_multiline_flow_mapping_uses_fails_closed(self):
        self.write('.github/workflows/ci.yml',
                   'steps:\n  - {"uses":\n      actions/checkout@v4}\n')
        self.assertRejects('ci.yml:2: ""uses":" must be followed by one plain reference')

    def test_block_style_value_on_next_line_fails_closed(self):
        self.write('compose.yaml', 'services:\n  db:\n    image:\n      postgres:latest\n')
        self.write('.github/workflows/ci.yml', 'steps:\n  - uses:\n      actions/checkout@v4\n')
        self.assertRejects('compose.yaml:3: "image:" must be followed')
        self.assertRejects('ci.yml:2: "uses:" must be followed')

    def test_non_plain_yaml_values_fail_closed(self):
        for value in ('|\n      python:latest', '>-\n      python:latest', f'&base {IMAGE}',
                      f'!!str {IMAGE}', f'[{IMAGE}]', '# comment only'):
            with self.subTest(value=value):
                self.write('compose.yaml', f'services:\n  db:\n    image: {value}\n')
                self.assertRejects('must be followed by one plain reference')

    def test_pinned_values_with_comments_and_flow_neighbours_pass(self):
        self.write('compose.yaml', f'services:\n  db: {{"image": "{IMAGE}", restart: "no"}}\n'
                   f'  web:\n    image: {IMAGE} # pinned\n')
        self.write('.github/workflows/ci.yml',
                   f'steps:\n  - {{name: checkout, "uses": actions/checkout@{SHA}}}\n')
        self.assertEqual(self.errors(), [])

    def test_unreadable_manifest_fails_closed(self):
        self.write('infrastructure/versions.toml', 'schema_version = [')
        self.assertRejects('cannot read')

    def test_local_and_venv_directories_are_ignored(self):
        self.write('.venv/lib/requirements.lock', 'anything>=1\n')
        self.write('.local/Dockerfile', 'FROM python:latest\n')
        self.assertEqual(self.errors(), [])


PLACEHOLDER = 'ghcr.io/nine11-tech/cirrus-auth:0.0.0-placeholder@sha256:' + '0' * 64
TBD_IMAGE = f'''
[images.cirrus-auth]
current = "not built"
target = "TBD"
placeholder = "{PLACEHOLDER}"
evidence = "S03-11"
owner = "R5"
status = "tbd"
'''


class KubernetesPinTests(unittest.TestCase):
    """S03-11: chart values and fixtures are pin-checked; placeholders stay in fixtures."""
    write, errors, assertRejects = PinTests.write, PinTests.errors, PinTests.assertRejects

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.write('infrastructure/versions.toml', VALID + TBD_IMAGE)
        self.write('infrastructure/kubernetes/charts/cirrus/values.yaml', f'postgres:\n  image: {IMAGE}\n')
        self.write('infrastructure/kubernetes/fixtures/values-fixture.yaml',
                   f'services:\n  auth:\n    image: {PLACEHOLDER}\n')

    def test_chart_values_and_fixture_pass(self):
        self.assertEqual(self.errors(), [])

    def test_chart_values_image_without_digest_is_rejected(self):
        self.write('infrastructure/kubernetes/charts/cirrus/values.yaml', 'postgres:\n  image: postgres:18\n')
        self.assertRejects('values.yaml: image "postgres:18"')

    def test_values_file_outside_kubernetes_is_checked(self):
        self.write('deploy/values-prod.yaml', 'image: postgres:18\n')
        self.assertRejects('values-prod.yaml: image "postgres:18"')

    def test_nested_image_map_is_rejected(self):
        self.write('infrastructure/kubernetes/fixtures/values-fixture.yaml',
                   'services:\n  auth:\n    image:\n      repository: x\n')
        self.assertRejects('one plain reference')

    def test_templates_are_left_to_the_render_check(self):
        self.write('infrastructure/kubernetes/charts/cirrus/templates/x.yaml', 'image: {{ .Values.image }}\n')
        self.assertEqual(self.errors(), [])

    def test_placeholder_outside_fixtures_is_rejected(self):
        self.write('infrastructure/kubernetes/charts/cirrus/values.yaml', f'auth:\n  image: {PLACEHOLDER}\n')
        self.assertRejects('allowed only in infrastructure/kubernetes/fixtures/')

    def test_placeholder_in_compose_is_rejected(self):
        self.write('compose.yaml', f'services:\n  auth:\n    image: {PLACEHOLDER}\n')
        self.assertRejects('allowed only in')

    def test_placeholder_needs_tbd_status(self):
        self.write('infrastructure/versions.toml', VALID + TBD_IMAGE.replace(
            'target = "TBD"', f'target = "{IMAGE}"').replace('status = "tbd"', 'status = "candidate"'))
        self.assertRejects('only a "tbd" image may have a placeholder')

    def test_placeholder_needs_zero_digest(self):
        self.write('infrastructure/versions.toml', VALID + TBD_IMAGE.replace('0' * 64, 'a' * 64))
        self.assertRejects('placeholder must be')

    def test_unlisted_placeholder_in_fixture_is_rejected(self):
        self.write('infrastructure/kubernetes/fixtures/values-fixture.yaml',
                   'services:\n  auth:\n    image: ghcr.io/x/y:0.0.0-placeholder@sha256:' + '0' * 64 + '\n')
        self.assertRejects('not listed in')


if __name__ == '__main__':
    unittest.main()
