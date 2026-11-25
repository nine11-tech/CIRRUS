"""S01-11: the CI quality gate. Python 3.12+, standard library plus Docker for the linters.

    python3 scripts/checks/ci_gate.py [--root PATH] [--only CHECK ...] [--json]

Checks, all run even when an earlier one fails:
  locks    every dependency manifest has a lockfile next to it; Python locks pin exact
           versions with hashes
  lint     ruff (Python) and shellcheck (shell), from digest-pinned images in
           infrastructure/versions.toml, run with no network and a read-only mount
  secrets  the clean-clone audit over the working tree and the whole history, with
           reviewed false positives allowed by fingerprint only
  tests    python3 -m unittest discover -s tests

A check that cannot run (no Docker, no Git, no tests) fails; it is never skipped.
Exit 0 = all checks PASS, 1 = at least one FAIL, 2 = usage error.
"""
import argparse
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

# Dependency manifest -> lockfiles that satisfy it (same directory).
PYTHON_LOCKS = ('requirements*.lock', 'uv.lock', 'poetry.lock', 'pylock*.toml')
NODE_LOCKS = ('package-lock.json', 'npm-shrinkwrap.json', 'pnpm-lock.yaml', 'yarn.lock')
PIP_LINE = re.compile(r'^(?:-\S|[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[^\]]*\])?\s*(?:[<>=!~;@].*)?$)')
NODE_SECTIONS = ('dependencies', 'devDependencies', 'optionalDependencies', 'peerDependencies')


def git_files(root, *patterns):
    """Tracked and untracked, non-ignored files: what a clean clone plus the change contains."""
    result = subprocess.run(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard',
                             '--', *patterns], cwd=root, capture_output=True, check=False)
    if result.returncode:
        raise RuntimeError(f'git ls-files failed in {root}')
    return sorted({p for p in result.stdout.decode().split('\0') if p and (root / p).is_file()})


def needs_lock(root, rel):
    """Return the lock patterns a manifest needs, or () when it declares no dependencies."""
    path, name = root / rel, PurePosixPath(rel).name
    if re.fullmatch(r'requirements.*\.(?:in|txt)', name):
        lines = [line.split('#', 1)[0].strip() for line in path.read_text().splitlines()]
        lines = [line for line in lines if line]
        # A pip requirements file holds only requirement lines and options; any other text
        # (for example the project brief in docs/source/requirements.txt) is not one.
        is_pip = lines and all(PIP_LINE.match(line) for line in lines)
        return PYTHON_LOCKS if is_pip else ()
    if name == 'pyproject.toml':
        data = tomllib.loads(path.read_text())
        declared = data.get('project', {}).get('dependencies') or \
            data.get('tool', {}).get('poetry', {}).get('dependencies')
        return PYTHON_LOCKS if declared else ()
    if name == 'package.json':
        data = json.loads(path.read_text())
        return NODE_LOCKS if any(data.get(section) for section in NODE_SECTIONS) else ()
    if name == 'go.mod':
        return ('go.sum',) if re.search(r'^\s*require\b', path.read_text(), re.M) else ()
    return ()


def check_locks(root):
    problems = []
    files = git_files(root)
    present = {(str(PurePosixPath(f).parent), PurePosixPath(f).name) for f in files}
    for rel in files:
        wanted = needs_lock(root, rel)
        folder = str(PurePosixPath(rel).parent)
        if wanted and not any(PurePosixPath(name).match(pattern) for d, name in present
                              if d == folder for pattern in wanted):
            problems.append(f'{rel}: no lockfile next to it (expected one of {", ".join(wanted)})')
    problems += pins.check_python_locks(root, {})
    return problems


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


def check_tests(root):
    if not (root / 'tests').is_dir():
        return ['no tests directory']
    try:
        result = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests'],
                                cwd=root, capture_output=True, text=True, check=False,
                                timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return [f'tests timed out after {TIMEOUT} s']
    if result.returncode:
        # Exit 5 means no tests ran, which is a failure too.
        tail = '\n'.join(result.stderr.strip().splitlines()[-40:])
        return [f'unittest exit {result.returncode}:\n{tail}']
    return []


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
