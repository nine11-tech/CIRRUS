"""S03-24 release values template, offline: the pending scan and the synthetic fill. The release
render of the filled template is release_values.py --self-test (Docker), run by make k8s-render.
"""
import ast
import contextlib
import copy
import io
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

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
        self.assertEqual({path for path, _ in release_values.pending(self.text)},
                         release_values.expected_pending(release_values.load_manifest()))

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

    def test_images_are_registered_placeholders_or_pins(self):
        manifest = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text(encoding='utf-8'))
        known = {e.get('placeholder', e['target']) for e in manifest['images'].values() if isinstance(e, dict)}
        images = set(re.findall(r'^\s+image:\s*(\S+)', self.text, re.M))
        self.assertTrue(images)
        self.assertLessEqual(images, known)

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
        self.assertEqual(len(refs), len({release_values.image_key(r) for r in release_values.PLACEHOLDER.findall(self.text)}))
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
        other = finalizer[:-1] + ('1' if finalizer.endswith('0') else '0')  # always a different digest
        refused('image: ' + finalizer + '\n  notifications', 'image: ' + other + '\n  notifications',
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

    def test_swift_project_id_must_be_32_lowercase_hex(self):
        filled, _ = release_values.synthetic_fill(self.text)
        project = release_values.project_of(filled)
        self.assertEqual(release_values.consistency(filled), [])
        uuid = f'{project[:8]}-{project[8:12]}-{project[12:16]}-{project[16:20]}-{project[20:]}'
        for bad in ('A' + project[1:], project.upper(), project[:31], project + 'a', 'g' + project[1:], uuid,
                    project[:16] + ' ' + project[17:]):
            with self.subTest(bad=bad):
                # Every copy, so the equal-project and storage-URL rules still hold: only the hex rule refuses.
                found = release_values.consistency(filled.replace(project, bad))
                self.assertTrue(any('must be exactly 32 lowercase hex characters' in p for p in found), found)

    def test_recognition_swift_project_id_is_checked_too(self):
        filled, _ = release_values.synthetic_fill(self.text)
        project = release_values.project_of(filled)
        head, recognition = filled.split('\n  recognition:\n', 1)
        self.assertIn(project, recognition)
        found = release_values.consistency(head + '\n  recognition:\n' + recognition.replace(project, project.upper()))
        self.assertTrue(any(p.startswith('services.recognition.env.CIRRUS_SWIFT_PROJECT_ID must be exactly 32')
                            for p in found), found)
        self.assertFalse(any(p.startswith('services.attendance.env.CIRRUS_SWIFT_PROJECT_ID must be exactly')
                             for p in found), found)

    def test_students_and_recognition_api_use_the_attendance_project(self):
        filled, _ = release_values.synthetic_fill(self.text)
        project = release_values.project_of(filled)
        for name in ('CIRRUS_STUDENTS_PROJECT_ID', 'CIRRUS_RECOGNITION_PROJECT_ID'):
            self.assertIn(f'{name}: "{project}"', filled)
            for bad in ('a' * 32, 'not-a-project', project.upper()):
                with self.subTest(name=name, bad=bad):
                    found = release_values.consistency(filled.replace(f'{name}: "{project}"', f'{name}: "{bad}"'))
                    self.assertTrue(any(f'.{name} must equal services.attendance.env.CIRRUS_ATTENDANCE_PROJECT_ID'
                                        in p for p in found), found)

    def test_each_keystone_service_project_is_the_cirrus_project(self):
        """Decision on #209: all four are the CIRRUS project (Attendance's), 32 lowercase hex."""
        filled, _ = release_values.synthetic_fill(self.text)
        project = release_values.project_of(filled)
        self.assertEqual(release_values.consistency(filled), [])
        self.assertEqual(len(release_values.SERVICE_PROJECTS), 4)
        for path in release_values.SERVICE_PROJECTS:
            self.assertEqual(dict(release_values.scalars(filled))[path], f'"{project}"', path)
            service = path.split('.')[1]
            head, rest = filled.split(f'\n  {service}:\n', 1)
            line = f'CIRRUS_KEYSTONE_SERVICE_PROJECT_ID: "{project}"'
            self.assertIn(line, rest)
            for bad, reasons in (('a' * 32 if project != 'a' * 32 else 'b' * 32, ('must equal',)),
                                 ('service', ('32 lowercase hex', 'must equal')),
                                 (project.upper(), ('32 lowercase hex', 'must equal')),
                                 (project[:31], ('32 lowercase hex', 'must equal')),
                                 (project + '0', ('32 lowercase hex', 'must equal')),
                                 ('01234567-89ab-cdef-0123-456789abcdef', ('32 lowercase hex', 'must equal'))):
                with self.subTest(path=path, bad=bad):
                    changed = head + f'\n  {service}:\n' + rest.replace(line, f'CIRRUS_KEYSTONE_SERVICE_PROJECT_ID: "{bad}"', 1)
                    found = release_values.consistency(changed)
                    mine = [p for p in found if p.startswith(path + ' ')]
                    for reason in reasons:
                        self.assertTrue(any(reason in p for p in mine), found)
                    self.assertFalse([p for p in found if not p.startswith(path + ' ')], found)

    def test_each_service_runs_its_own_image(self):
        filled, _ = release_values.synthetic_fill(self.text)
        values = dict(release_values.scalars(filled))
        self.assertEqual(release_values.consistency(filled), [])
        auth, students = values['services.auth.image'], values['services.students.image']
        found = release_values.consistency(filled.replace(auth, students, 1))
        self.assertIn('services.auth.image must be the cirrus-auth image, not cirrus-students', found)
        teacher = values['services.teacher-web.image']
        found = release_values.consistency(filled.replace(teacher, auth, 1))
        self.assertIn('services.teacher-web.image must be the cirrus-teacher-web image, not cirrus-auth', found)

    def test_swap_refuses_a_missing_text(self):
        with self.assertRaises(AssertionError):
            release_values.swap('abc', 'x', 'y')


def accepted_by_adapter(project_id):
    """Whether infrastructure/swift/http_adapter.py's Keystone provider accepts this project scope."""
    from infrastructure.swift.http_adapter import KeystoneApplicationCredentialProvider
    credential = {'auth_type': 'v3applicationcredential', 'auth_url': 'https://keystone.fixture.invalid/v3',
                  'application_credential_id': 'synthetic-id', 'application_credential_' + 'secret': 'synthetic'}
    try:
        KeystoneApplicationCredentialProvider(
            credential, storage_url=f'https://swift.fixture.invalid/v1/AUTH_{project_id}',
            project_id=project_id, expected_role='member')
    except ValueError as error:
        if str(error) != 'invalid Swift project scope':
            raise
        return False
    return True


class SwiftProjectIdMatchesTheAdapter(unittest.TestCase):
    """release_values.SWIFT_PROJECT_ID accepts exactly what the Swift adapter accepts."""

    CASES = {
        '0123456789abcdef0123456789abcdef': True,
        'a' * 32: True,
        '0123456789ABCDEF0123456789ABCDEF': False,
        'A' + 'a' * 31: False,
        'a' * 31: False,
        'a' * 33: False,
        'g' * 32: False,
        '01234567-89ab-cdef-0123-456789abcdef': False,
        '0123456789abcdef0123456789abcde\n': False,
        '': False,
    }

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT))

    def test_the_adapter_and_the_check_agree(self):
        for value, accepted in self.CASES.items():
            with self.subTest(value=value):
                self.assertEqual(accepted_by_adapter(value), accepted)
                self.assertEqual(bool(release_values.SWIFT_PROJECT_ID.fullmatch(value)), accepted)


PUBLISHED = ('cirrus-auth', 'cirrus-students', 'cirrus-attendance', 'cirrus-notifications', 'cirrus-recognition')


RELEASE_KEYS = sorted(set(release_values.EXPECTED_IMAGES.values()))


def placeholder(key):
    return f'ghcr.io/nine11-tech/{key}:0.0.0-placeholder@sha256:' + '0' * 64


def unpublished_manifest(text):
    """versions.toml text with every release image back at "tbd" with its placeholder (as #208's
    tests do), so these tests start from the same state on dev and on candidate Y."""
    for key in RELEASE_KEYS:
        start = text.index(f'[images.{key}]\n')
        end = text.find('\n[', start + 1)
        end = len(text) if end < 0 else end + 1
        body = re.sub(r'^placeholder = .*\n', '', text[start:end], flags=re.M)
        body = re.sub(r'^current = .*$', 'current = "not published"', body, count=1, flags=re.M)
        body = re.sub(r'^target = .*$', f'target = "TBD"\nplaceholder = "{placeholder(key)}"', body, count=1, flags=re.M)
        body = re.sub(r'^status = .*$', 'status = "tbd"', body, count=1, flags=re.M)
        text = text[:start] + body + text[end:]
    return text


def unpublished_images(text):
    """A values file with every release image back at its placeholder."""
    for key in RELEASE_KEYS:
        text = re.sub(rf'(image:[ \t]*)\S*/{re.escape(key)}:\S+@sha256:[0-9a-f]{{64}}', rf'\g<1>{placeholder(key)}', text)
    return text


def publish(manifest_text, fixture_text, keys):
    """What #208's publish leaves (publish_service_images.py pin_files): each key's current and target
    a made-up pinned digest, status "candidate", placeholder line removed, and the render fixture's
    placeholders replaced."""
    manifest = tomllib.loads(manifest_text)
    for key in keys:
        reference = f'ghcr.io/nine11-tech/{key}:0.1.0-y@sha256:' + secrets.token_hex(32)
        fixture_text = fixture_text.replace(manifest['images'][key]['placeholder'], reference)
        start = manifest_text.index(f'[images.{key}]\n')
        end = manifest_text.find('\n[', start + 1)
        end = len(manifest_text) if end < 0 else end + 1
        body = manifest_text[start:end]
        for field, value in (('current', reference), ('target', reference), ('status', 'candidate')):
            body = re.sub(rf'^{field} = .*$', f'{field} = "{value}"', body, count=1, flags=re.M)
        body = re.sub(r'^placeholder = .*\n', '', body, flags=re.M)
        manifest_text = manifest_text[:start] + body + manifest_text[end:]
    return manifest_text, fixture_text


class AfterThePublish(unittest.TestCase):
    """Candidate Y: pins.py over the kit files once versions.toml is pinned (bug from the #58 rehearsal)."""

    FIXTURE = 'infrastructure/kubernetes/fixtures/values-fixture.yaml'

    def setUp(self):
        import pins
        self.pins = pins
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        shutil.copytree(ROOT / 'infrastructure/kubernetes', self.root / 'infrastructure/kubernetes')
        # Start unpublished whatever this checkout is: on candidate Y the real files are pinned.
        (self.root / 'infrastructure/versions.toml').write_text(
            unpublished_manifest((ROOT / 'infrastructure/versions.toml').read_text(encoding='utf-8')), encoding='utf-8')
        self.template = self.root / 'infrastructure/kubernetes/values-release.example.yaml'
        for path in (self.template, self.root / self.FIXTURE):
            path.write_text(unpublished_images(path.read_text(encoding='utf-8')), encoding='utf-8')

    def publish(self, keys):
        manifest, fixture = (self.root / 'infrastructure/versions.toml'), (self.root / self.FIXTURE)
        manifest_text, fixture_text = publish(manifest.read_text(encoding='utf-8'),
                                              fixture.read_text(encoding='utf-8'), keys)
        manifest.write_text(manifest_text, encoding='utf-8')
        fixture.write_text(fixture_text, encoding='utf-8')
        return tomllib.loads(manifest_text)

    def pins_problems(self, manifest):
        return self.pins.check_manifest(manifest) + self.pins.check_images(self.root, manifest)

    def test_the_unpublished_copy_is_the_dev_state(self):
        manifest = release_values.load_manifest(self.root)
        for key in RELEASE_KEYS:
            self.assertEqual((manifest['images'][key]['status'], manifest['images'][key]['placeholder']),
                             ('tbd', placeholder(key)))
        text = self.template.read_text(encoding='utf-8')
        self.assertEqual({path for path, _ in release_values.pending(text)}, release_values.expected_pending(manifest))
        self.assertEqual(len(release_values.PLACEHOLDER.findall(text)), len(release_values.EXPECTED_IMAGES))

    def test_before_the_publish_the_kit_files_pass_pins(self):
        manifest = release_values.load_manifest(self.root)
        self.assertEqual(self.pins_problems(manifest), [])
        text, count, problems = release_values.pin_images(self.template.read_text(encoding='utf-8'), manifest)
        self.assertEqual((count, problems), (0, []))
        self.assertEqual(text, self.template.read_text(encoding='utf-8'))

    def test_without_the_pin_step_pins_refuses_the_template(self):
        found = self.pins_problems(self.publish(PUBLISHED))
        self.assertTrue(found)
        self.assertTrue(all(p.startswith('infrastructure/kubernetes/values-release.example.yaml: image')
                            and 'is not listed in' in p for p in found), found)

    def pin(self, manifest):
        text, count, problems = release_values.pin_images(self.template.read_text(encoding='utf-8'), manifest)
        self.assertEqual(problems, [])
        self.template.write_text(text, encoding='utf-8')
        return text, count

    def test_the_five_service_images_published(self):
        manifest = self.publish(PUBLISHED)
        text, count = self.pin(manifest)
        self.assertEqual(count, 7, 'auth, students, attendance, finalizer, notifications, recognition, read API')
        self.assertEqual(self.pins_problems(manifest), [])
        self.assertEqual({path for path, _ in release_values.pending(text)}, release_values.expected_pending(manifest))
        self.assertEqual({release_values.image_key(r) for r in release_values.PLACEHOLDER.findall(text)},
                         {'cirrus-teacher-web', 'cirrus-migrations'})
        for path, key in release_values.EXPECTED_IMAGES.items():
            if key in PUBLISHED:
                self.assertEqual(dict(release_values.scalars(text))[path], manifest['images'][key]['target'], path)
        self.assertEqual(self.pin(manifest), (text, 0), 'a second run changes nothing')

    def test_every_image_published(self):
        manifest = self.publish(PUBLISHED + ('cirrus-teacher-web', 'cirrus-migrations'))
        text, count = self.pin(manifest)
        self.assertEqual(count, 9)
        self.assertEqual(self.pins_problems(manifest), [])
        self.assertEqual(release_values.PLACEHOLDER.findall(text), [])
        self.assertEqual({path for path, _ in release_values.pending(text)}, release_values.EXPECTED_VALUES)
        filled, refs = release_values.synthetic_fill(text)
        self.assertEqual(refs, set())
        self.assertEqual(release_values.consistency(filled), [])

    def test_pin_refuses_what_it_cannot_match(self):
        text = self.template.read_text(encoding='utf-8')
        manifest = self.publish(PUBLISHED)
        for name, change in (
                ('entry removed', lambda m: m['images'].pop('cirrus-auth')),
                ('another image name', lambda m: m['images']['cirrus-auth'].update(
                    target=m['images']['cirrus-students']['target'])),
                ('target not a digest', lambda m: m['images']['cirrus-auth'].update(
                    target='ghcr.io/nine11-tech/cirrus-auth:0.1.0-y')),
                ('another tbd placeholder', lambda m: m['images']['cirrus-auth'].update(
                    status='tbd', placeholder='ghcr.io/nine11-tech/cirrus-auth:1.0.0-placeholder@sha256:' + '0' * 64))):
            with self.subTest(name):
                broken = copy.deepcopy(manifest)
                change(broken)
                pinned, _, problems = release_values.pin_images(text, broken)
                self.assertTrue(any('cirrus-auth' in p for p in problems), problems)
                self.assertNotIn('cirrus-auth:0.1.0-y', pinned.split('students:', 1)[0])

    def test_the_command_writes_the_file(self):
        manifest = self.publish(PUBLISHED)
        values = self.root / 'copy.yaml'
        shutil.copy(self.template, values)
        original = release_values.load_manifest
        release_values.load_manifest = lambda root=None: manifest
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(release_values.main(['--pin-images', '--values', str(values)]), 0)
        finally:
            release_values.load_manifest = original
        self.assertIn('pinned 7 images', out.getvalue())
        self.assertNotIn('cirrus-auth:0.0.0-placeholder', values.read_text(encoding='utf-8'))


@unittest.skipUnless(shutil.which('git'), 'git is not installed')
class YDiff(unittest.TestCase):
    """Decision 4 on #61: Y is X plus the pin files and docs; review finding on #209 (wrong fixture path)."""

    UNRELATED = 'services/students/students/http.py'

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.root), '-c', 'user.name=synthetic',
                               '-c', 'user.email=synthetic@example.invalid', '-c', 'commit.gpgsign=false', *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message):
        self.git('add', '-A')
        self.git('commit', '-q', '--allow-empty', '-m', message)
        return self.git('rev-parse', 'HEAD')

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.git('init', '-q', '-b', 'x')
        # X: the real pin files as dev has them (unpublished), and one source file.
        for rel in release_values.Y_PIN_FILES:
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            text = (ROOT / rel).read_text(encoding='utf-8')
            text = unpublished_manifest(text) if rel == 'infrastructure/versions.toml' else unpublished_images(text)
            (self.root / rel).write_text(text, encoding='utf-8')
        (self.root / self.UNRELATED).parent.mkdir(parents=True)
        (self.root / self.UNRELATED).write_text('"""synthetic"""\n', encoding='utf-8')
        self.x = self.commit('X')

    def y_from_the_pin_step(self):
        """What the #208 publish and release-values-pin write on Y, through this repository's own tools."""
        manifest = self.root / 'infrastructure/versions.toml'
        fixture = self.root / AfterThePublish.FIXTURE
        template = self.root / 'infrastructure/kubernetes/values-release.example.yaml'
        manifest_text, fixture_text = publish(manifest.read_text(encoding='utf-8'),
                                              fixture.read_text(encoding='utf-8'), PUBLISHED)
        manifest.write_text(manifest_text, encoding='utf-8')
        fixture.write_text(fixture_text, encoding='utf-8')
        text, count, problems = release_values.pin_images(template.read_text(encoding='utf-8'),
                                                          tomllib.loads(manifest_text))
        self.assertEqual((count, problems), (7, []))
        template.write_text(text, encoding='utf-8')

    def test_the_allowed_files_are_the_pin_paths(self):
        self.assertEqual(release_values.Y_PIN_FILES, (
            'infrastructure/versions.toml', 'infrastructure/kubernetes/fixtures/values-fixture.yaml',
            'infrastructure/kubernetes/values-release.example.yaml'))
        self.assertIn(AfterThePublish.FIXTURE, release_values.Y_PIN_FILES)
        for rel in release_values.Y_PIN_FILES:
            self.assertTrue((ROOT / rel).is_file(), rel)
        publisher = ROOT / 'scripts/build/publish_service_images.py'  # #208, on dev since 29c17ee
        tree = ast.parse(publisher.read_text(encoding='utf-8'))
        found = {node.targets[0].id: node.value.value for node in tree.body
                 if isinstance(node, ast.Assign) and len(node.targets) == 1
                 and getattr(node.targets[0], 'id', None) in ('MANIFEST', 'FIXTURE', 'RELEASE_VALUES')}
        self.assertEqual(found['RELEASE_VALUES'], 'scripts/checks/release_values.py')
        self.assertEqual({found['MANIFEST'], found['FIXTURE'], str(release_values.TEMPLATE.relative_to(ROOT))},
                         set(release_values.Y_PIN_FILES))

    def test_the_publishers_own_pin_step_passes_the_y_check(self):
        """#208's pin_files on the five services, then release_values --pin-images, as one Y: the files
        the publisher really writes are exactly the allowed pin files."""
        sys.path.insert(0, str(ROOT / 'scripts/build'))
        try:
            import publish_service_images as publisher
        finally:
            sys.path.remove(str(ROOT / 'scripts/build'))
        pinned = {service: f'ghcr.io/nine11-tech/cirrus-{service}:0.1.0-y@sha256:' + secrets.token_hex(32)
                  for service in publisher.SERVICES}
        with contextlib.redirect_stdout(io.StringIO()):
            publisher.pin_files(self.root, pinned)
        template = self.root / 'infrastructure/kubernetes/values-release.example.yaml'
        text, count, problems = release_values.pin_images(template.read_text(encoding='utf-8'),
                                                          release_values.load_manifest(self.root))
        self.assertEqual((count, problems), (7, []))
        template.write_text(text, encoding='utf-8')
        paths, problems = release_values.y_diff(self.x, self.commit('Y from the publisher'), self.root)
        self.assertEqual(problems, [])
        self.assertEqual(sorted(paths), sorted(release_values.Y_PIN_FILES))
        self.assertEqual(sorted(paths), sorted((publisher.MANIFEST, publisher.FIXTURE,
                                                str(release_values.TEMPLATE.relative_to(ROOT)))))

    def test_the_docs_name_the_real_fixture(self):
        for doc in ('docs/operations/checkpoint2-deploy.md', 'infrastructure/kubernetes/values-release.example.yaml'):
            text = (ROOT / doc).read_text(encoding='utf-8')
            with self.subTest(doc=doc):
                self.assertNotIn('charts/cirrus/values-fixture.yaml', text)
                self.assertIn('infrastructure/kubernetes/fixtures/values-fixture.yaml', text)
                self.assertIn('--y-diff', text)

    def test_y_from_the_pin_step_and_docs_passes(self):
        self.y_from_the_pin_step()
        for rel in ('docs/operations/checkpoint2-deploy.md', 'docs/evidence/sprint-3/S03-24-y.json'):
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text('synthetic\n', encoding='utf-8')
        y = self.commit('Y')
        paths, problems = release_values.y_diff(self.x, y, self.root)
        self.assertEqual(problems, [])
        self.assertEqual(set(paths), {*release_values.Y_PIN_FILES, 'docs/operations/checkpoint2-deploy.md',
                                      'docs/evidence/sprint-3/S03-24-y.json'})

    def test_an_unrelated_change_is_refused(self):
        for rel in (self.UNRELATED, 'infrastructure/kubernetes/charts/cirrus/values-fixture.yaml',
                    'infrastructure/kubernetes/charts/cirrus/values.yaml', 'docs/architecture/notes.md',
                    'docs/operations/sub/notes.md', 'docs/operations/run.md.sh', 'Makefile'):
            with self.subTest(rel=rel):
                self.git('checkout', '-q', '-B', 'y', self.x)
                self.y_from_the_pin_step()
                (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
                with open(self.root / rel, 'a', encoding='utf-8') as file:
                    file.write('# changed\n')
                y = self.commit('Y with an unrelated change')
                paths, problems = release_values.y_diff(self.x, y, self.root)
                self.assertEqual(problems, [f'{rel}: not a pin file or evidence/runbook doc; Y may not change it'])
                self.assertIn(rel, paths)

    def test_a_deleted_or_renamed_source_file_is_refused(self):
        (self.root / 'docs/operations').mkdir(parents=True)
        self.git('mv', self.UNRELATED, 'docs/operations/moved.md')
        y = self.commit('Y renames a source file into docs')
        _, problems = release_values.y_diff(self.x, y, self.root)
        self.assertEqual(problems, [f'{self.UNRELATED}: not a pin file or evidence/runbook doc; Y may not change it'])

    def y_adds(self, rel, text='synthetic\n'):
        self.git('checkout', '-q', '-B', 'y', self.x)
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_text(text, encoding='utf-8')
        return release_values.y_diff(self.x, self.commit(f'Y adds {rel}'), self.root)

    def test_evidence_is_only_the_evidence_formats(self):
        # Review on #209 (@khalidfaqir): any file below docs/evidence/ used to pass, code included.
        self.assertEqual(release_values.y_unrelated(['docs/evidence/new-runtime.py']), ['docs/evidence/new-runtime.py'])
        for rel in ('docs/evidence/new-runtime.py', 'docs/evidence/sprint-3/run.sh',
                    'docs/evidence/sprint-3/S03-24/deep/tool.py', 'docs/evidence/sprint-3/report.MD',
                    'docs/evidence/sprint-3/report.Json', 'docs/evidence/sprint-3/report.md.py',
                    'docs/evidence/sprint-3/report.jsonl.sh', 'docs/evidence/sprint-3/report',
                    'docs/evidence/sprint-3/report.yaml', 'docs/evidence/.hidden.md',
                    'docs/evidence/sprint-3/.x.json', 'docs/evidence/report.md/x.py'):
            with self.subTest(rel=rel):
                paths, problems = self.y_adds(rel)
                self.assertEqual(paths, [rel])
                self.assertEqual(problems, [f'{rel}: not a pin file or evidence/runbook doc; Y may not change it'])
        for rel in ('docs/evidence/../services/x.md', 'docs/evidence/sprint-3/../../../Makefile.md',
                    'docs/evidence/sprint-3/./x.md', 'docs/evidence/sprint-3//x.md', 'docs/evidence/x.md/',
                    'docs/evidence/-x.md', 'docs/evidence/x .md', 'docs/evidence/.git/config.json'):
            with self.subTest(rel=rel):
                self.assertEqual(release_values.y_unrelated([rel]), [rel])

    def test_evidence_in_the_evidence_formats_passes(self):
        for rel in ('docs/evidence/sprint-3/S03-24-y.md', 'docs/evidence/sprint-3/S03-24-y.json',
                    'docs/evidence/sprint-3/S03-24-y.jsonl', 'docs/evidence/sprint-4/S04-18/run_1.v2.jsonl',
                    'docs/evidence/README.md'):
            with self.subTest(rel=rel):
                self.assertEqual(self.y_adds(rel), ([rel], []))

    def test_only_regular_files(self):
        cases = {
            'symlink': lambda: os.symlink('S03-24-y.md', self.root / 'docs/evidence/sprint-3/link.md'),
            'executable evidence': lambda: (self.root / 'docs/evidence/sprint-3/S03-24-y.md').chmod(0o755),
            'executable pin file': lambda: (self.root / 'infrastructure/versions.toml').chmod(0o755),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.git('checkout', '-q', '-B', 'y', self.x)
                (self.root / 'docs/evidence/sprint-3').mkdir(parents=True, exist_ok=True)
                (self.root / 'docs/evidence/sprint-3/S03-24-y.md').write_text('synthetic\n', encoding='utf-8')
                change()
                paths, problems = release_values.y_diff(self.x, self.commit(name), self.root)
                self.assertEqual(len(problems), 1, problems)
                self.assertRegex(problems[0], r': mode 1(20000|00755), not a regular file \(100644\)')
        self.git('checkout', '-q', '-B', 'y', self.x)
        (self.root / 'infrastructure/versions.toml').unlink()
        self.assertEqual(release_values.y_diff(self.x, self.commit('a deletion'), self.root)[1], [],
                         'a deleted file has mode 000000')

    def test_y_must_descend_from_x(self):
        self.git('checkout', '-q', '--orphan', 'other')
        other = self.commit('not from X')
        for x, y, reason in ((self.x, other, 'does not descend from'), ('-p', other, 'is not a commit name'),
                             (self.x, 'f' * 40, 'is not a commit in'), (self.x, 'x..y', 'is not a commit in')):
            with self.subTest(x=x, y=y):
                paths, problems = release_values.y_diff(x, y, self.root)
                self.assertEqual(paths, [])
                self.assertEqual(len(problems), 1)
                self.assertIn(reason, problems[0])

    def test_the_command(self):
        self.y_from_the_pin_step()
        good = self.commit('Y')
        (self.root / self.UNRELATED).write_text('"""changed"""\n', encoding='utf-8')
        bad = self.commit('Y with source')
        for y, status, text in ((good, 0, 'PASS:'), (bad, 1, f'{self.UNRELATED}: not a pin file')):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                    mock.patch.object(release_values, 'y_diff',
                                      lambda x, y, root=self.root, real=release_values.y_diff: real(x, y, root)):
                self.assertEqual(release_values.main(['--y-diff', self.x, y]), status)
            self.assertIn(text, out.getvalue() + err.getvalue())


if __name__ == '__main__':
    unittest.main()
