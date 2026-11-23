"""S01-14: Compose role profiles and the profile runner.

The runner tests use a fake `docker` on PATH that records every call, so no Docker
daemon is needed. The real stacks are exercised by `make smoke-<profile>`.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/compose/profile.sh'
COMPOSE = ROOT / 'infrastructure/compose/compose.yaml'
PORTS = ROOT / 'infrastructure/compose/compose.ports.yaml'
FIXTURES = ROOT / 'tests/fixtures/compose'
LISTENER = ROOT / 'scripts/compose/host-listener.sh'
WORKFLOW = ROOT / '.github/workflows/foundation.yml'
SMOKE_PROJECT = re.compile(r'cirrus-smoke-\d+-\d+')

FAKE_DOCKER = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    args = sys.argv[1:]
    with open(os.environ['FAKE_LOG'], 'a') as log:
        log.write(' '.join(args) + '\\n')
    if args[:1] == ['ps']:
        print(os.environ.get('FAKE_EXISTING', ''))
    elif args[:1] == ['compose']:
        profiles = [args[i + 1] for i, a in enumerate(args) if a == '--profile']
        if 'config' in args:
            limits = json.loads(os.environ['FAKE_LIMITS'])
            services = {}
            for name, (svc_profiles, limit) in limits.items():
                if set(svc_profiles) & set(profiles):
                    services[name] = {'mem_limit': limit} if limit else {}
            print(json.dumps({'services': services}))
        elif 'run' in args:
            check = args[-1].removeprefix('smoke-')
            print(os.environ.get('FAKE_OUTPUT_' + check.upper(), ''), end='')
    elif args[:1] == ['run']:
        env = dict(a.split('=', 1) for a in args if a.startswith('MESSAGE='))
        print(os.environ.get('FAKE_RECEIVED', env.get('MESSAGE', '')))
    ''')

LIMITS = {
    'postgres': (['data', 'full'], '536870912'),
    'kafka': (['events', 'full'], '1073741824'),
    'smoke-data': (['smoke'], '268435456'),
    'smoke-events': (['smoke'], '402653184'),
}


class ProfileRunnerTests(unittest.TestCase):
    def run_script(self, *args, limits=LIMITS, outputs=None, **extra_env):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        fake = tmp / 'bin/docker'
        fake.parent.mkdir()
        fake.write_text(FAKE_DOCKER)
        fake.chmod(0o755)
        log = tmp / 'calls.log'
        if outputs is None:
            outputs = {c: (FIXTURES / f'{c}.expected').read_text() for c in ('data', 'events')}
        env = dict(os.environ, PATH=f'{fake.parent}{os.pathsep}{os.environ["PATH"]}',
                   FAKE_LOG=str(log), FAKE_LIMITS=json.dumps(limits),
                   CIRRUS_LOCAL_DIR=str(tmp / 'local'), **extra_env)
        env.update({'FAKE_OUTPUT_' + k.upper(): v for k, v in outputs.items()})
        result = subprocess.run(['bash', str(SCRIPT), *args], cwd=ROOT, env=env,
                                capture_output=True, text=True)
        calls = log.read_text().splitlines() if log.exists() else []
        return result, calls, tmp / 'local'

    def projects(self, calls):
        return {c.split(' -p ')[1].split()[0] for c in calls if c.startswith('compose -p ')}

    def test_smoke_uses_only_its_own_throwaway_project(self):
        result, calls, local = self.run_script('smoke', 'full')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('PASS: data smoke output', result.stdout)
        self.assertIn('PASS: events smoke output', result.stdout)
        (project,) = self.projects(calls)
        self.assertRegex(project, SMOKE_PROJECT)
        downs = [c for c in calls if ' down ' in f'{c} ']
        self.assertEqual(len(downs), 1, calls)
        self.assertIn('--volumes', downs[0])
        # Smoke stacks never publish host ports and leave no secret behind.
        self.assertFalse(any('compose.ports.yaml' in c for c in calls), calls)
        self.assertEqual(list(local.iterdir()) if local.exists() else [], [])

    def test_smoke_output_drift_fails_and_still_cleans_up(self):
        outputs = {'data': (FIXTURES / 'data.expected').read_text().replace('180007', '180006')}
        result, calls, local = self.run_script('smoke', 'data', outputs=outputs)
        self.assertEqual(result.returncode, 1)
        self.assertIn('FAIL: data smoke output differs', result.stderr)
        self.assertIn('+server_version_num=180006', result.stdout)
        self.assertTrue(any(' down ' in f'{c} ' and '--volumes' in c for c in calls), calls)
        self.assertEqual(list(local.iterdir()) if local.exists() else [], [])

    def test_existing_project_is_refused_without_changes(self):
        result, calls, _ = self.run_script('smoke', 'data', FAKE_EXISTING='abc123')
        self.assertEqual(result.returncode, 1)
        self.assertIn('already exists', result.stderr)
        self.assertFalse(any(c.startswith('compose') for c in calls), calls)

    def test_profile_over_budget_fails_before_starting(self):
        result, calls, _ = self.run_script('smoke', 'full', CIRRUS_PROFILE_BUDGET_MIB='1024')
        self.assertEqual(result.returncode, 1)
        self.assertIn('over the 1024 MiB budget', result.stderr)
        self.assertFalse(any(' up ' in c for c in calls), calls)

    def test_service_without_memory_limit_fails(self):
        limits = dict(LIMITS, postgres=(['data', 'full'], None))
        result, calls, _ = self.run_script('up', 'data', limits=limits)
        self.assertEqual(result.returncode, 1)
        self.assertIn('service postgres has no memory limit', result.stderr)
        self.assertFalse(any(' up ' in c for c in calls), calls)

    def test_up_and_down_use_dev_project_with_ports_and_keep_volumes(self):
        result, calls, local = self.run_script('up', 'data')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.projects(calls), {'cirrus'})
        ups = [c for c in calls if ' up ' in c]
        self.assertEqual(len(ups), 1)
        self.assertIn('compose.ports.yaml', ups[0])
        self.assertIn('--profile data', ups[0])
        secret = local / 'dev/postgres-password'
        self.assertGreaterEqual(len(secret.read_text().strip()), 32)
        self.assertEqual(secret.parent.stat().st_mode & 0o777, 0o700)

        result, calls, _ = self.run_script('down')
        self.assertEqual(result.returncode, 0, result.stderr)
        downs = [c for c in calls if ' down' in c]
        self.assertEqual(len(downs), 1)
        self.assertNotIn('--volumes', downs[0])
        self.assertNotIn(' -v', downs[0])

    def test_unknown_profile_or_action_is_rejected(self):
        for args in (('up', 'all'), ('smoke',), ('start', 'data'), ('down', 'data')):
            result, calls, _ = self.run_script(*args)
            self.assertEqual(result.returncode, 2, args)
            self.assertEqual(calls, [], args)


class HostListenerTests(unittest.TestCase):
    def run_listener(self, **extra_env):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        fake = tmp / 'bin/docker'
        fake.parent.mkdir()
        fake.write_text(FAKE_DOCKER)
        fake.chmod(0o755)
        log = tmp / 'calls.log'
        env = dict(os.environ, PATH=f'{fake.parent}{os.pathsep}{os.environ["PATH"]}',
                   FAKE_LOG=str(log), **extra_env)
        result = subprocess.run(['bash', str(LISTENER)], cwd=ROOT, env=env,
                                capture_output=True, text=True)
        return result, log.read_text().splitlines()

    def test_client_uses_host_network_and_pinned_image(self):
        result, calls = self.run_listener()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('PASS', result.stdout)
        call = '\n'.join(calls)  # one docker run; its sh -c script spans several lines
        self.assertEqual(call.count('run --rm'), 1)
        self.assertIn('--network host', call)
        self.assertIn('SERVER=localhost:9092', call)
        self.assertRegex(call, r'apache/kafka:[0-9.]+@sha256:[0-9a-f]{64}')

    def test_wrong_message_fails(self):
        result, _ = self.run_listener(FAKE_RECEIVED='')
        self.assertEqual(result.returncode, 1)
        self.assertIn('FAIL: sent', result.stderr)


class ComposeFileTests(unittest.TestCase):
    def services(self, text):
        block = text.split('\nservices:\n', 1)[1]
        block = re.split(r'\n(?=\S)', block, maxsplit=1)[0]
        return re.findall(r'^  ([a-z][a-z-]*):\n((?:    .*\n|\n)*)', block + '\n', re.M)

    def test_every_service_has_profile_memory_limit_and_no_new_privileges(self):
        services = self.services(COMPOSE.read_text())
        self.assertEqual({name for name, _ in services},
                         {'postgres', 'kafka', 'smoke-data', 'smoke-events'})
        for name, body in services:
            self.assertRegex(body, r'\n?    profiles: \[', name)
            self.assertRegex(body, r'    mem_limit: \d+[mg]\n', name)
            self.assertIn('no-new-privileges:true', body, name)

    def test_smoke_services_are_never_started_by_up(self):
        for name, body in self.services(COMPOSE.read_text()):
            if name.startswith('smoke-'):
                self.assertIn('profiles: [smoke]', body)
            else:
                self.assertNotIn('smoke', body.split('\n')[0])

    def test_ports_only_in_ports_file_and_only_on_loopback(self):
        self.assertNotRegex(COMPOSE.read_text(), r'(?m)^\s+ports:')
        ports = re.findall(r'(?m)^\s+- (.+:\d+)$', PORTS.read_text())
        self.assertEqual(len(ports), 2)
        for port in ports:
            self.assertTrue(port.startswith('127.0.0.1:'), port)

    def test_secret_comes_from_generated_file_not_from_the_repository(self):
        text = COMPOSE.read_text()
        self.assertIn('POSTGRES_PASSWORD_FILE: /run/secrets/postgres-password', text)
        self.assertNotRegex(text, r'POSTGRES_PASSWORD:')
        self.assertIn('${CIRRUS_SECRETS_DIR:?', text)

    def test_ci_runs_smoke_and_host_listener_check(self):
        job = WORKFLOW.read_text().split('\n  compose-smoke:\n', 1)[1]
        for command in ('make smoke-full', 'make up-events', 'make check-kafka-host', 'make down'):
            self.assertIn(f'run: {command}', job)
        self.assertIn('if: always()', job)

    def test_fixtures_have_no_volatile_values(self):
        for path in FIXTURES.glob('*.expected'):
            text = path.read_text()
            self.assertTrue(text.endswith('status=ok\n'), path)
            self.assertNotRegex(text, r'\d{4}-\d{2}-\d{2}|[0-9a-f]{8}-[0-9a-f]{4}-', path)


if __name__ == '__main__':
    unittest.main()
