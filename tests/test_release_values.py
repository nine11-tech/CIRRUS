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
        self.assertIn('https://203.0.113.10/api/v1/attendance', filled)

    def test_pending_scan(self):
        text = ('a:\n  b:\n    C: "PENDING(x; from @y)"\n  # D: "PENDING(comment)"\n'
                '  image: r/x:0.0.0-placeholder@sha256:' + '0' * 64 + '\n  e: fine\n')
        self.assertEqual(release_values.pending(text), [('a.b.C', 'x; from @y'),
                                                        ('a.image', 'placeholder image: the published digest')])

    def test_swap_refuses_a_missing_text(self):
        with self.assertRaises(AssertionError):
            release_values.swap('abc', 'x', 'y')


if __name__ == '__main__':
    unittest.main()
