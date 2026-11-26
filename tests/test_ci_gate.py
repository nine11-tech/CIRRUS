"""S01-11: the CI quality gate.

These tests use temporary Git repositories and a fake `docker`, so they need neither
Docker nor network. The real linters run in `make ci` and `make ci-fixtures` (CI).
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/checks'))
import audit_clean_clone  # noqa: E402
import ci_fixtures  # noqa: E402
import ci_gate  # noqa: E402

GATE = ROOT / 'scripts/checks/ci_gate.py'
HASHED_LOCK = (ROOT / 'tests/fixtures/ci/passing/requirements.lock').read_text()
TF_LOCK = (ROOT / 'tests/fixtures/ci/passing/infra/.terraform.lock.hcl').read_text()
NODE_LOCK = json.dumps({'lockfileVersion': 3, 'packages': {
    '': {'name': 'web'},
    'node_modules/vite': {'version': '7.0.0', 'integrity': 'sha512-' + 'A' * 86 + '=='}}})
FAKE_DOCKER = textwrap.dedent('''\
    #!/usr/bin/env python3
    import os, sys
    with open(os.environ['FAKE_DOCKER_LOG'], 'a') as log:
        log.write(' '.join(sys.argv[1:]) + '\\n')
    image = next(a for a in sys.argv[1:] if '@sha256:' in a)
    tool = 'RUFF' if 'ruff' in image else 'SHELLCHECK'
    print(f'fake {tool.lower()} finding')
    sys.exit(int(os.environ.get(f'FAKE_{tool}_EXIT', '0')))
    ''')


class GateTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = self.tmp / 'repo'
        self.repo.mkdir()
        self.git('init', '-q', '-b', 'main')
        bin_dir = self.tmp / 'bin'
        bin_dir.mkdir()
        (bin_dir / 'docker').write_text(FAKE_DOCKER)
        (bin_dir / 'docker').chmod(0o755)
        self.docker_log = self.tmp / 'docker.log'
        self.env = {'PATH': f'{bin_dir}{os.pathsep}{os.environ["PATH"]}',
                    'FAKE_DOCKER_LOG': str(self.docker_log)}

    def git(self, *args):
        subprocess.run(['git', *args], cwd=self.repo, check=True, capture_output=True,
                       env={**os.environ, **ci_fixtures.GIT_ENV})

    def write(self, files, commit=True):
        for rel, content in files.items():
            path = self.repo / rel
            if content is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        if commit:
            self.git('add', '-A')
            self.git('commit', '-q', '--allow-empty', '-m', 'change')

    def gate(self, *checks, **env):
        args = [sys.executable, str(GATE), '--root', str(self.repo), '--json']
        if checks:
            args += ['--only', *checks]
        result = subprocess.run(args, capture_output=True, text=True, check=False,
                                env={**os.environ, **self.env, **env})
        return result.returncode, json.loads(result.stdout), result.stdout

    def problems(self, check, **env):
        _, report, _ = self.gate(check, **env)
        return report[check]['problems']


class LockTests(GateTestCase):
    def test_python_manifest_needs_a_lock_next_to_it(self):
        self.write({'svc/requirements.in': 'idna==3.10\n', 'requirements.lock': HASHED_LOCK})
        (problem,) = self.problems('locks')
        self.assertIn('svc/requirements.in: no lockfile next to it', problem)
        self.write({'svc/requirements.lock': HASHED_LOCK})
        self.assertEqual(self.problems('locks'), [])

    def test_lock_must_pin_exact_versions_with_hashes(self):
        self.write({'requirements.in': 'idna\n', 'requirements.lock': 'idna==3.10\n'})
        self.assertIn('requirements.lock: "idna==3.10" has no --hash', self.problems('locks'))
        self.write({'requirements.lock': 'idna>=3 --hash=sha256:' + '0' * 64 + '\n'})
        self.assertIn('requirements.lock: "idna>=3" must be pinned to one exact version with ==',
                      self.problems('locks'))

    def test_node_pyproject_and_go_manifests(self):
        self.write({'web/package.json': '{"name": "web", "dependencies": {"vite": "7.0.0"}}',
                    'api/pyproject.toml': '[project]\nname = "api"\ndependencies = ["idna==3.10"]\n',
                    'cli/go.mod': 'module cli\n\ngo 1.24\n\nrequire example.com/x v1.0.0\n'})
        problems = self.problems('locks')
        for rel in ('web/package.json', 'api/pyproject.toml', 'cli/go.mod'):
            self.assertTrue(any(p.startswith(rel + ': no lockfile') for p in problems), (rel, problems))
        self.write({'web/package-lock.json': NODE_LOCK, 'api/requirements.lock': HASHED_LOCK,
                    'cli/go.sum': 'example.com/x v1.0.0 h1:' + 'A' * 43 + '=\n'})
        self.assertEqual(self.problems('locks'), [])

    def test_every_pyproject_dependency_place_needs_a_lock(self):
        tables = ('[project.optional-dependencies]\ncli = ["idna==3.10"]\n',
                  '[dependency-groups]\ndev = ["idna==3.10"]\n',
                  '[tool.poetry.dependencies]\npython = "^3.12"\nidna = "3.10"\n',
                  '[tool.poetry.group.dev.dependencies]\nidna = "3.10"\n')
        for table in tables:
            self.write({'tool/pyproject.toml': '[project]\nname = "tool"\n' + table})
            self.assertTrue(any(p.startswith('tool/pyproject.toml: no lockfile') for p in self.problems('locks')), table)
        # Poetry's python version constraint alone is not a dependency.
        self.write({'tool/pyproject.toml': '[tool.poetry.dependencies]\npython = "^3.12"\n'})
        self.assertEqual(self.problems('locks'), [])

    def test_lock_needs_checked_entries_not_just_a_name(self):
        self.write({'requirements.in': 'idna\n', 'requirements.lock': '# nothing yet\n'})
        self.assertIn('requirements.lock: has no pinned, hashed entries', self.problems('locks'))
        # Formats the gate cannot validate do not count as a lock.
        self.write({'requirements.lock': None, 'uv.lock': 'version = 1\n', 'poetry.lock': ''})
        self.assertIn('requirements.in: no lockfile next to it', self.problems('locks')[0])
        # The same names pins.py validates: requirements*.lock and *.lock.txt.
        self.write({'requirements.lock.txt': HASHED_LOCK})
        self.assertEqual(self.problems('locks'), [])

    def test_node_and_go_locks_are_checked(self):
        self.write({'web/package.json': '{"dependencies": {"vite": "7.0.0"}}',
                    'web/package-lock.json': '{}'})
        self.assertIn('web/package-lock.json: needs lockfileVersion 2 or 3 with a "packages" map',
                      self.problems('locks'))
        unhashed = json.loads(NODE_LOCK)
        del unhashed['packages']['node_modules/vite']['integrity']
        self.write({'web/package-lock.json': json.dumps(unhashed)})
        self.assertTrue(any('no version or valid sha256/384/512 integrity' in p for p in self.problems('locks')))
        self.write({'web/package-lock.json': NODE_LOCK, 'cli/go.mod': 'module cli\nrequire x v1\n',
                    'cli/go.sum': ''})
        self.assertEqual(self.problems('locks'), ['cli/go.sum: is empty'])

    def test_digests_must_have_the_right_length_and_encoding(self):
        sha256 = 'A' * 43 + '='  # 32 bytes in base64
        bad_node = ['sha256-A=', 'sha256-' + 'A' * 42 + '==', 'sha512-' + sha256, 'sha256-' + '*' * 43 + '=',
                    'sha256-' + 'A' * 44, 'sha1-' + 'A' * 27 + '=']
        good_node = ['sha256-' + sha256, 'sha384-' + 'A' * 64, 'sha512-' + 'A' * 86 + '==']
        for integrity in bad_node + good_node:
            with self.subTest(integrity=integrity):
                lock = json.loads(NODE_LOCK)
                lock['packages']['node_modules/vite']['integrity'] = integrity
                self.write({'web/package.json': '{"dependencies": {"vite": "7.0.0"}}',
                            'web/package-lock.json': json.dumps(lock)})
                self.assertEqual(bool(self.problems('locks')), integrity in bad_node)
        self.write({'web/package.json': None, 'web/package-lock.json': None})
        for digest in ('A=', 'A' * 42 + '==', 'A' * 86 + '==', sha256):
            with self.subTest(go=digest):
                self.write({'cli/go.mod': 'module cli\nrequire x v1\n',
                            'cli/go.sum': f'example.com/x v1.0.0 h1:{digest}\n'})
                self.assertEqual(bool(self.problems('locks')), digest != sha256)
        self.write({'cli/go.mod': None, 'cli/go.sum': None})
        main = ('terraform {\n  required_providers {\n    openstack = {\n'
                '      source  = "terraform-provider-openstack/openstack"\n      version = "= 3.4.0"\n'
                '    }\n  }\n}\n')
        zh = TF_LOCK.split('"zh:', 1)[1][:64]
        for old, new in ((f'zh:{zh}', 'zh:A='), (f'zh:{zh}', f'zh:{zh[:63]}'), (f'zh:{zh}', f'zh:{zh.upper()}'),
                         (f'zh:{zh}', f'zh:{zh}0'), (f'"zh:{zh}"', f'"h1:A=", "zh:{zh}"'),
                         (f'"zh:{zh}"', f'"h1:{"A" * 42}==", "zh:{zh}"')):
            with self.subTest(terraform=new):
                self.write({'infra/main.tf': main, 'infra/.terraform.lock.hcl': TF_LOCK.replace(old, new, 1)})
                self.assertIn('needs a version and h1:/zh: hashes', ' '.join(self.problems('locks')))
        # A well-formed h1: (32 bytes in base64) next to the zh: values is accepted.
        self.write({'infra/.terraform.lock.hcl': TF_LOCK.replace(f'"zh:{zh}"', f'"h1:{"A" * 43}=", "zh:{zh}"', 1)})
        self.assertEqual(self.problems('locks'), [])

    def test_terraform_providers_need_a_hashed_lock(self):
        main = ('terraform {\n  required_providers {\n    openstack = {\n'
                '      source  = "terraform-provider-openstack/openstack"\n      version = "= 3.4.0"\n'
                '    }\n  }\n}\n')
        self.write({'infra/main.tf': main, 'infra/vars.tf': 'variable "x" {}\n',
                    'plain/main.tf': 'locals {\n  a = 1\n}\n'})
        self.assertEqual(self.problems('locks'),
                         ['infra/*.tf: no lockfile next to it (expected one of .terraform.lock.hcl)'])
        self.write({'infra/.terraform.lock.hcl': '# empty\n'})
        self.assertEqual(self.problems('locks'), ['infra/.terraform.lock.hcl: has no provider selections'])
        self.write({'infra/.terraform.lock.hcl': TF_LOCK.replace('    "zh:', '    "md5:', 1)})
        self.assertIn('needs a version and h1:/zh: hashes', self.problems('locks')[0])
        self.write({'infra/.terraform.lock.hcl': TF_LOCK})
        self.assertEqual(self.problems('locks'), [])
        # A provider added later must be locked too; the default source is hashicorp/<name>.
        self.write({'infra/extra.tf': 'terraform {\n  required_providers {\n    random = "3.7.2"\n  }\n}\n'})
        self.assertEqual(self.problems('locks'), [
            'infra/.terraform.lock.hcl: does not lock required provider registry.terraform.io/hashicorp/random'])

    def test_files_without_dependencies_need_no_lock(self):
        self.write({'docs/requirements.txt': 'The system shall record attendance.\n1. Scope\n',
                    'tools/package.json': '{"name": "tools", "scripts": {"x": "true"}}',
                    'lib/pyproject.toml': '[project]\nname = "lib"\n',
                    'empty/requirements.txt': '# nothing yet\n'})
        self.assertEqual(self.problems('locks'), [])

    def test_untracked_manifest_is_checked_too(self):
        self.write({'requirements.in': 'idna\n'}, commit=False)
        self.assertTrue(self.problems('locks'))


class SecretTests(GateTestCase):
    VALUE = 'hunter2-not-a-placeholder'

    def allowlist(self, entries):
        self.write({ci_gate.ALLOWLIST: json.dumps({'entries': entries})})

    def fingerprint(self, line):
        return audit_clean_clone.assignment_fingerprints(line.encode())[0]

    def test_clean_repository_passes(self):
        self.write({'app.py': 'print("hello")\n'})
        self.assertEqual(self.problems('secrets'), [])

    def test_assignment_fails_with_fingerprint_and_never_the_value(self):
        self.write({'settings.py': f'db_password = "{self.VALUE}"\n'})
        _, _, output = self.gate('secrets')
        self.assertIn('settings.py: credential-assignment-review', output)
        self.assertIn(self.fingerprint(f'db_password = "{self.VALUE}"'), output)
        self.assertNotIn(self.VALUE, output)

    def test_reviewed_fingerprint_is_allowed_until_the_line_changes(self):
        line = 'POSTGRES_PASSWORD_FILE: /run/secrets/postgres-password'
        self.write({'compose.yaml': line + '\n'})
        self.allowlist([{'path': 'compose.yaml', 'fingerprint': self.fingerprint(line),
                         'reason': 'path to the secret file, not a value'}])
        self.assertEqual(self.problems('secrets'), [])
        # Same file, new value: scanned again, even though the old line is still in history.
        self.write({'compose.yaml': f'POSTGRES_PASSWORD_FILE: {self.VALUE}\n'})
        problems = self.problems('secrets')
        self.assertTrue(any(p.startswith('working-tree compose.yaml') for p in problems), problems)

    def test_allowlist_entry_for_another_path_does_not_apply(self):
        line = f'api_token = {self.VALUE}'
        self.write({'a.cfg': line + '\n', 'b.cfg': line + '\n'})
        self.allowlist([{'path': 'a.cfg', 'fingerprint': self.fingerprint(line), 'reason': 'test'}])
        problems = self.problems('secrets')
        self.assertTrue(any('b.cfg' in p for p in problems), problems)
        self.assertFalse(any(' a.cfg' in p for p in problems), problems)

    def test_token_shaped_value_cannot_be_allowlisted(self):
        line = f'token = {ci_fixtures.fake_token()}'
        self.write({'app.ini': line + '\n'})
        self.allowlist([{'path': 'app.ini', 'fingerprint': self.fingerprint(line), 'reason': 'test'}])
        problems = self.problems('secrets')
        self.assertTrue(any('credential-github-token' in p for p in problems), problems)

    def test_secret_removed_later_still_fails_from_history(self):
        self.write({'app.ini': f'token = {ci_fixtures.fake_token()}\n'})
        self.write({'app.ini': None})
        problems = self.problems('secrets')
        self.assertTrue(problems)
        self.assertTrue(all(p.startswith('history ') for p in problems), problems)

    def test_secret_in_uncommitted_file_fails(self):
        self.write({'app.py': 'print("hello")\n'})
        self.write({'new.ini': f'token = {ci_fixtures.fake_token()}\n'}, commit=False)
        problems = self.problems('secrets')
        self.assertTrue(any(p.startswith('working-tree new.ini') for p in problems), problems)

    def test_stale_or_malformed_allowlist_fails(self):
        self.write({'app.py': 'print("hello")\n'})
        self.allowlist([{'path': 'gone.py', 'fingerprint': '0' * 16, 'reason': 'old'}])
        self.assertIn('matches nothing; remove it', self.problems('secrets')[0])
        self.allowlist([{'path': 'app.py', 'fingerprint': 'short'}])
        self.assertIn('needs path, reason and a 16-hex fingerprint', self.problems('secrets')[0])

    def test_incomplete_scan_fails(self):
        (self.repo / 'link').symlink_to('/etc/hosts')
        self.write({})
        self.assertIn('secret scan incomplete', self.problems('secrets')[0])


class LintTests(GateTestCase):
    def test_both_linters_run_isolated_from_pinned_images(self):
        self.write({'app.py': 'x = 1\n', 'run.sh': 'echo hi\n'})
        self.assertEqual(self.problems('lint'), [])
        calls = self.docker_log.read_text().splitlines()
        self.assertEqual(len(calls), 2, calls)
        for call, tool in zip(calls, ('ruff', 'shellcheck')):
            self.assertIn(ci_gate.tool_image(tool), call)
            for flag in ('--network none', '--read-only', '--cap-drop ALL', f'{self.repo}:'):
                self.assertIn(flag, call)
            self.assertRegex(call, r':ro ')
        self.assertTrue(calls[1].endswith('run.sh'))

    def test_lint_findings_fail(self):
        self.write({'app.py': 'x = 1\n', 'run.sh': 'echo hi\n'})
        (problem,) = self.problems('lint', FAKE_RUFF_EXIT='1')
        self.assertIn('ruff (exit 1)', problem)
        self.assertIn('fake ruff finding', problem)
        (problem,) = self.problems('lint', FAKE_SHELLCHECK_EXIT='1')
        self.assertIn('shellcheck (exit 1)', problem)

    def test_shellcheck_runs_only_when_there_are_scripts(self):
        self.write({'app.py': 'x = 1\n'})
        self.assertEqual(self.problems('lint'), [])
        self.assertEqual(len(self.docker_log.read_text().splitlines()), 1)

    def test_missing_docker_fails_instead_of_skipping(self):
        self.write({'app.py': 'x = 1\n'})
        python_only = self.tmp / 'python-only'
        python_only.mkdir()
        (python_only / 'git').symlink_to(shutil.which('git'))
        (problem,) = self.problems('lint', PATH=str(python_only))
        self.assertIn('docker is not installed', problem)


class TestRunTests(GateTestCase):
    def test_failing_test_fails(self):
        self.write({'tests/test_x.py': 'import unittest\n\nclass T(unittest.TestCase):\n'
                                       '    def test_x(self):\n        self.assertEqual(1, 2)\n'})
        (problem,) = self.problems('tests')
        self.assertIn('unittest exit 1', problem)
        self.assertIn('AssertionError', problem)

    def test_no_tests_fails(self):
        self.write({'app.py': 'x = 1\n'})
        self.assertEqual(self.problems('tests'), ['no tests directory'])
        self.write({'tests/README.md': 'nothing yet\n'})
        self.assertEqual(self.problems('tests'), ['no test executed (ran 0, skipped 0)'])


    def test_class_skipped_in_setup_does_not_hide_tests_that_ran(self):
        # A SkipTest in setUpClass is recorded as a skip without counting as a run test.
        self.write({'tests/test_x.py': 'import unittest\n\nclass T(unittest.TestCase):\n'
                                       '    @classmethod\n    def setUpClass(cls):\n'
                                       '        raise unittest.SkipTest("later")\n\n'
                                       '    def test_x(self):\n        pass\n',
                    'tests/test_y.py': 'import unittest\n\nclass U(unittest.TestCase):\n'
                                       '    def test_y(self):\n        pass\n'})
        self.assertEqual(self.problems('tests'), [])

    def test_class_level_skip_counts_as_no_tests(self):
        self.write({'tests/test_x.py': 'import unittest\n\nclass T(unittest.TestCase):\n'
                                       '    @classmethod\n    def setUpClass(cls):\n'
                                       '        raise unittest.SkipTest("later")\n\n'
                                       '    def test_x(self):\n        pass\n'})
        self.assertEqual(self.problems('tests'), ['no test executed (ran 0, skipped 1)'])
        self.write({'tests/test_x.py': 'import unittest\n\nclass T(unittest.TestCase):\n'
                                       '    @unittest.skip("later")\n    def test_x(self):\n        pass\n'})
        self.assertEqual(self.problems('tests'), ['no test executed (ran 1, skipped 1)'])
        self.write({'tests/test_y.py': 'import unittest\n\nclass U(unittest.TestCase):\n'
                                       '    def test_y(self):\n        pass\n'})
        self.assertEqual(self.problems('tests'), [])


class GateTests(GateTestCase):
    def test_all_checks_run_and_any_failure_fails_the_gate(self):
        shutil.copytree(ROOT / 'tests/fixtures/ci/passing', self.repo, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('__pycache__'))
        self.write({})
        status, report, _ = self.gate()
        self.assertEqual(status, 0, report)
        self.assertEqual(list(report), list(ci_gate.CHECKS))
        status, report, _ = self.gate(FAKE_RUFF_EXIT='1')
        self.assertEqual(status, 1)
        self.assertEqual([n for n, c in report.items() if c['status'] == 'FAIL'], ['lint'])

    def test_text_output_names_failed_checks(self):
        self.write({'requirements.in': 'idna\n'})
        result = subprocess.run([sys.executable, str(GATE), '--root', str(self.repo),
                                 '--only', 'locks'], capture_output=True, text=True,
                                env={**os.environ, **self.env})
        self.assertEqual(result.returncode, 1)
        self.assertIn('FAIL: locks', result.stdout)
        self.assertIn('gate: FAIL (locks)', result.stdout)


class FixtureAndWorkflowTests(unittest.TestCase):
    def test_invalid_cases_cover_every_check_and_fail_exactly_one(self):
        cases = json.loads((ROOT / 'tests/fixtures/ci/cases.json').read_text())['cases']
        covered = set()
        for case in cases:
            self.assertEqual(len(case['expect_fail']), 1, case['name'])
            self.assertIn(case['expect_fail'][0], ci_gate.CHECKS)
            covered.update(case['expect_fail'])
        self.assertEqual(covered, set(ci_gate.CHECKS))

    def test_no_token_shaped_text_is_committed_in_fixtures(self):
        for path in (ROOT / 'tests/fixtures/ci').rglob('*'):
            if path.is_file():
                categories = audit_clean_clone.inspect_content(
                    str(path.relative_to(ROOT)), path.read_bytes())
                self.assertFalse({c for c in categories if c.startswith('credential')}, path)
        self.assertRegex(ci_fixtures.fake_token(), audit_clean_clone.CREDENTIAL_PATTERNS[1][1].decode())

    def test_ci_runs_the_gate_on_full_history_and_the_fixtures(self):
        workflow = (ROOT / '.github/workflows/foundation.yml').read_text()
        validate, fixtures = workflow.split('  ci-fixtures:')
        self.assertIn('fetch-depth: 0', validate)
        self.assertIn('run: make ci\n', validate)
        self.assertIn('run: make ci-fixtures', fixtures)
        makefile = (ROOT / 'Makefile').read_text()
        self.assertRegex(makefile, r'ci:\n\tpython3 scripts/checks/ci_gate.py\n')
        self.assertRegex(makefile, r'ci-fixtures:\n\tpython3 scripts/checks/ci_fixtures.py\n')

    def test_linters_are_pinned_multi_arch_images(self):
        for tool in ('ruff', 'shellcheck'):
            self.assertRegex(ci_gate.tool_image(tool), r'@sha256:[0-9a-f]{64}$')

    def test_allowlist_is_valid(self):
        entries, problems = ci_gate.load_allowlist(ROOT)
        self.assertEqual(problems, [])
        self.assertTrue(all(re.fullmatch(r'[0-9a-f]{16}', e['fingerprint']) for e in entries))


if __name__ == '__main__':
    unittest.main()
