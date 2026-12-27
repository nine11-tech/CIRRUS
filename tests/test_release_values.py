"""S03-24 release values template, offline: the pending scan and the synthetic fill. The release
render of the filled template is release_values.py --self-test (Docker), run by make k8s-render.
"""
from pathlib import Path
import re
import sys
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/checks'))
import release_values  # noqa: E402

VALUES = ROOT / 'infrastructure/kubernetes/charts/cirrus/values.yaml'


def deployment_inputs():
    """{service: {env names}} whose chart default is "" (a deployment input)."""
    found, service = {}, None
    for line in VALUES.read_text(encoding='utf-8').splitlines():
        top = re.match(r'^  ([a-z][a-z-]*):\s*$', line)
        if top:
            service = top[1]
        empty = re.match(r'^      ([A-Z][A-Z0-9_]*): ""\s*$', line)
        if empty and service:
            found.setdefault(service, set()).add(empty[1])
    return found


class Template(unittest.TestCase):
    def setUp(self):
        self.text = release_values.TEMPLATE.read_text(encoding='utf-8')

    def test_pending_inputs_are_the_expected_ones(self):
        self.assertEqual({path for path, _ in release_values.pending(self.text)}, release_values.EXPECTED_PENDING)

    def test_every_pending_value_names_its_supplier(self):
        for path, what in release_values.pending(self.text):
            if 'placeholder' not in what:
                self.assertRegex(what, r'from @[A-Za-z0-9-]+$', path)

    def test_every_chart_deployment_input_is_in_the_template(self):
        template_env = {path for path, _ in release_values.pending(self.text)} | set(
            re.findall(r'^      ([A-Z][A-Z0-9_]*):', self.text, re.M))
        for service, names in deployment_inputs().items():
            for name in names:
                self.assertTrue(any(p.endswith(f'.{name}') for p in template_env) or name in template_env,
                                f'{service}: {name} is a deployment input missing from the template')

    def test_images_are_exactly_the_registered_placeholders(self):
        manifest = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text(encoding='utf-8'))
        placeholders = {e['placeholder'] for e in manifest['images'].values() if isinstance(e, dict) and 'placeholder' in e}
        images = set(re.findall(r'^\s+image:\s*(\S+)', self.text, re.M))
        self.assertTrue(images)
        self.assertLessEqual(images, placeholders)

    def test_no_real_value_is_committed(self):
        """IDs, URLs and IPs appear only as PENDING(...) text or the fixed factory names."""
        for line in self.text.splitlines():
            if line.lstrip().startswith('#') or ':' not in line:
                continue
            value = line.split(':', 1)[1].strip()
            self.assertNotRegex(value, r'\b[0-9a-f]{32}\b', line)
            self.assertNotRegex(value, r'\b\d{1,3}(\.\d{1,3}){3}\b', line)
            if value.startswith('"https://') or value.startswith('https://'):
                self.fail(f'a URL is committed: {line}')

    def test_synthetic_fill_leaves_nothing_pending(self):
        filled, refs = release_values.synthetic_fill(self.text)
        self.assertEqual(release_values.pending(filled), [])
        self.assertEqual(len(refs), 7)
        self.assertIn('floatingIp: "203.0.113.10"', filled)
        self.assertEqual(release_values.consistency(filled), [])

    def test_template_sets_no_setting_the_render_check_refuses(self):
        """FORBIDDEN_SETTINGS (#202, #205) are not values to fill: none is in the template."""
        import k8s_render
        for path, _ in release_values.scalars(self.text):
            parts = path.split('.')
            if len(parts) == 4 and parts[0] == 'services' and parts[2] == 'env':
                self.assertNotIn(('cirrus-' + parts[1], parts[3]), k8s_render.FORBIDDEN_SETTINGS, path)

    def test_no_url_for_the_gateway_is_asked_for(self):
        """#205 builds every gateway URL from gateway.floatingIp; a second copy would disagree."""
        names = {path.rsplit('.', 1)[-1] for path, _ in release_values.scalars(self.text)}
        for name in ('CIRRUS_ATTENDANCE_BASE_URL', 'CIRRUS_STUDENTS_BASE_URL', 'CIRRUS_RECOGNITION_BASE_URL',
                     'CIRRUS_ATTENDANCE_AUTH_FACTORY'):
            self.assertNotIn(name, names)

    def test_pending_scan(self):
        text = ('a:\n  b:\n    C: "PENDING(x; from @y)"\n  # D: "PENDING(comment)"\n'
                '  image: r/x:0.0.0-placeholder@sha256:' + '0' * 64 + '\n  e: fine\n')
        self.assertEqual(release_values.pending(text), [('a.b.C', 'x; from @y'),
                                                        ('a.image', 'placeholder image: the published digest')])

    def test_consistency(self):
        filled, _ = release_values.synthetic_fill(self.text)
        project = release_values.project_of(filled)

        def refused(old, new, reason):
            self.assertIn(old, filled)
            found = release_values.consistency(filled.replace(old, new, 1))
            self.assertTrue(any(reason in p for p in found), found)

        refused(f'CIRRUS_SWIFT_PROJECT_ID: "{project}"', 'CIRRUS_SWIFT_PROJECT_ID: "' + 'a' * 32 + '"',
                'must equal CIRRUS_ATTENDANCE_PROJECT_ID')
        refused(f'/v1/AUTH_{project}"', '/v1/AUTH_' + 'b' * 32 + '"', 'must end in /v1/AUTH_')
        refused('CIRRUS_SWIFT_CONTAINER: "cirrus-photos"', 'CIRRUS_SWIFT_CONTAINER: "other"',
                'services.recognition.env.CIRRUS_SWIFT_CONTAINER must equal')
        finalizer = filled.split('attendance-finalizer:', 1)[1].split('image: ', 1)[1].split('\n', 1)[0]
        refused('image: ' + finalizer + '\n  notifications', 'image: ' + finalizer[:-1] + '0\n  notifications',
                'attendance-finalizer.image must equal')

    def test_check_refuses_a_mismatch_before_rendering(self):
        filled, _ = release_values.synthetic_fill(self.text)
        project = release_values.project_of(filled)
        other = filled.replace(f'CIRRUS_SWIFT_PROJECT_ID: "{project}"', 'CIRRUS_SWIFT_PROJECT_ID: "' + 'c' * 32 + '"', 1)
        rendered = []
        original = release_values.render
        release_values.render = lambda text, release=True: rendered.append(text) or ('check', [])
        try:
            found = release_values.check(other)
            self.assertEqual(release_values.check(filled), [])
        finally:
            release_values.render = original
        self.assertTrue(found and all(p.startswith('consistency: ') for p in found), found)
        self.assertEqual(rendered, [filled], 'only the consistent copy reaches helm')

    def test_swap_refuses_a_missing_text(self):
        with self.assertRaises(AssertionError):
            release_values.swap('abc', 'x', 'y')


if __name__ == '__main__':
    unittest.main()
