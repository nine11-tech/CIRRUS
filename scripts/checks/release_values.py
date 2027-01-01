"""S03-24 (#61): check a release values file made from values-release.example.yaml.

    python3 -B scripts/checks/release_values.py [--values FILE] [--self-test]   (make release-values-check)

1. Pending inputs: every PENDING(...) value and every placeholder image (the all-zero
   "0.0.0-placeholder" digests of infrastructure/versions.toml) is listed with its key path, and
   the file fails. The template itself always fails here: that is its point.
2. With nothing pending, the chart is rendered with the file (the pinned helm of k8s_render.py,
   no network) and checked as a release: `k8s_render.py --release` rules, so every image must be
   pinned in versions.toml. The file may be anywhere (keep the filled copy outside the repository):
   its text reaches helm on stdin, never through the repository mount.
3. Before the render, values the services would refuse at start (consistency): Attendance's
   Swift project is its own project (services/attendance/runtime_factory.py attendance_config);
   each Swift storage URL is the account of its Swift project (infrastructure/swift/http_adapter.py);
   the Recognition worker's Swift values are Attendance's, since it reads the photos Attendance
   stores; and attendance-finalizer runs the attendance image (#205). Each Swift project ID is
   exactly 32 lowercase hex characters, the adapter's own project scope check. Students' and the
   Recognition API's project is Attendance's: Attendance reads rosters with a token for its own
   project, which Students refuses for any other (services/students/http.py authorize), and
   Attendance refuses the Recognition API's token for any other project
   (services/attendance/http.py). The four Keystone service project IDs (Auth, Students,
   Attendance, Recognition API) are the CIRRUS project too, 32 lowercase hex: one CIRRUS project
   for every service in DevStack (decision on #209, to confirm by @khalidfaqir; the services
   themselves only check services/auth/keystone.py _ID). Each service runs its own image: the versions.toml key of its
   image (cirrus-auth for Auth, ...) is the one EXPECTED_IMAGES gives it.

    python3 -B scripts/checks/release_values.py --pin-images   (make release-values-pin)

rewrites the template's placeholder images whose versions.toml entry has since been pinned (the
publish of #208 sets target and status "candidate" and removes the placeholder): each becomes
that entry's target, found by the versions.toml key (the image name's last path part). A
placeholder still listed as a "tbd" placeholder stays. Without this, scripts/checks/pins.py
refuses the template on candidate Y: its placeholders are no longer in versions.toml.

    python3 -B scripts/checks/release_values.py --y-diff <X> <Y>

checks the X-to-Y diff of candidate Y (decision 4 on #61): Y must descend from X, and change only
the three files the pin step writes (Y_PIN_FILES: infrastructure/versions.toml and the render
fixture, written by the #208 publish, and the template, written by --pin-images) and evidence or
runbook docs. Evidence is a file in an evidence format, .md, .json or .jsonl (what docs/evidence/
holds), under docs/evidence/, with no dot file or ".." in its path; a runbook doc is
docs/operations/*.md. Every file Y adds or changes must be a regular file (mode 100644): no
symlink, executable bit or submodule. Any other file it lists is refused, and Y is sent back.

--self-test (Docker) proves both halves on the committed template: it fails with exactly the
expected pending keys (images only while versions.toml still lists them as placeholders); filled
with synthetic real-looking values (random IDs, TEST-NET-3 floating IP, made-up digests added to
an in-memory copy of versions.toml only) it passes the release render; and filled but one value
left pending, one image left a placeholder, an image not in versions.toml, a CIRRUS image pinned
on localhost instead of ghcr.io/nine11-tech (scripts/checks/release_registry.py; it passes only
with that dry run's CIRRUS_LOCAL_RELEASE_REGISTRY opt-in), a Swift project other
than Attendance's, a project ID that is not lowercase hex, a Students project other than
Attendance's, the Students image for Auth, or one value emptied, it fails.
Exit 0 = PASS, 1 = FAIL.
"""
import argparse
import contextlib
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tomllib
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import k8s_render  # noqa: E402
import pins  # noqa: E402
import release_registry  # noqa: E402

TEMPLATE = ROOT / 'infrastructure/kubernetes/values-release.example.yaml'
CHART_VALUES = f'{k8s_render.CHART}/values.yaml'
PENDING = re.compile(r'PENDING\(([^)]*)\)')
PLACEHOLDER = re.compile(r'[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._+-]*placeholder[A-Za-z0-9._+-]*@sha256:0{64}')
KEY = re.compile(r'^(\s*)([A-Za-z0-9_.-]+):(.*)$')
SWIFT = ('CIRRUS_SWIFT_PROJECT_ID', 'CIRRUS_SWIFT_STORAGE_URL', 'CIRRUS_SWIFT_CONTAINER')
ATTENDANCE, RECOGNITION = 'services.attendance', 'services.recognition'
# Exactly the project scope check of infrastructure/swift/http_adapter.py (both providers):
# re.fullmatch(r"[a-f0-9]{32}", project_id). tests/test_release_values.py runs both on the same IDs.
SWIFT_PROJECT_ID = re.compile(r'[a-f0-9]{32}')
SERVICE_PROJECTS = tuple(f'services.{service}.env.CIRRUS_KEYSTONE_SERVICE_PROJECT_ID'
                         for service in ('auth', 'students', 'attendance', 'recognition-api'))
IMAGE_LINE = re.compile(r'^([ \t]*image:[ \t]*)(\S+)([ \t]*(?:#.*)?)$', re.M)
# The files candidate Y may change besides docs: what the #208 publish writes (its MANIFEST and
# FIXTURE) and what --pin-images writes (the template).
Y_PIN_FILES = (pins.MANIFEST, 'infrastructure/kubernetes/fixtures/values-fixture.yaml',
               str(TEMPLATE.relative_to(ROOT)))
# Evidence: the formats docs/evidence/ holds (review on #209: not any file below it). Each path
# part starts with a letter or digit, so no dot file and no "..".
Y_DOCS = re.compile(r'docs/evidence/(?:[A-Za-z0-9][A-Za-z0-9._-]*/)*[A-Za-z0-9][A-Za-z0-9._-]*\.(?:md|json|jsonl)'
                    r'|docs/operations/[^/]+\.md')
Y_MODES = ('100644', '000000')  # a regular file, or the file deleted
REVISION = re.compile(r'[A-Za-z0-9][A-Za-z0-9._/@{}^~-]*')


def scalars(text):
    """[(key path, raw value)] for every key line, comments skipped (the template's own layout)."""
    found, path = [], []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        match = KEY.match(line)
        if not match:
            continue
        depth = len(match[1]) // 2
        path = path[:depth] + [match[2]]
        found.append(('.'.join(path), match[3].split(' #', 1)[0].strip()))
    return found


def pending(text):
    """[(key path, what)] for every PENDING(...) value and placeholder image."""
    found = []
    for path, value in scalars(text):
        for what in PENDING.findall(value):
            found.append((path, what))
        if PLACEHOLDER.search(value):
            found.append((path, 'placeholder image: the published digest'))
    return found


def consistency(text):
    """Problems with values the services refuse at start, though each one alone renders."""
    values = {path: value.strip('"\'') for path, value in scalars(text) if value}
    env = lambda service, name: values.get(f'{service}.env.{name}')  # noqa: E731
    problems = []
    for service in (ATTENDANCE, RECOGNITION):
        project = env(service, 'CIRRUS_SWIFT_PROJECT_ID')
        if project is not None and not SWIFT_PROJECT_ID.fullmatch(project):
            problems.append(f'{service}.env.CIRRUS_SWIFT_PROJECT_ID must be exactly 32 lowercase hex characters: '
                            'the Swift adapter refuses any other project scope (infrastructure/swift/http_adapter.py)')
    if env(ATTENDANCE, 'CIRRUS_SWIFT_PROJECT_ID') != env(ATTENDANCE, 'CIRRUS_ATTENDANCE_PROJECT_ID'):
        problems.append(f'{ATTENDANCE}.env.CIRRUS_SWIFT_PROJECT_ID must equal CIRRUS_ATTENDANCE_PROJECT_ID: '
                        'Attendance refuses another Swift project (runtime_factory.py attendance_config)')
    for service in (ATTENDANCE, RECOGNITION):
        project, url = env(service, 'CIRRUS_SWIFT_PROJECT_ID'), env(service, 'CIRRUS_SWIFT_STORAGE_URL')
        if project and url and not urlsplit(url).path.rstrip('/').endswith('/v1/AUTH_' + project):
            problems.append(f'{service}.env.CIRRUS_SWIFT_STORAGE_URL must end in /v1/AUTH_<its CIRRUS_SWIFT_PROJECT_ID>: '
                            'the Swift adapter refuses another account (infrastructure/swift/http_adapter.py)')
    for name in SWIFT:
        if env(RECOGNITION, name) != env(ATTENDANCE, name):
            problems.append(f'{RECOGNITION}.env.{name} must equal {ATTENDANCE}.env.{name}: '
                            'the worker reads the photos Attendance stores')
    if values.get('services.attendance-finalizer.image') != values.get(f'{ATTENDANCE}.image'):
        problems.append('services.attendance-finalizer.image must equal services.attendance.image (#205)')
    project = env(ATTENDANCE, 'CIRRUS_ATTENDANCE_PROJECT_ID')
    for path, reason in (
            ('services.students.env.CIRRUS_STUDENTS_PROJECT_ID',
             'Students refuses Attendance\'s roster token for any other project (services/students/http.py authorize)'),
            ('services.recognition-api.env.CIRRUS_RECOGNITION_PROJECT_ID',
             'Attendance refuses the Recognition API\'s token for any other project (services/attendance/http.py)')):
        if path in values and values[path] != project:
            problems.append(f'{path} must equal {ATTENDANCE}.env.CIRRUS_ATTENDANCE_PROJECT_ID: {reason}')
    for path in SERVICE_PROJECTS:
        if path not in values:
            continue
        if not SWIFT_PROJECT_ID.fullmatch(values[path]):
            problems.append(f'{path} must be exactly 32 lowercase hex characters, a Keystone project ID')
        if values[path] != project:
            problems.append(f'{path} must equal {ATTENDANCE}.env.CIRRUS_ATTENDANCE_PROJECT_ID: one CIRRUS project '
                            'for every service (decision on #209, to confirm by @khalidfaqir)')
    for path, key in EXPECTED_IMAGES.items():
        if path in values and image_key(values[path]) != key:
            problems.append(f'{path} must be the {key} image, not {image_key(values[path])}')
    return problems


def render(text, release=True):
    """('helm'|'check', problems) for the chart rendered with this values text."""
    return k8s_render.render_and_check(ROOT, values=CHART_VALUES, override=text, release=release)


def check(text):
    left = pending(text)
    if left:
        return [f'{path}: still pending ({what})' for path, what in left]
    mismatched = consistency(text)
    if mismatched:
        return [f'consistency: {p}' for p in mismatched]
    stage, problems = render(text)
    return [f'{stage}: {p}' for p in problems]


def load_manifest(root=ROOT):
    return tomllib.loads((Path(root) / pins.MANIFEST).read_text(encoding='utf-8'))


def image_key(ref):
    """The versions.toml key of an image reference: its name's last path part (cirrus-auth)."""
    return ref.split('@', 1)[0].rsplit(':', 1)[0].rsplit('/', 1)[-1]


def pin_images(text, manifest):
    """(text, pinned count, problems): placeholders pinned since in versions.toml become their target."""
    images, problems, count = manifest.get('images', {}), [], 0

    def one(match):
        nonlocal count
        ref = match[2]
        if not PLACEHOLDER.fullmatch(ref):
            return match[0]
        key = image_key(ref)
        entry = images.get(key)
        if not isinstance(entry, dict):
            problems.append(f'{ref}: no [images.{key}] in {pins.MANIFEST}')
            return match[0]
        if entry.get('status') == 'tbd':
            if entry.get('placeholder') != ref:
                problems.append(f'{ref}: [images.{key}] is still "tbd" with another placeholder')
            return match[0]
        target = str(entry.get('target', ''))
        if (entry.get('status') not in ('candidate', 'approved') or 'placeholder' in entry
                or not pins.IMAGE_REF.match(target) or image_key(target) != key):
            problems.append(f'{ref}: [images.{key}] is neither a "tbd" placeholder nor a pinned digest')
            return match[0]
        count += 1
        return match[1] + target + match[3]

    return IMAGE_LINE.sub(one, text), count, problems


# --- self-test ----------------------------------------------------------------------------

EXPECTED_VALUES = {
    'services.auth.env.CIRRUS_KEYSTONE_SERVICE_PROJECT_ID',
    'services.students.env.CIRRUS_STUDENTS_PROJECT_ID',
    'services.students.env.CIRRUS_KEYSTONE_SERVICE_PROJECT_ID',
    'services.attendance.env.CIRRUS_ATTENDANCE_PROJECT_ID',
    'services.attendance.env.CIRRUS_SWIFT_PROJECT_ID', 'services.attendance.env.CIRRUS_SWIFT_STORAGE_URL',
    'services.attendance.env.CIRRUS_SWIFT_CONTAINER', 'services.attendance.env.CIRRUS_SWIFT_RETENTION_SECONDS',
    'services.attendance.env.CIRRUS_KEYSTONE_SERVICE_PROJECT_ID',
    'gateway.floatingIp',
    'services.recognition.env.CIRRUS_SWIFT_PROJECT_ID', 'services.recognition.env.CIRRUS_SWIFT_STORAGE_URL',
    'services.recognition.env.CIRRUS_SWIFT_CONTAINER',
    'services.recognition-api.env.CIRRUS_RECOGNITION_PROJECT_ID',
    'services.recognition-api.env.CIRRUS_KEYSTONE_SERVICE_PROJECT_ID',
}
# Image key path -> its versions.toml key: pending while that entry is still a "tbd" placeholder.
EXPECTED_IMAGES = {
    'services.auth.image': 'cirrus-auth', 'services.students.image': 'cirrus-students',
    'services.attendance.image': 'cirrus-attendance', 'services.attendance-finalizer.image': 'cirrus-attendance',
    'services.notifications.image': 'cirrus-notifications', 'services.recognition.image': 'cirrus-recognition',
    'services.recognition-api.image': 'cirrus-recognition', 'services.teacher-web.image': 'cirrus-teacher-web',
    'migrations.image': 'cirrus-migrations',
}


def expected_pending(manifest):
    images = manifest.get('images', {})
    return EXPECTED_VALUES | {path for path, key in EXPECTED_IMAGES.items()
                              if images.get(key, {}).get('status') == 'tbd'}


def synthetic_fill(text):
    """(filled text, synthetic image refs): real-looking made-up values for every pending input."""
    cirrus = secrets.token_hex(16)
    values = {
        'CIRRUS project ID': cirrus,
        'Swift storage URL': f'https://swift.fixture.invalid/v1/AUTH_{cirrus}',
        'Swift container for photos': 'cirrus-photos', 'photo retention in seconds': '86400',
        'floating IP': '203.0.113.10',
    }

    def value(match):
        what = match[1]
        return next(v for k, v in values.items() if what.startswith(k))

    filled = re.sub(r'"PENDING\(([^)]*)\)"', lambda m: f'"{value(m)}"', text)
    images = {}

    def image(match):
        name = match[0].split(':', 1)[0]
        images.setdefault(name, f'{name}:0.1.0-synthetic@sha256:{secrets.token_hex(32)}')
        return images[name]

    return PLACEHOLDER.sub(image, filled), set(images.values())


def with_synthetic_images(refs):
    """Patch k8s_render so the synthetic digests count as pinned (in memory only)."""
    original = k8s_render.load_manifest

    def load(root):
        manifest = original(root)
        for index, ref in enumerate(sorted(refs)):
            manifest['images'][f'synthetic-release-{index}'] = {'target': ref, 'status': 'candidate'}
        return manifest

    k8s_render.load_manifest = load
    return lambda: setattr(k8s_render, 'load_manifest', original)


def project_of(text):
    """The CIRRUS project ID a filled template gives Attendance."""
    return dict(scalars(text))[f'{ATTENDANCE}.env.CIRRUS_ATTENDANCE_PROJECT_ID'].strip('"')


def swap(text, old, new):
    """text with the first old replaced; old must be there, so a bad copy is never the original."""
    if old not in text:
        raise AssertionError(f'self-test: {old!r} is not in the filled template')
    return text.replace(old, new, 1)


LOCAL_DRY_RUN = 'localhost/nine11-tech'


@contextlib.contextmanager
def mock_environ(name, value):
    """os.environ[name] = value inside the block only."""
    before = os.environ.get(name)
    os.environ[name] = value
    try:
        yield
    finally:
        if before is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = before


def self_test():
    problems = []
    template = TEMPLATE.read_text(encoding='utf-8')
    left = {path for path, _ in pending(template)}
    expected = expected_pending(load_manifest())
    if left != expected:
        problems.append(f'the template\'s pending inputs differ: missing {sorted(expected - left)}, '
                        f'unexpected {sorted(left - expected)}')
    unnamed = [path for path, what in pending(template) if 'placeholder' not in what and 'from @' not in what]
    if unnamed:
        problems.append(f'pending values without a supplier: {unnamed}')
    print(f'  template: {len(left)} pending inputs, each refused', flush=True)
    filled, refs = synthetic_fill(template)
    restore = with_synthetic_images(refs)
    try:
        found = check(filled)
        print(f'  synthetic fill: {"refused" if found else "passes the release render"}', flush=True)
        if found:
            problems.append('the synthetically filled template fails: ' + '; '.join(found)[:2000])
        one_left = swap(filled, '"86400"', '"PENDING(photo retention in seconds; from @nine11-tech)"')
        found = check(one_left)
        if not any('CIRRUS_SWIFT_RETENTION_SECONDS: still pending' in p for p in found):
            problems.append(f'one value left pending was not refused: {found}')
        else:
            print('  one value left pending: refused', flush=True)
        # The auth image as filled: synthetic before the publish, the pinned digest after it.
        auth = dict(scalars(filled))['services.auth.image'].strip('"\'')
        one_image = swap(filled, auth, auth.split('@', 1)[0].rsplit(':', 1)[0] + ':0.0.0-placeholder@sha256:' + '0' * 64)
        found = check(one_image)
        if not any('services.auth.image: still pending' in p for p in found):
            problems.append(f'one placeholder image left was not refused: {found}')
        else:
            print('  one placeholder image left: refused', flush=True)
        unpinned = swap(filled, auth, auth.rsplit(':', 1)[0] + ':' + secrets.token_hex(32))
        found = check(unpinned)
        if not any('is not listed in' in p for p in found):
            problems.append(f'an image not pinned in versions.toml was not refused: {found}')
        else:
            print('  an image not in versions.toml: refused', flush=True)
        # A CIRRUS image pinned somewhere other than ghcr.io/nine11-tech (release_registry.py):
        # refused, unless the local dry run's opt-in names exactly that loopback registry.
        local_ref = auth.replace(release_registry.RELEASE_REGISTRY + '/', LOCAL_DRY_RUN + '/', 1)
        # Every synthetic pin plus the local one: the patch replaces the synthetic keys it adds.
        restore_local = with_synthetic_images(refs | {local_ref})
        try:
            local = swap(filled, auth, local_ref)
            found = check(local)
            if not any('release image' in p and local_ref in p for p in found):
                problems.append(f'a release image outside ghcr.io/nine11-tech was not refused: {found}')
            else:
                print('  a release image on localhost: refused', flush=True)
            with mock_environ(release_registry.OPT_IN, LOCAL_DRY_RUN):
                found = check(local)
            if found:
                problems.append(f'the local dry run opt-in did not accept its registry: {found}')
            else:
                print(f'  the same with {release_registry.OPT_IN}={LOCAL_DRY_RUN}: passes', flush=True)
        finally:
            restore_local()
        other = swap(filled, f'CIRRUS_SWIFT_PROJECT_ID: "{project_of(filled)}"',
                     f'CIRRUS_SWIFT_PROJECT_ID: "{secrets.token_hex(16)}"')
        found = check(other)
        if not any('CIRRUS_SWIFT_PROJECT_ID must equal CIRRUS_ATTENDANCE_PROJECT_ID' in p for p in found):
            problems.append(f'a Swift project other than the Attendance project was not refused: {found}')
        else:
            print('  a Swift project other than Attendance\'s: refused', flush=True)
        # Every copy of the CIRRUS project ID, so only the adapter's hex rule can refuse it.
        project = project_of(filled)
        upper = swap(filled, project, 'A' + project[1:]).replace(project, 'A' + project[1:])
        found = check(upper)
        if not any('must be exactly 32 lowercase hex characters' in p for p in found):
            problems.append(f'a project ID that is not lowercase hex was not refused: {found}')
        else:
            print('  a project ID that is not lowercase hex: refused', flush=True)
        students = swap(filled, f'CIRRUS_STUDENTS_PROJECT_ID: "{project}"', 'CIRRUS_STUDENTS_PROJECT_ID: "not-a-project"')
        found = check(students)
        if not any('CIRRUS_STUDENTS_PROJECT_ID must equal' in p for p in found):
            problems.append(f'a Students project other than Attendance\'s was not refused: {found}')
        else:
            print('  a Students project other than Attendance\'s: refused', flush=True)
        values = dict(scalars(filled))
        wrong_image = swap(filled, auth, values['services.students.image'].strip('"\''))
        found = check(wrong_image)
        if not any('services.auth.image must be the cirrus-auth image' in p for p in found):
            problems.append(f'the Students image for Auth was not refused: {found}')
        else:
            print('  the Students image for Auth: refused', flush=True)
        # Both copies, so the consistency rule holds and the chart's own check must refuse it.
        empty = filled
        for _ in (ATTENDANCE, RECOGNITION):
            empty = swap(empty, 'CIRRUS_SWIFT_CONTAINER: "cirrus-photos"', 'CIRRUS_SWIFT_CONTAINER: ""')
        found = check(empty)
        if not any('CIRRUS_SWIFT_CONTAINER is a deployment input' in p for p in found):
            problems.append(f'an emptied value was not refused: {found}')
        else:
            print('  an emptied value: refused', flush=True)
    finally:
        restore()
    return problems


def y_unrelated(paths):
    """The paths of an X-to-Y diff that candidate Y may not change."""
    return [path for path in paths if path not in Y_PIN_FILES and not Y_DOCS.fullmatch(path)]


def y_diff(x, y, root=ROOT):
    """(changed paths, problems) of the X-to-Y diff in the clone at root."""
    for revision in (x, y):
        if not REVISION.fullmatch(revision):
            return [], [f'{revision!r} is not a commit name']
    git = ['git', '-C', str(root)]
    for revision in (x, y):
        if subprocess.run([*git, 'rev-parse', '--verify', '--quiet', f'{revision}^{{commit}}'],
                          capture_output=True).returncode:
            return [], [f'{revision} is not a commit in {root}']
    if subprocess.run([*git, 'merge-base', '--is-ancestor', x, y], capture_output=True).returncode:
        return [], [f'{y} does not descend from {x}: Y must be X plus the pin change']
    out = subprocess.run([*git, 'diff', '--no-renames', '--raw', '-z', '--no-abbrev', x, y, '--'],
                         capture_output=True, check=True).stdout
    fields = out.decode('utf-8', 'surrogateescape').split('\0')
    # --raw -z: ":<old mode> <new mode> <old sha> <new sha> <status>" NUL "<path>" NUL, per file.
    changes = [(fields[i].split()[1], fields[i + 1]) for i in range(0, len(fields) - 1, 2)]
    paths = [path for _, path in changes]
    problems = [f'{path}: not a pin file or evidence/runbook doc; Y may not change it'
                for path in y_unrelated(paths)]
    problems += [f'{path}: mode {mode}, not a regular file (100644); Y may change only regular files'
                 for mode, path in changes if mode not in Y_MODES]
    return paths, problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--values', type=Path, default=TEMPLATE, help='the release values file (default: the template)')
    parser.add_argument('--self-test', action='store_true')
    parser.add_argument('--pin-images', action='store_true',
                        help='rewrite the file\'s placeholder images that versions.toml now pins')
    parser.add_argument('--y-diff', nargs=2, metavar=('X', 'Y'),
                        help='check that candidate Y changes only the pin files and docs since X')
    args = parser.parse_args(argv)
    if args.y_diff:
        paths, problems = y_diff(*args.y_diff)
        if problems:
            print('FAIL: candidate Y is refused:\n  ' + '\n  '.join(problems), file=sys.stderr)
            return 1
        print(f'PASS: {args.y_diff[1]} changes {len(paths)} files since {args.y_diff[0]}, '
              'only pin files and evidence/runbook docs')
        return 0
    if args.pin_images:
        text, count, problems = pin_images(args.values.read_text(encoding='utf-8'), load_manifest())
        if problems:
            print(f'FAIL: {args.values} unchanged:\n  ' + '\n  '.join(problems), file=sys.stderr)
            return 1
        args.values.write_text(text, encoding='utf-8')
        print(f'PASS: pinned {count} images in {args.values}; '
              f'{len(PLACEHOLDER.findall(text))} placeholders left (still "tbd" in {pins.MANIFEST})')
        return 0
    if args.self_test:
        problems = self_test()
        print('\n'.join(problems) if problems else 'PASS: the template refuses every pending input and, filled, '
              'passes the release render')
        return 1 if problems else 0
    try:
        text = args.values.read_text(encoding='utf-8')
    except (OSError, UnicodeError) as error:
        print(f'FAIL: {args.values}: {error}', file=sys.stderr)
        return 1
    problems = check(text)
    if problems:
        print(f'FAIL: {args.values} is not ready for the release:\n  ' + '\n  '.join(problems), file=sys.stderr)
        return 1
    print(f'PASS: {args.values}: nothing pending; the chart renders and passes k8s_render.py --release')
    return 0


if __name__ == '__main__':
    sys.exit(main())
