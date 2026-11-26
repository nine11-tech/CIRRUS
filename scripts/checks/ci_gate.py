"""S01-11: the CI quality gate. Python 3.12+, standard library plus Docker for the linters.

    python3 scripts/checks/ci_gate.py [--root PATH] [--only CHECK ...] [--json]

Checks, all run even when an earlier one fails:
  locks    every dependency manifest (pip, pyproject, npm, Go, Terraform providers) has a
           checked lockfile next to it: pinned entries with hashes
  lint     ruff (Python) and shellcheck (shell), from digest-pinned images in
           infrastructure/versions.toml, run with no network and a read-only mount
  secrets  the clean-clone audit over the working tree and the whole history, with
           reviewed false positives allowed by fingerprint only
  tests    python3 -m unittest discover -s tests; at least one test must execute

A check that cannot run (no Docker, no Git, no tests) fails; it is never skipped.
Exit 0 = all checks PASS, 1 = at least one FAIL, 2 = usage error.
"""
import argparse
import base64
import binascii
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_clean_clone  # noqa: E402
import pins  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CHECKS = ('locks', 'lint', 'secrets', 'tests')
ALLOWLIST = 'docs/security/secret-scan-allowlist.json'
ALLOWABLE = {'credential-assignment-review'}
FINGERPRINT = re.compile(r'[0-9a-f]{16}')
TIMEOUT = int(os.environ.get('CIRRUS_CI_CHECK_TIMEOUT', '900'))

# Lockfiles the gate can check, per ecosystem, in the same directory as the manifest. Other
# lock formats (uv, Poetry, pnpm, Yarn) are not accepted until the gate can validate them.
LOCKS = {
    'python': ('requirements*.lock', '*.lock.txt'),   # the patterns pins.py validates
    'node': ('package-lock.json', 'npm-shrinkwrap.json'),
    'go': ('go.sum',),
    'terraform': ('.terraform.lock.hcl',),
}
PIP_LINE = re.compile(r'^(?:-\S|[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[^\]]*\])?\s*(?:[<>=!~;@].*)?$)')
NODE_SECTIONS = ('dependencies', 'devDependencies', 'optionalDependencies', 'peerDependencies')
# A digest is only accepted with the exact size of its algorithm, so a truncated or hand-made
# value does not pass as a checked lock: npm integrity and Go/Terraform h1: are base64 of the
# digest; Terraform zh: is 64 lowercase hex digits (SHA-256).
DIGEST_BYTES = {'sha256': 32, 'sha384': 48, 'sha512': 64}
NODE_INTEGRITY = re.compile(r'^(sha256|sha384|sha512)-(\S+)$')
GO_SUM_LINE = re.compile(r'^\S+ \S+ h1:(\S+)$')
TF_ZH = re.compile(r'^zh:[0-9a-f]{64}$')
TF_DEFAULT_REGISTRY = 'registry.terraform.io'


def base64_digest(value, size):
    """True if value is padded base64 that decodes to exactly size bytes."""
    if not re.fullmatch(r'[A-Za-z0-9+/]+={0,2}', value) or len(value) % 4:
        return False
    try:
        return len(base64.b64decode(value, validate=True)) == size
    except binascii.Error:
        return False


def node_integrity(value):
    match = NODE_INTEGRITY.match(value)
    return bool(match) and base64_digest(match[2], DIGEST_BYTES[match[1]])


def terraform_hash(value):
    if value.startswith('h1:'):
        return base64_digest(value[3:], DIGEST_BYTES['sha256'])
    return bool(TF_ZH.match(value))


def git_files(root, *patterns):
    """Tracked and untracked, non-ignored files: what a clean clone plus the change contains."""
    result = subprocess.run(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard',
                             '--', *patterns], cwd=root, capture_output=True, check=False)
    if result.returncode:
        raise RuntimeError(f'git ls-files failed in {root}')
    return sorted({p for p in result.stdout.decode().split('\0') if p and (root / p).is_file()})


def strip_hcl_comments(text):
    text = re.sub(r'/\*.*?\*/', '', text, flags=re.S)
    return re.sub(r'(?m)(?:#|//).*$', '', text)


def hcl_blocks(text, header):
    """Yield (label, body) for each `header {...}` block, matching braces."""
    for match in re.finditer(header + r'\s*\{', text):
        depth, index = 1, match.end()
        while depth and index < len(text):
            depth += {'{': 1, '}': -1}.get(text[index], 0)
            index += 1
        yield match, text[match.end():index - 1]


def provider_address(source):
    source = source.lower()
    return source if source.count('/') >= 2 else f'{TF_DEFAULT_REGISTRY}/{source}'


def terraform_providers(text):
    """Provider addresses declared in required_providers blocks."""
    providers = set()
    for _, body in hcl_blocks(strip_hcl_comments(text), r'\brequired_providers'):
        for entry in re.finditer(r'(?m)^\s*([A-Za-z0-9_-]+)\s*=\s*(\{[^{}]*\}|"[^"]*")', body):
            name, value = entry.groups()
            source = re.search(r'\bsource\s*=\s*"([^"]+)"', value)
            providers.add(provider_address(source[1] if source else f'hashicorp/{name}'))
    return providers


def manifest_kind(root, rel):
    """Return the ecosystem whose lock this manifest needs, or None when it declares nothing."""
    path, name = root / rel, PurePosixPath(rel).name
    if re.fullmatch(r'requirements.*\.(?:in|txt)', name) and not name.endswith('.lock.txt'):
        lines = [line.split('#', 1)[0].strip() for line in path.read_text().splitlines()]
        lines = [line for line in lines if line]
        # A pip requirements file holds only requirement lines and options; any other text
        # (for example the project brief in docs/source/requirements.txt) is not one.
        return 'python' if lines and all(PIP_LINE.match(line) for line in lines) else None
    if name == 'pyproject.toml':
        data = tomllib.loads(path.read_text())
        project, poetry = data.get('project', {}), data.get('tool', {}).get('poetry', {})
        declared = [
            project.get('dependencies'),
            *project.get('optional-dependencies', {}).values(),
            *data.get('dependency-groups', {}).values(),
            {k: v for k, v in poetry.get('dependencies', {}).items() if k != 'python'},
            *(group.get('dependencies') for group in poetry.get('group', {}).values()),
        ]
        return 'python' if any(declared) else None
    if name == 'package.json':
        data = json.loads(path.read_text())
        return 'node' if any(data.get(section) for section in NODE_SECTIONS) else None
    if name == 'go.mod':
        return 'go' if re.search(r'^\s*require\b', path.read_text(), re.M) else None
    return None


def python_lock_problems(text):
    logical = re.sub(r'\\\n', ' ', text)
    entries = [line.split('#', 1)[0].strip() for line in logical.splitlines()]
    entries = [line for line in entries if line and not line.startswith('-')]
    # Each entry's pin and hash are checked by pins.check_python_locks below.
    return [] if entries else ['has no pinned, hashed entries']


def node_lock_problems(text):
    try:
        data = json.loads(text)
    except ValueError:
        return ['is not valid JSON']
    packages = data.get('packages') if isinstance(data, dict) else None
    if data.get('lockfileVersion') not in (2, 3) or not isinstance(packages, dict):
        return ['needs lockfileVersion 2 or 3 with a "packages" map']
    entries = {k: v for k, v in packages.items() if k and not v.get('link')}
    if not entries:
        return ['has no locked packages']
    return [f'"{k}" has no version or valid sha256/384/512 integrity' for k, v in sorted(entries.items())
            if not (v.get('version') and node_integrity(str(v.get('integrity', ''))))]


def go_lock_problems(text):
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return ['is empty']
    def valid(line):
        match = GO_SUM_LINE.match(line)
        return bool(match) and base64_digest(match[1], DIGEST_BYTES['sha256'])
    return [f'line {i} is not "module version h1:<SHA-256 in base64>"'
            for i, line in enumerate(lines, 1) if not valid(line)]


def terraform_lock_problems(text, wanted):
    locked, problems = {}, []
    for match, body in hcl_blocks(strip_hcl_comments(text), r'\bprovider\s+"([^"]+)"'):
        address = provider_address(match[1])
        version = re.search(r'\bversion\s*=\s*"([^"]+)"', body)
        hashes = re.search(r'\bhashes\s*=\s*\[(.*?)\]', body, re.S)
        values = re.findall(r'"([^"]*)"', hashes[1]) if hashes else []
        if not version or not values or not all(terraform_hash(v) for v in values):
            problems.append(f'provider {address} needs a version and h1:/zh: hashes')
        locked[address] = True
    if not locked:
        return ['has no provider selections']
    return problems + [f'does not lock required provider {address}' for address in sorted(wanted - set(locked))]


def check_locks(root):
    problems = []
    files = git_files(root)
    by_folder = {}
    for rel in files:
        by_folder.setdefault(str(PurePosixPath(rel).parent), []).append(PurePosixPath(rel).name)
    needs = []  # (manifest, kind, folder, extra)
    for rel in files:
        kind = manifest_kind(root, rel)
        if kind:
            needs.append((rel, kind, str(PurePosixPath(rel).parent), None))
    for folder, names in sorted(by_folder.items()):
        providers = set()
        for name in names:
            if name.endswith('.tf'):
                providers |= terraform_providers((root / folder / name).read_text())
        if providers:
            module = f'{folder}/*.tf' if folder != '.' else '*.tf'
            needs.append((module, 'terraform', folder, providers))
    for manifest, kind, folder, providers in needs:
        locks = [name for name in by_folder.get(folder, [])
                 if any(PurePosixPath(name).match(pattern) for pattern in LOCKS[kind])]
        if not locks:
            problems.append(f'{manifest}: no lockfile next to it (expected one of {", ".join(LOCKS[kind])})')
            continue
        for name in locks:
            rel = str(PurePosixPath(folder) / name) if folder != '.' else name
            text = (root / rel).read_text()
            found = {'python': python_lock_problems, 'node': node_lock_problems,
                     'go': go_lock_problems}.get(kind)
            found = found(text) if found else terraform_lock_problems(text, providers)
            problems += [f'{rel}: {problem}' for problem in found]
    problems += pins.check_python_locks(root, {})
    return list(dict.fromkeys(problems))


def tool_image(name):
    manifest = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text())
    return manifest['images'][name]['target']


def docker_run(root, image, mount, args):
    command = ['docker', 'run', '--rm', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
               '--security-opt', 'no-new-privileges', '-v', f'{root}:{mount}:ro', '-w', mount,
               image, *args]
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False,
                                timeout=TIMEOUT)
    except FileNotFoundError:
        return 127, 'docker is not installed'
    except subprocess.TimeoutExpired:
        return 124, f'timed out after {TIMEOUT} s'
    return result.returncode, (result.stdout + result.stderr).strip()


def check_lint(root):
    problems = []
    status, output = docker_run(root, tool_image('ruff'), '/src',
                                ['check', '--no-cache', '--output-format', 'concise', '.'])
    if status:
        problems.append(f'ruff (exit {status}):\n{output}')
    scripts = git_files(root, '*.sh')
    if scripts:
        status, output = docker_run(root, tool_image('shellcheck'), '/mnt',
                                    ['--format', 'gcc', *scripts])
        if status:
            problems.append(f'shellcheck (exit {status}):\n{output}')
    return problems


def load_allowlist(root):
    path = root / ALLOWLIST
    if not path.exists():
        return [], []
    entries, problems = json.loads(path.read_text()).get('entries', []), []
    for index, entry in enumerate(entries):
        if not (isinstance(entry, dict) and entry.get('path') and entry.get('reason')
                and FINGERPRINT.fullmatch(str(entry.get('fingerprint', '')))):
            problems.append(f'{ALLOWLIST} entry {index}: needs path, reason and a 16-hex fingerprint')
    return entries, problems


def check_secrets(root):
    entries, problems = load_allowlist(root)
    if problems:
        return problems
    allowed = {(e['path'], e['fingerprint']) for e in entries}
    used = set()
    try:
        result = audit_clean_clone.scan_repository(root, include_untracked=True)
    except audit_clean_clone.ScanError as error:
        return [f'secret scan incomplete: {error}']
    reported = set()
    for finding in result['findings']:
        keys = {(finding['path'], fp) for fp in finding.get('fingerprints', [])}
        if set(finding['categories']) <= ALLOWABLE and keys and keys <= allowed:
            used |= keys
            continue
        line = f'{finding["path"]}: {", ".join(finding["categories"])}'
        if finding.get('fingerprints'):
            unreviewed = sorted(fp for p, fp in keys - allowed)
            line += f' (fingerprints not in the allowlist: {", ".join(unreviewed)})'
        if (line, finding['scope']) not in reported:
            reported.add((line, finding['scope']))
            problems.append(f'{finding["scope"]} {line}')
    for path, fingerprint in sorted(allowed - used):
        problems.append(f'{ALLOWLIST}: entry {path} {fingerprint} matches nothing; remove it')
    return problems


# Runs discovery in the checked repository and reports how many tests really executed:
# unittest exits 0 when every test is skipped, for example by a SkipTest in setUpClass.
# Executed tests are counted directly: a test that was started and not skipped. Subtracting
# result.skipped from testsRun is wrong, because a SkipTest in setUpClass or setUpModule adds a
# skip without adding a run test.
TEST_RUNNER = """
import sys, unittest

class Counting(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.current, self.executed = None, 0

    def startTest(self, test):
        super().startTest(test)
        self.current, self.executed = test, self.executed + 1

    def stopTest(self, test):
        super().stopTest(test)
        self.current = None

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        if test is self.current:
            self.executed -= 1
            self.current = None

runner = unittest.TextTestRunner(resultclass=Counting)
program = unittest.main(module=None, argv=['unittest', 'discover', '-s', 'tests'], exit=False,
                        testRunner=runner)
result = program.result
print(f'CIRRUS-TESTS run={result.testsRun} skipped={len(result.skipped)} executed={result.executed}',
      file=sys.stderr)
sys.exit(0 if result.wasSuccessful() and result.executed > 0 else 1)
"""
TEST_SUMMARY = re.compile(r'CIRRUS-TESTS run=(\d+) skipped=(\d+) executed=(-?\d+)')


def check_tests(root):
    if not (root / 'tests').is_dir():
        return ['no tests directory']
    try:
        result = subprocess.run([sys.executable, '-c', TEST_RUNNER], cwd=root, capture_output=True,
                                text=True, check=False, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return [f'tests timed out after {TIMEOUT} s']
    summary = TEST_SUMMARY.search(result.stderr)
    if result.returncode == 0 and summary and int(summary[3]) > 0:
        return []
    if summary and int(summary[3]) <= 0:
        return [f'no test executed (ran {summary[1]}, skipped {summary[2]})']
    tail = '\n'.join(result.stderr.strip().splitlines()[-40:])
    return [f'unittest exit {result.returncode}:\n{tail}']


def run(root, checks):
    results = {}
    for name in checks:
        try:
            problems = globals()[f'check_{name}'](root)
        except (OSError, RuntimeError, ValueError, KeyError, tomllib.TOMLDecodeError) as error:
            problems = [f'could not run: {error}']
        results[name] = problems
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--root', type=Path, default=ROOT, help='repository to check (default: this one)')
    parser.add_argument('--only', nargs='+', choices=CHECKS, help='run only these checks')
    parser.add_argument('--json', action='store_true', help='print results as JSON')
    args = parser.parse_args(argv)
    root = args.root.resolve()
    results = run(root, args.only or CHECKS)
    if args.json:
        print(json.dumps({name: {'status': 'FAIL' if p else 'PASS', 'problems': p}
                          for name, p in results.items()}, indent=2))
    else:
        for name, problems in results.items():
            print(f'{"FAIL" if problems else "PASS"}: {name}')
            for problem in problems:
                print('  ' + problem.replace('\n', '\n    '))
        failed = [name for name, problems in results.items() if problems]
        print(f'gate: {"FAIL (" + ", ".join(failed) + ")" if failed else "PASS"}')
    return 1 if any(results.values()) else 0


if __name__ == '__main__':
    raise SystemExit(main())
