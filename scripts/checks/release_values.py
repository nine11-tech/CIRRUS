"""S03-24 (#61): check a release values file made from values-release.example.yaml.

    python3 -B scripts/checks/release_values.py [--values FILE] [--self-test]   (make release-values-check)

1. Pending inputs: every PENDING(...) value and every placeholder image (the all-zero
   "0.0.0-placeholder" digests of infrastructure/versions.toml) is listed with its key path, and
   the file fails. The template itself always fails here: that is its point.
2. With nothing pending, the chart is rendered with the file (the pinned helm of k8s_render.py,
   no network) and checked as a release: `k8s_render.py --release` rules, so every image must be
   pinned in versions.toml. The file may be anywhere (keep the filled copy outside the repository):
   its text reaches helm on stdin, never through the repository mount.

--self-test (Docker) proves both halves on the committed template: it fails with exactly the
expected pending keys; filled with synthetic real-looking values (random IDs, TEST-NET-3
floating IP, made-up digests added to an in-memory copy of versions.toml only) it passes the
release render; and filled but one value left pending, or one image left a placeholder, it fails.
Exit 0 = PASS, 1 = FAIL.
"""
import argparse
from pathlib import Path
import re
import secrets
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import k8s_render  # noqa: E402

TEMPLATE = ROOT / 'infrastructure/kubernetes/values-release.example.yaml'
CHART_VALUES = f'{k8s_render.CHART}/values.yaml'
PENDING = re.compile(r'PENDING\(([^)]*)\)')
PLACEHOLDER = re.compile(r'[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._+-]*placeholder[A-Za-z0-9._+-]*@sha256:0{64}')
KEY = re.compile(r'^(\s*)([A-Za-z0-9_.-]+):(.*)$')


def pending(text):
    """[(key path, what)] for every PENDING(...) value and placeholder image."""
    found, path = [], []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        match = KEY.match(line)
        if not match:
            continue
        depth = len(match[1]) // 2
        path = path[:depth] + [match[2]]
        value = match[3].split(' #', 1)[0]
        for what in PENDING.findall(value):
            found.append(('.'.join(path), what))
        if PLACEHOLDER.search(value):
            found.append(('.'.join(path), 'placeholder image: the published digest'))
    return found


def render(text, release=True):
    """('helm'|'check', problems) for the chart rendered with this values text."""
    return k8s_render.render_and_check(ROOT, values=CHART_VALUES, override=text, release=release)


def check(text):
    left = pending(text)
    if left:
        return [f'{path}: still pending ({what})' for path, what in left]
    stage, problems = render(text)
    return [f'{stage}: {p}' for p in problems]


# --- self-test ----------------------------------------------------------------------------

EXPECTED_PENDING = {
    'services.auth.image', 'services.auth.env.CIRRUS_KEYSTONE_SERVICE_PROJECT_ID',
    'services.students.image', 'services.students.env.CIRRUS_STUDENTS_PROJECT_ID',
    'services.students.env.CIRRUS_KEYSTONE_SERVICE_PROJECT_ID',
    'services.attendance.image', 'services.attendance.env.CIRRUS_ATTENDANCE_PROJECT_ID',
    'services.attendance.env.CIRRUS_SWIFT_PROJECT_ID', 'services.attendance.env.CIRRUS_SWIFT_STORAGE_URL',
    'services.attendance.env.CIRRUS_SWIFT_CONTAINER', 'services.attendance.env.CIRRUS_SWIFT_RETENTION_SECONDS',
    'services.attendance.env.CIRRUS_KEYSTONE_SERVICE_PROJECT_ID',
    'services.notifications.image',
    'services.recognition.image', 'services.recognition.env.CIRRUS_RECOGNITION_SIMILARITY_THRESHOLD',
    'services.recognition.env.CIRRUS_SWIFT_PROJECT_ID', 'services.recognition.env.CIRRUS_SWIFT_STORAGE_URL',
    'services.recognition.env.CIRRUS_SWIFT_CONTAINER',
    'services.recognition-api.image', 'services.recognition-api.env.CIRRUS_RECOGNITION_PROJECT_ID',
    'services.recognition-api.env.CIRRUS_ATTENDANCE_BASE_URL',
    'services.recognition-api.env.CIRRUS_KEYSTONE_SERVICE_PROJECT_ID',
    'services.teacher-web.image', 'migrations.image',
}


def synthetic_fill(text):
    """(filled text, synthetic image refs): real-looking made-up values for every pending input."""
    cirrus, service, swift = (secrets.token_hex(16) for _ in range(3))
    values = {
        'CIRRUS project ID': cirrus, 'Keystone service project ID': service, 'Swift project ID': swift,
        'Swift storage URL': f'https://swift.fixture.invalid/v1/AUTH_{swift}',
        'Swift container for photos': 'cirrus-photos', 'photo retention in seconds': '86400',
        'similarity threshold': '0.42', 'https://<floating IP>': 'https://203.0.113.10/api/v1/attendance',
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


def swap(text, old, new):
    """text with the first old replaced; old must be there, so a bad copy is never the original."""
    if old not in text:
        raise AssertionError(f'self-test: {old!r} is not in the filled template')
    return text.replace(old, new, 1)


def self_test():
    problems = []
    template = TEMPLATE.read_text(encoding='utf-8')
    left = {path for path, _ in pending(template)}
    if left != EXPECTED_PENDING:
        problems.append(f'the template\'s pending inputs differ: missing {sorted(EXPECTED_PENDING - left)}, '
                        f'unexpected {sorted(left - EXPECTED_PENDING)}')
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
        one_left = swap(filled, '"0.42"', '"PENDING(similarity threshold; from @nine11-tech)"')
        found = check(one_left)
        if not any('CIRRUS_RECOGNITION_SIMILARITY_THRESHOLD: still pending' in p for p in found):
            problems.append(f'one value left pending was not refused: {found}')
        else:
            print('  one value left pending: refused', flush=True)
        auth = next(r for r in refs if '/cirrus-auth:' in r)
        one_image = swap(filled, auth, k8s_render.load_manifest(ROOT)['images']['cirrus-auth']['placeholder'])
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
        empty = swap(filled, 'CIRRUS_SWIFT_CONTAINER: "cirrus-photos"', 'CIRRUS_SWIFT_CONTAINER: ""')
        found = check(empty)
        if not any('CIRRUS_SWIFT_CONTAINER is a deployment input' in p for p in found):
            problems.append(f'an emptied value was not refused: {found}')
        else:
            print('  an emptied value: refused', flush=True)
    finally:
        restore()
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--values', type=Path, default=TEMPLATE, help='the release values file (default: the template)')
    parser.add_argument('--self-test', action='store_true')
    args = parser.parse_args(argv)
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
