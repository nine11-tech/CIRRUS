"""Release-safety rule: pinned CIRRUS release images come only from ghcr.io/nine11-tech.

scripts/checks/release_registry.py, as used by pins.py (versions.toml) and k8s_render.py
--release (the render that release_values.py runs on a filled VALUES file).
"""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tomllib
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CHECKS = ROOT / 'scripts/checks'


def load(name):
    spec = importlib.util.spec_from_file_location(name, CHECKS / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


registry = load('release_registry')
pins = load('pins')
k8s = load('k8s_render')

DIGEST = 'sha256:' + '1' * 64
TAG = ':git-0123456789ab'
GHCR = 'ghcr.io/nine11-tech'
LOCAL = 'localhost/nine11-tech'
NAMES = ('auth', 'students', 'recognition', 'attendance', 'notifications', 'migrations', 'teacher-web')
THIRD_PARTY = (
    f'postgres:18.1-trixie@{DIGEST}', f'apache/kafka:4.1.1@{DIGEST}', f'traefik:v3.7.15@{DIGEST}',
    f'alpine/helm:3.22.1@{DIGEST}', f'registry:2.8.3@{DIGEST}', f'python:3.12.16-slim-trixie@{DIGEST}',
    f'ghcr.io/other-org/some-tool:1.0@{DIGEST}', f'ghcr.io/nine11-tech/cirrus-docs:1.0@{DIGEST}',
)
# Each is a CIRRUS release image somewhere other than exactly ghcr.io/nine11-tech, or malformed.
REFUSED = {
    'another host': f'quay.io/nine11-tech/cirrus-auth:git-0123456789ab@{DIGEST}',
    'localhost': f'localhost/nine11-tech/cirrus-auth:git-0123456789ab@{DIGEST}',
    'localhost with a port': f'localhost:5000/nine11-tech/cirrus-auth{TAG}@{DIGEST}',
    'loopback address': f'127.0.0.1/nine11-tech/cirrus-auth{TAG}@{DIGEST}',
    'no host': f'nine11-tech/cirrus-auth:git-0123456789ab@{DIGEST}',
    'no host or organization': f'cirrus-auth:git-0123456789ab@{DIGEST}',
    'docker.io': f'docker.io/nine11-tech/cirrus-auth:git-0123456789ab@{DIGEST}',
    'docker.io library': f'docker.io/library/cirrus-auth{TAG}@{DIGEST}',
    'another organization': f'ghcr.io/someone-else/cirrus-auth:git-0123456789ab@{DIGEST}',
    'organization lookalike': f'ghcr.io/nine11-tech-mirror/cirrus-auth{TAG}@{DIGEST}',
    'nested path': f'ghcr.io/nine11-tech/forks/cirrus-auth{TAG}@{DIGEST}',
    'upper-case host': f'GHCR.IO/nine11-tech/cirrus-auth{TAG}@{DIGEST}',
    'mixed-case host': f'Ghcr.io/nine11-tech/cirrus-auth{TAG}@{DIGEST}',
    'upper-case organization': f'ghcr.io/Nine11-Tech/cirrus-auth{TAG}@{DIGEST}',
    'upper-case name': f'ghcr.io/nine11-tech/CIRRUS-AUTH{TAG}@{DIGEST}',
    'trailing slash': f'ghcr.io/nine11-tech/cirrus-auth/@{DIGEST}',
    'trailing slash before the tag': f'ghcr.io/nine11-tech/cirrus-auth/:git-0123456789ab@{DIGEST}',
    'double slash': f'ghcr.io/nine11-tech//cirrus-auth{TAG}@{DIGEST}',
    'host lookalike ghcr.io.evil': f'ghcr.io.evil/nine11-tech/cirrus-auth{TAG}@{DIGEST}',
    'host lookalike evil-ghcr.io': f'evil-ghcr.io/nine11-tech/cirrus-auth{TAG}@{DIGEST}',
    'host lookalike ghcr.io.': f'ghcr.io./nine11-tech/cirrus-auth{TAG}@{DIGEST}',
    'dot lookalike ghcr-io': f'ghcr-io/nine11-tech/cirrus-auth{TAG}@{DIGEST}',
    'host with a port': f'ghcr.io:443/nine11-tech/cirrus-auth@{DIGEST}',
    'user name before the host': f'user@ghcr.io/nine11-tech/cirrus-auth{TAG}@{DIGEST}',
    'leading space': f' ghcr.io/nine11-tech/cirrus-auth@{DIGEST}',
    'trailing newline': f'ghcr.io/nine11-tech/cirrus-auth@{DIGEST}\n',
    'no digest': 'ghcr.io/nine11-tech/cirrus-auth:git-0123456789ab',
    'short digest': 'ghcr.io/nine11-tech/cirrus-auth@sha256:' + '1' * 63,
    'upper-case digest': 'ghcr.io/nine11-tech/cirrus-auth@sha256:' + 'A' * 64,
    'other digest algorithm': 'ghcr.io/nine11-tech/cirrus-auth@sha512:' + '1' * 64,
}


class RuleTests(unittest.TestCase):
    def setUp(self):
        # Off by default: no opt-in in the environment for these tests.
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(registry.OPT_IN, None)

    def test_the_seven_release_images(self):
        self.assertEqual(registry.RELEASE_IMAGES, NAMES)

    def test_ghcr_release_images_pass_with_and_without_a_tag(self):
        for name in NAMES:
            for ref in (f'{GHCR}/cirrus-{name}@{DIGEST}', f'{GHCR}/cirrus-{name}:git-0123456789ab@{DIGEST}'):
                with self.subTest(ref=ref):
                    self.assertTrue(registry.is_release_image(ref))
                    self.assertEqual(registry.problems(ref), [])
                    self.assertEqual(registry.problems(ref, expected=name), [])

    def test_every_other_place_is_refused(self):
        for label, ref in REFUSED.items():
            with self.subTest(label):
                found = registry.problems(ref)
                self.assertEqual(len(found), 1, found)
                self.assertIn('must be ghcr.io/nine11-tech/cirrus-<name>', found[0])

    def test_every_release_image_is_refused_on_localhost(self):
        for name in NAMES:
            with self.subTest(name):
                self.assertTrue(registry.problems(f'{LOCAL}/cirrus-{name}:git-0123456789ab@{DIGEST}'))
                self.assertTrue(registry.problems(f'{LOCAL}/cirrus-{name}:git-0123456789ab@{DIGEST}', name))

    def test_expected_name_must_match(self):
        found = registry.problems(f'{GHCR}/cirrus-students@{DIGEST}', expected='auth')
        self.assertEqual(found, [f'release image "{GHCR}/cirrus-students@{DIGEST}" must be '
                                 f'{GHCR}/cirrus-auth[:tag]@sha256:<64 hex>'])

    def test_expected_name_checks_any_reference(self):
        # versions.toml's images.cirrus-auth may not point at an image of another name either.
        self.assertTrue(registry.problems(f'quay.io/nine11-tech/auth@{DIGEST}', expected='auth'))
        self.assertTrue(registry.problems(f'{GHCR}/cirrus-auth-v2@{DIGEST}', expected='auth'))

    def test_third_party_images_are_not_this_rules_concern(self):
        for ref in THIRD_PARTY:
            with self.subTest(ref):
                self.assertFalse(registry.is_release_image(ref))
                self.assertEqual(registry.problems(ref), [])


class OptInTests(unittest.TestCase):
    REF = f'{LOCAL}/cirrus-auth:git-0123456789ab@{DIGEST}'

    def test_off_by_default(self):
        with mock.patch.dict(os.environ, clear=True):
            self.assertEqual(registry.local_registry(), (None, []))
            self.assertTrue(registry.problems(self.REF))
        self.assertTrue(registry.problems(self.REF, environ={}))
        self.assertTrue(registry.problems(self.REF, environ={registry.OPT_IN: ''}))

    def test_opt_in_accepts_exactly_that_local_registry(self):
        env = {registry.OPT_IN: LOCAL}
        for name in NAMES:
            with self.subTest(name):
                self.assertEqual(registry.problems(f'{LOCAL}/cirrus-{name}:git-0123456789ab@{DIGEST}', name, env), [])
        self.assertEqual(registry.problems(f'{GHCR}/cirrus-auth@{DIGEST}', environ=env), [])
        for ref in (f'localhost/other/cirrus-auth@{DIGEST}', f'localhost:5000/nine11-tech/cirrus-auth@{DIGEST}',
                    f'quay.io/nine11-tech/cirrus-auth@{DIGEST}', f'{LOCAL}/cirrus-students@{DIGEST}'):
            with self.subTest(ref):
                found = registry.problems(ref, 'auth', env)
                self.assertTrue(found)
                self.assertIn(f'{GHCR}/cirrus-auth or {LOCAL}/cirrus-auth', found[0])

    def test_opt_in_with_a_port_and_loopback_addresses(self):
        for value in ('localhost:5000/nine11-tech', '127.0.0.1/nine11-tech', '127.0.0.1:5000/nine11-tech',
                      '[::1]/nine11-tech', '[::1]:5000/nine11-tech'):
            with self.subTest(value):
                env = {registry.OPT_IN: value}
                self.assertEqual(registry.local_registry(env), (value, []))
                self.assertEqual(registry.problems(f'{value}/cirrus-auth@{DIGEST}', 'auth', env), [])

    def test_opt_in_only_for_a_loopback_registry(self):
        for value in ('ghcr.io/someone-else', 'quay.io/nine11-tech', 'localhost.evil/nine11-tech',
                      'localhost', 'localhost/', 'localhost/Nine11-Tech', '10.0.0.5/nine11-tech',
                      '127.0.0.2/nine11-tech', 'http://localhost/nine11-tech', ' localhost/nine11-tech',
                      'localhost/nine11-tech\n', 'docker.io/nine11-tech'):
            with self.subTest(value):
                env = {registry.OPT_IN: value}
                registry_value, refused = registry.local_registry(env)
                self.assertIsNone(registry_value)
                self.assertTrue(refused)
                # A bad opt-in never lets a release image through, not even from ghcr.io.
                self.assertEqual(registry.problems(f'{GHCR}/cirrus-auth@{DIGEST}', 'auth', env), refused)
                self.assertTrue(registry.problems(f'{value.strip()}/cirrus-auth@{DIGEST}', 'auth', env))


def manifest_with(**entries):
    """A minimal valid versions.toml with the given [images.<key>] tables."""
    text = 'schema_version = 1\n'
    for key, entry in entries.items():
        text += f'[images.{key.replace("_", "-")}]\n' + ''.join(f'{k} = "{v}"\n' for k, v in entry.items())
    return tomllib.loads(text)


def pinned(target, current=None, status='candidate'):
    return {'current': current or target, 'target': target, 'evidence': '#61', 'owner': 'R5', 'status': status}


def unpinned(name, current='not built'):
    return {'current': current, 'target': 'TBD', 'evidence': 'S03-11', 'owner': 'R5', 'status': 'tbd',
            'placeholder': f'{GHCR}/cirrus-{name}:0.0.0-placeholder@sha256:' + '0' * 64}


class ManifestTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(registry.OPT_IN, None)

    def test_ghcr_pins_pass(self):
        manifest = manifest_with(**{f'cirrus_{n}': pinned(f'{GHCR}/cirrus-{n}:git-0123456789ab@{DIGEST}')
                                    for n in NAMES})
        self.assertEqual(pins.check_manifest(manifest), [])

    def test_localhost_pins_fail_for_each_release_image(self):
        manifest = manifest_with(**{f'cirrus_{n}': pinned(f'{LOCAL}/cirrus-{n}:git-0123456789ab@{DIGEST}')
                                    for n in NAMES})
        errors = pins.check_manifest(manifest)
        for name in NAMES:
            with self.subTest(name):
                # Both target and current are checked.
                self.assertEqual(sum(e.startswith(f'images.cirrus-{name}: release image') for e in errors), 2, errors)

    def test_each_refused_place_fails_as_a_target(self):
        for label, ref in REFUSED.items():
            if not pins.IMAGE_REF.match(ref):
                continue  # malformed: the existing name:tag@sha256 rule refuses it anyway
            with self.subTest(label):
                errors = pins.check_manifest(manifest_with(cirrus_auth=pinned(ref, f'{GHCR}/cirrus-auth:t@{DIGEST}')))
                self.assertEqual([e for e in errors if 'release image' in e],
                                 [f'images.cirrus-auth: release image "{ref}" must be {GHCR}/cirrus-auth'
                                  '[:tag]@sha256:<64 hex>'])

    def test_pinned_current_is_checked(self):
        manifest = manifest_with(cirrus_auth=pinned(f'{GHCR}/cirrus-auth:t@{DIGEST}',
                                                    current=f'{LOCAL}/cirrus-auth:t@{DIGEST}'))
        self.assertEqual(pins.check_manifest(manifest),
                         [f'images.cirrus-auth: release image "{LOCAL}/cirrus-auth:t@{DIGEST}" must be '
                          f'{GHCR}/cirrus-auth[:tag]@sha256:<64 hex>'])

    def test_entry_must_name_its_own_image(self):
        manifest = manifest_with(cirrus_auth=pinned(f'{GHCR}/cirrus-students:t@{DIGEST}'))
        self.assertTrue(any('must be ghcr.io/nine11-tech/cirrus-auth' in e for e in pins.check_manifest(manifest)))

    def test_release_image_under_another_key_is_checked(self):
        manifest = manifest_with(mirror=pinned(f'docker.io/nine11-tech/cirrus-auth:t@{DIGEST}'))
        self.assertTrue(any(e.startswith('images.mirror: release image') for e in pins.check_manifest(manifest)))

    def test_placeholders_and_unpinned_entries_are_unchanged(self):
        manifest = manifest_with(**{f'cirrus_{n}': unpinned(n) for n in NAMES})
        self.assertEqual(pins.check_manifest(manifest), [])
        built = unpinned('teacher-web', 'built locally from infrastructure/docker/teacher-web, not published')
        self.assertEqual(pins.check_manifest(manifest_with(cirrus_teacher_web=built)), [])
        # A bad placeholder is still refused only by the existing placeholder rule.
        bad = unpinned('auth')
        bad['placeholder'] = f'{LOCAL}/cirrus-auth:0.0.0-placeholder@sha256:' + '0' * 64
        self.assertEqual(pins.check_manifest(manifest_with(cirrus_auth=bad)), [])

    def test_third_party_images_are_unaffected(self):
        manifest = manifest_with(**{f'third_{i}': pinned(ref) for i, ref in enumerate(THIRD_PARTY)})
        self.assertEqual(pins.check_manifest(manifest), [])

    def test_real_manifest_passes_and_a_localhost_candidate_y_fails(self):
        text = (ROOT / pins.MANIFEST).read_text(encoding='utf-8')
        self.assertEqual(pins.check_manifest(tomllib.loads(text)), [])
        # The trial's simulated Y: the publish dry run's pins (--local-registry) committed as is.
        manifest = tomllib.loads(text)
        for index, name in enumerate(NAMES, 1):
            ref = f'{LOCAL}/cirrus-{name}{TAG}@sha256:' + str(index) * 64
            entry = manifest['images'][f'cirrus-{name}']
            entry.pop('placeholder', None)
            entry.update(current=ref, target=ref, status='candidate', evidence='#61')
        errors = pins.check_manifest(manifest)
        self.assertEqual({e.split(':', 1)[0] for e in errors}, {f'images.cirrus-{n}' for n in NAMES})
        with mock.patch.dict(os.environ, {registry.OPT_IN: LOCAL}):
            self.assertEqual(pins.check_manifest(manifest), [])


class PinsCommandTests(unittest.TestCase):
    """`make pins` itself: the opt-in is read from the environment, off unless set."""

    def run_pins(self, env):
        clean = {k: v for k, v in os.environ.items() if k != registry.OPT_IN}
        return subprocess.run([sys.executable, '-B', str(CHECKS / 'pins.py')], cwd=ROOT, capture_output=True,
                              text=True, check=False, env={**clean, **env}, timeout=120)

    def test_without_opt_in_no_note(self):
        result = self.run_pins({})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn('NOTE', result.stdout)

    def test_opt_in_is_announced(self):
        result = self.run_pins({registry.OPT_IN: LOCAL})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f'NOTE: {registry.OPT_IN}={LOCAL}', result.stdout)

    def test_bad_opt_in_fails(self):
        result = self.run_pins({registry.OPT_IN: 'quay.io/nine11-tech'})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('must be a loopback registry', result.stdout)


def deployment(*images):
    return [{'kind': 'Deployment', 'metadata': {'name': 'cirrus-auth'},
             'spec': {'template': {'spec': {'containers': [{'name': f'c{i}', 'image': ref}
                                                          for i, ref in enumerate(images)]}}}}]


class RenderReleaseTests(unittest.TestCase):
    """k8s_render.py --release, which release_values.py runs on the filled VALUES file."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(registry.OPT_IN, None)

    def check(self, ref, release=True, placeholders=frozenset()):
        third = THIRD_PARTY[0]
        return k8s.check_images(deployment(ref, third), {ref, third}, set(placeholders), release)

    def test_ghcr_release_image_passes(self):
        for name in NAMES:
            with self.subTest(name):
                self.assertEqual(self.check(f'{GHCR}/cirrus-{name}:git-0123456789ab@{DIGEST}'), [])

    def test_pinned_release_image_elsewhere_fails_the_release(self):
        for label, ref in REFUSED.items():
            if not k8s.IMAGE_REF.match(ref):
                continue  # malformed: refused by the existing name:tag@sha256 rule
            with self.subTest(label):
                self.assertEqual(self.check(ref),
                                 [f'cirrus-auth/c0: release image "{ref}" must be {GHCR}/cirrus-<name>'
                                  '[:tag]@sha256:<64 hex>'])

    def test_without_release_the_render_is_unchanged(self):
        self.assertEqual(self.check(f'{LOCAL}/cirrus-auth:git-0123456789ab@{DIGEST}', release=False), [])

    def test_placeholder_keeps_its_own_release_message(self):
        placeholder = f'{GHCR}/cirrus-auth:0.0.0-placeholder@sha256:' + '0' * 64
        self.assertEqual(self.check(placeholder, placeholders={placeholder}),
                         [f'cirrus-auth/c0: image "{placeholder}" is a placeholder; a release needs the built image'])

    def test_opt_in_lets_the_local_dry_run_render(self):
        ref = f'{LOCAL}/cirrus-auth:git-0123456789ab@{DIGEST}'
        self.assertTrue(self.check(ref))
        with mock.patch.dict(os.environ, {registry.OPT_IN: LOCAL}):
            self.assertEqual(self.check(ref), [])


if __name__ == '__main__':
    unittest.main()
