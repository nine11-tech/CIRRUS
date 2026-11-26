"""S01-11: run the CI gate on the passing fixture and on every invalid case.

    python3 scripts/checks/ci_fixtures.py

Each run copies tests/fixtures/ci/passing/ into a fresh temporary Git repository, applies
one case from tests/fixtures/ci/cases.json, runs scripts/checks/ci_gate.py on it and
compares the failed checks with the case's expect_fail. The passing fixture must pass
every check. Exit 0 only if every expectation holds.
"""
import json
import os
from pathlib import Path
import secrets
import shutil
import string
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / 'tests/fixtures/ci'
GATE = ROOT / 'scripts/checks/ci_gate.py'
# Fixed identity and dates: the fixture repositories never depend on the user's Git setup.
GIT_ENV = {'GIT_AUTHOR_NAME': 'CIRRUS fixture', 'GIT_AUTHOR_EMAIL': 'fixture@example.invalid',
           'GIT_COMMITTER_NAME': 'CIRRUS fixture', 'GIT_COMMITTER_EMAIL': 'fixture@example.invalid',
           'GIT_AUTHOR_DATE': '2026-01-01T00:00:00Z', 'GIT_COMMITTER_DATE': '2026-01-01T00:00:00Z',
           'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}


def fake_token():
    """A random string with the shape of a GitHub token; it is not a credential."""
    return 'ghp_' + ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36))


def git(repo, *args):
    subprocess.run(['git', *args], cwd=repo, env={**os.environ, **GIT_ENV}, check=True,
                   capture_output=True)


def build(repo, case):
    shutil.copytree(FIXTURES / 'passing', repo, ignore=shutil.ignore_patterns('__pycache__'))
    fake = fake_token()
    for rel, content in case.get('files', {}).items():
        path = repo / rel
        if content is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content.replace('{{FAKE_GITHUB_TOKEN}}', fake))
    git(repo, 'init', '-q', '-b', 'main')
    git(repo, 'add', '-A')
    git(repo, 'commit', '-q', '-m', f'fixture: {case["name"]}')
    for rel in case.get('remove_after_commit', []):
        git(repo, 'rm', '-q', rel)
        git(repo, 'commit', '-q', '-m', f'remove {rel}')


def gate(repo):
    result = subprocess.run([sys.executable, str(GATE), '--root', str(repo), '--json'],
                            capture_output=True, text=True, check=False)
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise SystemExit(f'FAIL: the gate printed no JSON (exit {result.returncode}):\n{result.stderr}')
    failed = sorted(name for name, check in report.items() if check['status'] == 'FAIL')
    if bool(failed) != bool(result.returncode):
        raise SystemExit(f'FAIL: gate exit {result.returncode} does not match failed checks {failed}')
    return failed, report


def main():
    cases = [{'name': 'passing', 'expect_fail': []}]
    cases += json.loads((FIXTURES / 'cases.json').read_text())['cases']
    ok = True
    with tempfile.TemporaryDirectory(prefix='cirrus-ci-fixture-') as tmp:
        for case in cases:
            repo = Path(tmp) / case['name']
            build(repo, case)
            failed, report = gate(repo)
            expected = sorted(case['expect_fail'])
            good = failed == expected
            ok &= good
            print(f'{"PASS" if good else "FAIL"}: {case["name"]}: expected '
                  f'{", ".join(expected) or "no failure"}; gate failed {", ".join(failed) or "nothing"}')
            for name in failed:
                for problem in report[name]['problems']:
                    print(f'    {name}: ' + problem.replace('\n', '\n      '))
    print('fixtures: ' + ('PASS' if ok else 'FAIL'))
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
