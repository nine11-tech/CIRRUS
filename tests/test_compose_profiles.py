"""S01-14: Compose role profiles and the profile runner.

The runner tests use a fake `docker` on PATH that records every call, so no Docker
daemon is needed. The real stacks are exercised by `make smoke-<profile>` and in CI.
"""
import hashlib
import fcntl
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / 'infrastructure/compose/compose.yaml'
PORTS = ROOT / 'infrastructure/compose/compose.ports.yaml'
WORKFLOW = ROOT / '.github/workflows/foundation.yml'
FIXTURES = ROOT / 'tests/fixtures/compose'
# What the runner reads from a checkout; copied into each test's disposable checkout.
CHECKOUT_FILES = ('scripts/compose', 'infrastructure/compose', 'tests/fixtures/compose')

FAKE_DOCKER = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys, time
    args = sys.argv[1:]
    env = os.environ.get
    log_path = env('FAKE_LOG')
    with open(log_path, 'a') as log:
        log.write(' '.join(args) + '\\n')
    downs = sum(' down ' in f' {line} ' for line in open(log_path))
    if args[:1] == ['version']:
        print(env('FAKE_SERVER_VERSION', '29.5.2'))
    elif args[:1] == ['ps'] and args[-1] == 'label=com.docker.compose.project=cirrus':
        print(env('FAKE_LEGACY_RUNNING', ''))
    elif args[:1] == ['ps'] or args[:2] in (['volume', 'ls'], ['network', 'ls']):
        if env('FAKE_LIST_FAIL') == ('after' if downs else 'before'):
            sys.exit(17)
        # Leftovers appear only after the script has run `down`.
        print(env('FAKE_EXISTING', '') or (env('FAKE_LEFTOVER', '') if downs else ''))
    elif args[:2] == ['volume', 'inspect']:
        if args[2] == 'cirrus_postgres-data' and env('FAKE_LEGACY_VOLUME'):
            sys.exit(0)
        if args[2] != 'cirrus_postgres-data' and env('FAKE_VOLUME_EXISTS'):
            sys.exit(0)
        print(env('FAKE_INSPECT_ERROR', f'get {args[2]}: no such volume'), file=sys.stderr)
        sys.exit(1)
    elif args[:1] == ['compose']:
        profiles = [args[i + 1] for i, a in enumerate(args) if a == '--profile']
        if 'config' in args:
            limits = json.loads(env('FAKE_LIMITS'))
            services = {}
            for name, (svc_profiles, limit) in limits.items():
                if set(svc_profiles) & set(profiles):
                    services[name] = {'profiles': svc_profiles}
                    if limit is not None:
                        services[name]['mem_limit'] = limit
            print(json.dumps({'services': services}))
        elif 'up' in args:
            time.sleep(float(env('FAKE_UP_SLEEP', '0')))
            if env('FAKE_STATE'):
                # Remember which services this up started, for later `ps --services`.
                limits = json.loads(env('FAKE_LIMITS'))
                with open(env('FAKE_STATE'), 'a') as state:
                    for name, (svc_profiles, _) in limits.items():
                        if set(svc_profiles) & set(profiles):
                            state.write(name + '\\n')
            sys.exit(1 if env('FAKE_UP_FAIL') else 0)
        elif 'down' in args:
            sys.exit(1 if env('FAKE_DOWN_FAIL') else 0)
        elif 'ps' in args and '--services' in args:
            if env('FAKE_RUNNING_FAIL'):
                sys.exit(17)
            statuses = {args[i + 1] for i, a in enumerate(args) if a == '--status'}
            if 'running' in statuses:
                if env('FAKE_STATE') and os.path.exists(env('FAKE_STATE')):
                    print(open(env('FAKE_STATE')).read(), end='')
                else:
                    print(env('FAKE_RUNNING_SERVICES', ''))
            if 'paused' in statuses and env('FAKE_PAUSED_SERVICES'):
                print(env('FAKE_PAUSED_SERVICES'))
        elif 'ps' in args and '--status' in args:
            print(env('FAKE_KAFKA_RUNNING', 'abc123'))
        elif 'run' in args:
            check = args[-1].removeprefix('smoke-').replace('-', '_')
            if env('FAKE_RUNS'):
                # Record when each check client starts and stops, to see any overlap.
                with open(env('FAKE_RUNS'), 'a') as runs:
                    runs.write(f'start {os.getpid()}\\n')
                time.sleep(float(env('FAKE_RUN_SLEEP', '0')))
                with open(env('FAKE_RUNS'), 'a') as runs:
                    runs.write(f'end {os.getpid()}\\n')
            print(env('FAKE_OUTPUT_' + check.upper(), ''), end='')
            sys.exit(int(env('FAKE_RUN_STATUS', '0')))
        elif 'logs' in args:
            print('fake log line')
    ''')

LIMITS = {
    'postgres': (['data', 'full'], '536870912'),
    'kafka': (['events', 'full'], '1073741824'),
    'smoke-data': (['smoke'], '268435456'),
    'smoke-events': (['smoke'], '402653184'),
    'smoke-kafka-host': (['smoke'], '402653184'),
}


def started_at(pid):
    """A process's start time as the runner records it (see profile.sh)."""
    stat_file = Path(f'/proc/{pid}/stat')
    if Path('/proc/self').is_dir():
        return stat_file.read_bytes().rsplit(b')', 1)[1].split()[19].decode()
    out = subprocess.run(['ps', '-o', 'lstart=', '-p', str(pid)], capture_output=True, text=True,
                         env={'LC_ALL': 'C', 'PATH': os.environ['PATH']}, check=True).stdout
    return '_'.join(out.split())


class RunnerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        # Each test runs the script from its own disposable checkout: its own Compose project
        # name, its own start lock and its own relative paths, so no test can touch the real
        # checkout's files or the lock of a start running there.
        self.root = self.tmp / 'checkout'
        for part in CHECKOUT_FILES:
            shutil.copytree(ROOT / part, self.root / part)
        self.script = self.root / 'scripts/compose/profile.sh'
        checkout_id = hashlib.sha256(str(self.root).encode()).hexdigest()[:8]
        self.dev_project = f'cirrus-{checkout_id}'
        self.smoke_project = re.compile(rf'cirrus-smoke-{checkout_id}-\d+-\d+')
        self.addCleanup(self.lock_path(self.dev_project).unlink, missing_ok=True)
        fake = self.tmp / 'bin/docker'
        fake.parent.mkdir()
        fake.write_text(FAKE_DOCKER)
        fake.chmod(0o755)
        self.log = self.tmp / 'calls.log'
        self.local = self.tmp / 'local'
        self.path = f'{fake.parent}{os.pathsep}{os.environ["PATH"]}'

    @staticmethod
    def lock_path(project):
        return Path(f'/tmp/cirrus-compose-{os.geteuid()}/{project}.up.lock')

    def env(self, limits=LIMITS, outputs=None, **extra):
        if outputs is None:
            outputs = {c: (FIXTURES / f'{c}.expected').read_text()
                       for c in ('data', 'events', 'kafka-host')}
        # A start still running after its test (and its fake docker) is gone must not reach
        # the real Docker daemon: point the real CLI at a socket that does not exist.
        env = dict(os.environ, PATH=self.path, FAKE_LOG=str(self.log),
                   FAKE_LIMITS=json.dumps(limits), CIRRUS_LOCAL_DIR=str(self.local),
                   TMPDIR=str(self.tmp), DOCKER_HOST=f'unix://{self.tmp}/no-docker.sock')
        env.pop('DOCKER_CONTEXT', None)
        env.update(extra)
        env.update({'FAKE_OUTPUT_' + k.replace('-', '_').upper(): v for k, v in outputs.items()})
        return env

    def run_script(self, *args, **kwargs):
        result = subprocess.run(['bash', str(self.script), *args], cwd=self.root, env=self.env(**kwargs),
                                capture_output=True, text=True)
        return result, self.calls()

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def stop(self, process):
        # Registered after setUp's cleanup, so it runs before the fake docker is removed. A
        # process started in its own session is stopped with everything it started.
        try:
            if os.getpgid(process.pid) == process.pid:
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except ProcessLookupError:
            pass
        process.communicate()

    def projects(self, calls):
        return {c.split(' -p ')[1].split()[0] for c in calls if c.startswith('compose -p ')}

    def leftovers(self):
        return sorted(p.name for p in self.local.iterdir()) if self.local.exists() else []


class SmokeTests(RunnerTestCase):
    def test_smoke_uses_only_its_own_throwaway_project(self):
        result, calls = self.run_script('smoke', 'full')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('PASS: smoke-data output', result.stdout)
        self.assertIn('PASS: smoke-events output', result.stdout)
        (project,) = self.projects(calls)
        self.assertRegex(project, self.smoke_project)
        # Before starting, it checks containers, volumes and networks with that name.
        for kind in ('ps -aq', 'volume ls', 'network ls'):
            self.assertTrue(any(c.startswith(kind) and project in c for c in calls), kind)
        downs = [c for c in calls if ' down ' in f'{c} ']
        self.assertEqual(len(downs), 1, calls)
        self.assertIn('--volumes', downs[0])
        self.assertFalse(any('compose.ports.yaml' in c for c in calls), calls)
        self.assertEqual(self.leftovers(), [])

    def test_each_profile_runs_only_its_checks(self):
        for profile, expected in (('data', ['smoke-data']), ('events', ['smoke-events'])):
            self.log.unlink(missing_ok=True)
            result, calls = self.run_script('smoke', profile)
            self.assertEqual(result.returncode, 0, result.stderr)
            ran = [c.split()[-1] for c in calls if ' run --rm' in c]
            self.assertEqual(ran, expected)
            self.assertTrue(any(f'--profile {profile} up' in c for c in calls), calls)

    def test_output_drift_fails_shows_own_logs_and_still_cleans_up(self):
        outputs = {'data': (FIXTURES / 'data.expected').read_text().replace('180007', '180006')}
        result, calls = self.run_script('smoke', 'data', outputs=outputs)
        self.assertEqual(result.returncode, 1)
        self.assertIn('FAIL: smoke-data output differs', result.stderr)
        self.assertIn('+server_version_num=180006', result.stdout)
        (project,) = self.projects(calls)
        self.assertTrue(any(c.startswith(f'compose -p {project}') and ' logs ' in c
                            for c in calls), calls)
        self.assertTrue(any(' down ' in f'{c} ' and '--volumes' in c for c in calls), calls)
        self.assertEqual(self.leftovers(), [])

    def test_unhealthy_profile_fails_with_logs_and_cleans_up(self):
        result, calls = self.run_script('smoke', 'events', FAKE_UP_FAIL='1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('did not become healthy', result.stderr)
        self.assertIn('fake log line', result.stderr)
        self.assertFalse(any(' run --rm' in c for c in calls), calls)
        self.assertTrue(any(' down ' in f'{c} ' for c in calls), calls)
        self.assertEqual(self.leftovers(), [])

    def test_failing_check_command_fails_even_when_output_matches(self):
        for profile in ('data', 'events', 'full'):
            self.log.unlink(missing_ok=True)
            result, calls = self.run_script('smoke', profile, FAKE_RUN_STATUS='17')
            self.assertEqual(result.returncode, 1, profile)
            self.assertIn('exited with status 17', result.stderr)
            self.assertNotIn('PASS', result.stdout)
            self.assertTrue(any(' down ' in f'{c} ' for c in calls), calls)
            self.assertEqual(self.leftovers(), [])

    def test_failed_cleanup_is_reported_and_keeps_recovery_information(self):
        result, _ = self.run_script('smoke', 'data', FAKE_DOWN_FAIL='1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('FAIL: could not remove smoke project', result.stderr)
        self.assertIn(f'Remove it with: cd {self.root} && CIRRUS_SECRETS_DIR=', result.stderr)
        # The password stays, so the leftover stack can still be inspected or removed.
        (secret_dir,) = self.leftovers()
        self.assertTrue((self.local / secret_dir / 'postgres-password').exists())

    def test_recovery_steps_are_written_before_start_and_quoted(self):
        local = self.tmp / 'dir with space'
        result, calls = self.run_script('smoke', 'data', FAKE_DOWN_FAIL='1', CIRRUS_LOCAL_DIR=str(local))
        self.assertEqual(result.returncode, 1)
        (secret_dir,) = [p for p in local.iterdir() if p.name.startswith('smoke.')]
        recovery = (secret_dir / 'RECOVERY').read_text()
        self.assertIn(r'dir\ with\ space', recovery)
        self.assertIn('down --volumes --remove-orphans', recovery)
        self.assertIn(r'dir\ with\ space', result.stderr)
        # It existed before anything started, so an interrupted cleanup cannot lose it.
        first_up = next(i for i, c in enumerate(calls) if ' up ' in c)
        self.assertIn('RECOVERY', result.stdout.split('PASS')[0])
        self.assertGreater(first_up, 0)

    def test_no_stats_for_unrelated_containers_when_none_are_left(self):
        result, calls = self.run_script('smoke', 'data')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c.startswith('stats') for c in calls), calls)

    def test_resources_left_after_cleanup_are_reported(self):
        result, _ = self.run_script('smoke', 'data', FAKE_LEFTOVER='volume-123')
        self.assertEqual(result.returncode, 1)
        self.assertIn('could not remove smoke project', result.stderr)
        self.assertIn('volume-123', result.stderr)

    def test_failed_inventory_before_start_is_not_treated_as_empty(self):
        result, calls = self.run_script('smoke', 'data', FAKE_LIST_FAIL='before')
        self.assertEqual(result.returncode, 1)
        self.assertIn('cannot list Docker containers, volumes or networks', result.stderr)
        self.assertFalse(any(c.startswith('compose') for c in calls), calls)

    def test_failed_inventory_after_cleanup_keeps_recovery_information(self):
        result, _ = self.run_script('smoke', 'data', FAKE_LIST_FAIL='after')
        self.assertEqual(result.returncode, 1)
        self.assertIn('could not confirm', result.stderr)
        self.assertIn('listing Docker containers, volumes or networks failed', result.stderr)
        self.assertIn(f'Remove it with: cd {self.root} && CIRRUS_SECRETS_DIR=', result.stderr)
        (secret_dir,) = self.leftovers()
        self.assertTrue((self.local / secret_dir / 'postgres-password').exists())

    def test_interrupt_cleans_up_own_project(self):
        process = subprocess.Popen(['bash', str(self.script), 'smoke', 'data'], cwd=self.root,
                                   env=self.env(FAKE_UP_SLEEP='30'),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   start_new_session=True)
        self.addCleanup(self.stop, process)
        deadline = time.time() + 20
        while not any(' up ' in c for c in self.calls()) and time.time() < deadline:
            time.sleep(0.1)
        os.killpg(process.pid, signal.SIGINT)  # Ctrl-C reaches the whole process group
        _, stderr = process.communicate(timeout=60)
        self.assertNotEqual(process.returncode, 0)
        calls = self.calls()
        (project,) = self.projects(calls)
        self.assertTrue(any(c.startswith(f'compose -p {project}') and ' down ' in f'{c} '
                            for c in calls), (calls, stderr))
        self.assertEqual(self.leftovers(), [])

    def test_existing_resources_are_refused_without_changes(self):
        result, calls = self.run_script('smoke', 'data', FAKE_EXISTING='net-abc')
        self.assertEqual(result.returncode, 1)
        self.assertIn('already has containers, volumes or networks', result.stderr)
        self.assertFalse(any(c.startswith('compose') for c in calls), calls)


class BudgetAndEngineTests(RunnerTestCase):
    def test_profile_over_budget_fails_before_starting(self):
        result, calls = self.run_script('smoke', 'full', CIRRUS_PROFILE_BUDGET_MIB='1024')
        self.assertEqual(result.returncode, 1)
        self.assertIn('over the 1024 MiB budget', result.stderr)
        self.assertFalse(any(' up ' in c for c in calls), calls)

    def test_budget_cannot_be_raised_or_malformed(self):
        for value in ('8192', '0', 'abc', '4g', '-1'):
            result, calls = self.run_script('up', 'data', CIRRUS_PROFILE_BUDGET_MIB=value)
            self.assertEqual(result.returncode, 1, value)
            self.assertIn('CIRRUS_PROFILE_BUDGET_MIB must be', result.stderr, value)
            self.assertEqual(calls, [], value)

    def test_missing_or_zero_memory_limit_fails(self):
        for limit, message in ((None, 'has no valid memory limit'),
                               ('0', 'has memory limit 0'), ('lots', 'has no valid memory limit')):
            limits = dict(LIMITS, postgres=(['data', 'full'], limit))
            result, calls = self.run_script('up', 'data', limits=limits)
            self.assertEqual(result.returncode, 1, limit)
            self.assertIn(f'service postgres {message}', result.stderr)
            self.assertFalse(any(' up ' in c for c in calls), calls)

    def test_host_check_container_is_counted(self):
        limits = dict(LIMITS, **{'smoke-kafka-host': (['smoke'], '3758096384')})
        result, _ = self.run_script('smoke', 'events', limits=limits)
        self.assertEqual(result.returncode, 1)
        self.assertIn('over the 4096 MiB budget', result.stderr)

    def test_services_left_running_by_another_profile_are_counted(self):
        # make up-data, then make up-events: PostgreSQL keeps running next to Kafka.
        result, calls = self.run_script('up', 'events', FAKE_RUNNING_SERVICES='postgres',
                                        CIRRUS_PROFILE_BUDGET_MIB='1500')
        self.assertEqual(result.returncode, 1)
        self.assertIn('1920 MiB', result.stderr)
        self.assertIn('already running: postgres', result.stdout)
        self.assertFalse(any(' up ' in f'{c} ' for c in calls), calls)

        result, _ = self.run_script('up', 'events', CIRRUS_PROFILE_BUDGET_MIB='1500')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('1408 MiB', result.stdout)

        self.log.unlink()
        result, calls = self.run_script('up', 'events', FAKE_RUNNING_FAIL='1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('cannot list the running services', result.stderr)
        self.assertFalse(any(' up ' in f'{c} ' for c in calls), calls)

    def test_paused_services_are_counted(self):
        # make up-data, docker pause, then make up-events: the paused PostgreSQL keeps its
        # memory, so with the host-check allowance the start needs 1920 MiB and is refused.
        result, calls = self.run_script('up', 'events', FAKE_PAUSED_SERVICES='postgres',
                                        CIRRUS_PROFILE_BUDGET_MIB='1500')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('1920 MiB', result.stderr)
        self.assertIn('already running: postgres', result.stdout)
        self.assertFalse(any(' up ' in f'{c} ' for c in calls), calls)
        listing = next(c for c in calls if '--services' in c)
        for status in ('running', 'paused', 'restarting'):
            self.assertIn(f'--status {status}', listing)

    def test_oversized_or_invalid_numbers_are_refused_before_docker(self):
        cases = [('CIRRUS_PROFILE_BUDGET_MIB', v) for v in
                 ('99999999999999999999', '9223372036854775808', '00004096', '4097', '0', '-1', '1e3')]
        cases += [(name, v) for name in ('CIRRUS_WAIT_TIMEOUT', 'CIRRUS_LOCK_TIMEOUT')
                  for v in ('99999999999999999999', '0', '86401', '1.5')]
        # Set but empty is an error too, not a silent fallback to the default.
        cases += [('CIRRUS_PROFILE_BUDGET_MIB', ''), ('CIRRUS_WAIT_TIMEOUT', ''), ('CIRRUS_LOCK_TIMEOUT', '')]
        for name, value in cases:
            self.log.unlink(missing_ok=True)
            result, calls = self.run_script('up', 'data', **{name: value})
            self.assertEqual(result.returncode, 1, (name, value, result.stderr))
            self.assertIn(name, result.stderr)
            self.assertEqual(calls, [], (name, value))
        result, _ = self.run_script('up', 'data', CIRRUS_PROFILE_BUDGET_MIB='0896')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_concurrent_starts_are_serialized_so_the_budget_sees_both(self):
        # make up-data and make up-events at the same time, with a 1500 MiB cap: once one has
        # started, the other must count it and be refused.
        state = self.tmp / 'running'
        env = self.env(FAKE_STATE=str(state), FAKE_UP_SLEEP='1', CIRRUS_PROFILE_BUDGET_MIB='1500')
        processes = [subprocess.Popen(['bash', str(self.script), 'up', profile], cwd=self.root, env=env,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                     for profile in ('data', 'events')]
        for process in processes:
            self.addCleanup(self.stop, process)
        results = [process.communicate(timeout=60) + (process.returncode,) for process in processes]
        codes = sorted(code for _, _, code in results)
        self.assertEqual(codes, [0, 1], results)
        self.assertTrue(any('over the 1500 MiB budget' in err for _, err, _ in results), results)
        ups = [c for c in self.calls() if ' up --detach' in c]
        self.assertEqual(len(ups), 1, ups)

    def parallel_ups(self, per_process_env, pass_fds=(), close_after_start=()):
        # make up-data and make up-events at the same time with a 1500 MiB cap: once one has
        # started, the other must count it and be refused, whatever each one's environment.
        state = Path(tempfile.mkdtemp(dir=self.tmp)) / 'running'
        self.log.unlink(missing_ok=True)
        processes = []
        for profile, extra in zip(('data', 'events'), per_process_env):
            env = self.env(FAKE_STATE=str(state), FAKE_UP_SLEEP='1', CIRRUS_PROFILE_BUDGET_MIB='1500',
                           **extra)
            processes.append(subprocess.Popen(['bash', str(self.script), 'up', profile], cwd=self.root, env=env,
                                              pass_fds=pass_fds, stdout=subprocess.PIPE,
                                              stderr=subprocess.PIPE, text=True))
        for fd in close_after_start:
            os.close(fd)
        for process in processes:
            self.addCleanup(self.stop, process)
        results = [process.communicate(timeout=60) + (process.returncode,) for process in processes]
        self.assertEqual(sorted(code for _, _, code in results), [0, 1], results)
        ups = [c for c in self.calls() if ' up --detach' in c]
        self.assertEqual(len(ups), 1, ups)

    def test_starts_with_different_local_or_temporary_dirs_are_still_serialized(self):
        # Same checkout, so the same Compose project: the lock depends on neither
        # CIRRUS_LOCAL_DIR nor TMPDIR.
        dirs = []
        for name in ('one', 'two'):
            (self.tmp / f'tmp-{name}').mkdir()
            dirs.append({'CIRRUS_LOCAL_DIR': str(self.tmp / name), 'TMPDIR': str(self.tmp / f'tmp-{name}')})
        self.parallel_ups(dirs)

    def test_lock_cannot_be_skipped_by_setting_the_internal_variable(self):
        # The re-executed script proves it holds the lock; an exported variable alone does not.
        for fd in ('0', '1', '2'):
            with self.subTest(fd=fd):
                self.parallel_ups([{'CIRRUS_UP_LOCK_FD': fd}, {'CIRRUS_UP_LOCK_FD': fd}])
        # A handle on some other regular file can be locked, but it is not the lock file.
        others = [os.open(self.tmp / f'other-{n}', os.O_CREAT | os.O_RDWR, 0o600) for n in (1, 2)]
        for fd in others:
            self.addCleanup(os.close, fd)
        self.parallel_ups([{'CIRRUS_UP_LOCK_FD': str(fd)} for fd in others], pass_fds=others)
        self.parallel_ups([{'CIRRUS_UP_LOCK_HELD': str(self.root)}, {'CIRRUS_UP_LOCK_HELD': str(self.root)}])

    def lock_file(self):
        lock_dir = Path(f'/tmp/cirrus-compose-{os.geteuid()}')
        lock_dir.mkdir(mode=0o700, exist_ok=True)
        return lock_dir / f'{self.dev_project}.up.lock'

    def test_one_lock_handle_shared_by_two_starts_does_not_let_both_in(self):
        # flock belongs to the open file description, so a handle shared by two processes would
        # count as held by both. Each start must take the lock itself.
        shared = os.open(self.lock_file(), os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, shared)
        self.parallel_ups([{'CIRRUS_UP_LOCK_FD': str(shared)}] * 2, pass_fds=(shared,))

    def test_a_locked_handle_handed_to_two_starts_does_not_block_them(self):
        # The caller takes the lock, hands its locked handle to two starts and closes its own
        # copy. Each start must close the copy it inherited before waiting; otherwise each copy
        # keeps the lock held and both starts wait for each other forever.
        shared = os.open(self.lock_file(), os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(shared, fcntl.LOCK_EX)
        self.parallel_ups([{}, {}], pass_fds=(shared,), close_after_start=(shared,))

    def test_a_locked_handle_kept_by_a_parent_is_refused_not_waited_on(self):
        # As through make: a parent process of each start keeps its copy of the locked handle,
        # and the start cannot close it. No running start is named in the lock file, so each
        # start stops with a clear error after a few seconds instead of waiting forever.
        lock_file = self.lock_file()
        lock_file.write_text('')
        shared = os.open(lock_file, os.O_RDWR)
        fcntl.flock(shared, fcntl.LOCK_EX)
        processes = [subprocess.Popen(['bash', '-c', f'bash {self.script} up {profile}; exit $?'], cwd=self.root,
                                      env=self.env(), pass_fds=(shared,), stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True, start_new_session=True)
                     for profile in ('data', 'events')]
        os.close(shared)
        for process in processes:
            self.addCleanup(self.stop, process)
        started = time.monotonic()
        for process in processes:
            _, stderr = process.communicate(timeout=60)
            self.assertEqual(process.returncode, 1, stderr)
            self.assertIn('is held, but not by a running start', stderr)
        self.assertLess(time.monotonic() - started, 30)
        self.assertFalse(any(' up ' in f'{c} ' for c in self.calls()), self.calls())

    def test_a_copied_or_stale_lock_token_does_not_let_both_in(self):
        # Whatever a caller exports, only the process that took the lock may skip taking it.
        self.parallel_ups([{'CIRRUS_UP_LOCK_TOKEN': 'copied'}] * 2)
        self.lock_file().write_text(f'{os.getpid()} stale\n')
        self.parallel_ups([{'CIRRUS_UP_LOCK_TOKEN': 'stale'}] * 2)

    def start_as(self, shell, **extra):
        # Runs profile.sh through `exec`, so it keeps the process ID the shell code sees as $$.
        process = subprocess.Popen(['bash', '-c', shell + f'; exec bash {self.script} up data'], cwd=self.root,
                                   env=self.env(**extra), stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, process)
        return process

    def test_the_right_process_id_with_a_wrong_token_does_not_skip_the_lock(self):
        # The file names this very process, but not with the token it was given: it must not
        # skip the lock. The lock is held by this test, which is no start, so it stops.
        lock_file = self.lock_file()
        holder = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, holder)
        fcntl.flock(holder, fcntl.LOCK_EX)
        process = self.start_as(f'echo "$$ other" > {lock_file}', CIRRUS_UP_LOCK_TOKEN='mine')
        _, stderr = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 1, stderr)
        self.assertIn('is held, but not by a running start', stderr)
        self.assertFalse(any(' up ' in f'{c} ' for c in self.calls()), self.calls())

    def test_a_live_process_that_did_not_take_the_lock_is_not_waited_on(self):
        # A wrapper keeps a locked handle, and the file names a process that is running but
        # did not take the lock: an unrelated process, or one that got a finished start's ID.
        # Its start time does not match, so the start stops within a bounded time, before Docker.
        lock_file = self.lock_file()
        records = {
            'unrelated live process': f'{os.getpid()} token\n',
            'reused process ID': f'{os.getpid()} token 0\n',
            'another live process': '1 token 0\n',
        }
        for name, record in records.items():
            with self.subTest(name):
                self.log.unlink(missing_ok=True)
                lock_file.write_text(record)
                shared = os.open(lock_file, os.O_RDWR)
                fcntl.flock(shared, fcntl.LOCK_EX)
                process = subprocess.Popen(['bash', '-c', f'bash {self.script} up data; exit $?'],
                                           cwd=self.root, env=self.env(), pass_fds=(shared,),
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                           start_new_session=True)
                os.close(shared)
                self.addCleanup(self.stop, process)
                started = time.monotonic()
                _, stderr = process.communicate(timeout=60)
                self.assertEqual(process.returncode, 1, stderr)
                self.assertIn('is held, but not by a running start', stderr)
                self.assertLess(time.monotonic() - started, 30)
                self.assertFalse(any(' up ' in f'{c} ' for c in self.calls()), self.calls())

    def test_a_live_process_named_with_its_start_time_but_not_holding_the_lock_is_bounded(self):
        # The record names a running process with its real start time, but that process never
        # took the lock: a wrapper keeps the locked handle. The record cannot tell this apart
        # from a genuine start, so the wait deadline stops the start, before any Docker call.
        lock_file = self.lock_file()
        bystander = subprocess.Popen(['sleep', '120'])
        self.addCleanup(self.stop, bystander)
        lock_file.write_text(f'{bystander.pid} token {started_at(bystander.pid)}\n')
        shared = os.open(lock_file, os.O_RDWR)
        fcntl.flock(shared, fcntl.LOCK_EX)
        process = subprocess.Popen(['bash', '-c', f'bash {self.script} up data; exit $?'],
                                   cwd=self.root, env=self.env(CIRRUS_LOCK_TIMEOUT='3'),
                                   pass_fds=(shared,), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, start_new_session=True)
        os.close(shared)
        self.addCleanup(self.stop, process)
        started = time.monotonic()
        _, stderr = process.communicate(timeout=60)
        elapsed = time.monotonic() - started
        self.assertEqual(process.returncode, 1, stderr)
        self.assertIn('is still held after 3 s', stderr)
        # It was the deadline, not the check of the named process, that stopped it.
        self.assertNotIn('not by a running start', stderr)
        self.assertGreaterEqual(elapsed, 3)
        self.assertLess(elapsed, 30)
        self.assertEqual(self.calls(), [])

    def test_release_after_deadline_refuses_before_docker(self):
        with self.lock_file().open('a+') as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            waiter = subprocess.Popen(['bash', str(self.script), 'up', 'data'], cwd=self.root,
                                      env=self.env(CIRRUS_LOCK_TIMEOUT='1'), text=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.addCleanup(self.stop, waiter)
            self.assertTrue(select.select([waiter.stderr], [], [], 15)[0])
            self.assertIn('waiting for another', waiter.stderr.readline())
            waiter.send_signal(signal.SIGSTOP)
            try:
                time.sleep(1.2)
                fcntl.flock(holder, fcntl.LOCK_UN)
            finally:
                waiter.send_signal(signal.SIGCONT)
            _, error = waiter.communicate(timeout=15)
        self.assertEqual(waiter.returncode, 1, error)
        self.assertIn('after 1 s', error)
        self.assertEqual(self.calls(), [])

    def test_migration_only_logs_in_to_its_own_probe_with_a_network_address(self):
        guide = (ROOT / 'infrastructure/compose/README.md').read_text()
        step = guide.split('3. Check that the old database', 1)[1].split('```sh', 1)[1].split('```', 1)[0]
        shell = """
docker() {
    echo "$*" >> "$FAKE_LOG"
    case "$1" in
        run) [ "$failure" != run ] && echo test-probe ;;
        inspect) [ "$failure" != inspect ] ;;
        *) return 0 ;;
    esac
}
"""
        for failure in ('run', 'inspect', 'empty-address'):
            with self.subTest(failure=failure):
                self.log.unlink(missing_ok=True)
                result = subprocess.run(['bash', '-c', shell + step], cwd=self.root,
                                        env=self.env(failure=failure), capture_output=True, text=True, timeout=5)
                self.assertNotIn('old database check: ok', result.stdout)
                calls = self.calls()
                self.assertTrue(calls[0].startswith('run '))
                if failure == 'run':
                    self.assertEqual(len(calls), 1)
                else:
                    self.assertFalse(any(c.startswith('exec -i ') for c in calls), calls)
                    self.assertEqual(calls[-2:], ['stop test-probe', 'rm -v test-probe'])

    def test_health_timeout_with_leading_zero_is_decimal(self):
        for value in ('08', '010'):
            with self.subTest(value=value):
                result, calls = self.run_script('up', 'data', CIRRUS_WAIT_TIMEOUT=value)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(any(c.endswith(f'--wait-timeout {int(value)}') for c in calls), calls)

    def test_a_start_waits_no_longer_than_the_lock_timeout(self):
        # Even a genuine start is waited for only up to the deadline; the second start then
        # stops before Docker and the first finishes normally.
        first = subprocess.Popen(['bash', str(self.script), 'up', 'data'], cwd=self.root,
                                 env=self.env(FAKE_UP_SLEEP='8'), stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, first)
        deadline = time.monotonic() + 30
        while not any(' up --detach' in c for c in self.calls()):
            self.assertLess(time.monotonic(), deadline, 'the first start never reached up')
            time.sleep(0.1)
        calls_before = len(self.calls())
        second = subprocess.run(['bash', str(self.script), 'up', 'events'], cwd=self.root,
                                env=self.env(CIRRUS_LOCK_TIMEOUT='2'), capture_output=True,
                                text=True, timeout=60)
        self.assertEqual(second.returncode, 1, second.stderr)
        self.assertIn('is still held after 2 s', second.stderr)
        self.assertEqual(len(self.calls()), calls_before)
        _, first_err = first.communicate(timeout=60)
        self.assertEqual(first.returncode, 0, first_err)
        self.assertEqual(len([c for c in self.calls() if ' up --detach' in c]), 1)

    def test_a_start_holding_the_lock_longer_than_five_seconds_is_waited_for(self):
        # A genuine start that is still running is waited for, however long it takes, and the
        # waiting start proceeds once it has finished.
        env = self.env(FAKE_UP_SLEEP='8')
        first = subprocess.Popen(['bash', str(self.script), 'up', 'data'], cwd=self.root, env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, first)
        deadline = time.monotonic() + 30
        while not any(' up --detach' in c for c in self.calls()):
            self.assertLess(time.monotonic(), deadline, 'the first start never reached up')
            time.sleep(0.1)
        second = subprocess.Popen(['bash', str(self.script), 'up', 'events'], cwd=self.root, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, second)
        _, first_err = first.communicate(timeout=60)
        self.assertEqual(first.returncode, 0, first_err)
        # The second start did not give up while the first held the lock for 8 s.
        self.assertIsNone(second.poll())
        _, second_err = second.communicate(timeout=60)
        self.assertEqual(second.returncode, 0, second_err)
        self.assertIn('waiting for another make up-*', second_err)
        ups = [c for c in self.calls() if ' up --detach' in c]
        self.assertEqual(len(ups), 2, ups)

    NESTED = ('DevStackTests.test_relative_local_dir_is_refused_before_docker',
              'BudgetAndEngineTests.test_a_locked_handle_kept_by_a_parent_is_refused_not_waited_on',
              'BudgetAndEngineTests.test_a_copied_or_stale_lock_token_does_not_let_both_in')

    def test_runner_tests_never_touch_the_checkout_they_run_from(self):
        # The relative-directory and lock-record tests run from a disposable outer checkout
        # that stands in for the developer's: it has a relative-local directory with a sentinel
        # file, and its start lock is really held, with a record, as by a running start. After
        # the tests pass, and after they fail, all of it is exactly as it was. Nothing here
        # touches the real checkout or its lock.
        outer = self.tmp / 'outer'
        for part in (*CHECKOUT_FILES, 'tests/test_compose_profiles.py'):
            source = ROOT / part
            (shutil.copytree if source.is_dir() else shutil.copy)(source, outer / part)
        sentinel = outer / 'relative-local/sentinel'
        sentinel.parent.mkdir()
        sentinel.write_text('keep\n')
        outer_lock = self.lock_path('cirrus-' + hashlib.sha256(str(outer).encode()).hexdigest()[:8])
        outer_lock.parent.mkdir(mode=0o700, exist_ok=True)
        held = os.open(outer_lock, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        self.addCleanup(outer_lock.unlink, missing_ok=True)
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX)
        os.write(held, f'{os.getpid()} active-holder {started_at(os.getpid())}\n'.encode())

        def snapshot():
            return (sorted(p.relative_to(outer / 'relative-local').as_posix()
                           for p in (outer / 'relative-local').rglob('*')),
                    sentinel.read_bytes(), outer_lock.read_bytes(), os.stat(outer_lock).st_ino)
        before = snapshot()
        self.assertEqual(before[3], os.fstat(held).st_ino)
        # In "fail" mode each nested test fails at its first assertEqual, which comes after it
        # has run the script, so its cleanup runs after a failure.
        runner = textwrap.dedent('''\
            import sys, unittest
            sys.path.insert(0, 'tests')
            import test_compose_profiles as m
            if sys.argv[1] == 'fail':
                m.RunnerTestCase.assertEqual = lambda self, *args, **kwargs: self.fail('forced failure')
            suite = unittest.defaultTestLoader.loadTestsFromNames(sys.argv[2:], m)
            result = unittest.TextTestRunner(verbosity=2).run(suite)
            print('RESULT', result.testsRun, len(result.failures) + len(result.errors))
            ''')
        for mode, failed in (('pass', 0), ('fail', len(self.NESTED))):
            with self.subTest(mode):
                nested = subprocess.run([sys.executable, '-c', runner, mode, *self.NESTED], cwd=outer,
                                        env=dict(os.environ, TMPDIR=str(self.tmp)),
                                        capture_output=True, text=True, timeout=300)
                self.assertIn(f'RESULT {len(self.NESTED)} {failed}', nested.stdout, nested.stderr)
                self.assertEqual(snapshot(), before)
                # The lock is still the one this test holds: no other handle can take it.
                probe = os.open(outer_lock, os.O_RDWR)
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os.close(probe)

    def test_a_restarted_start_whose_lock_file_changed_stops(self):
        process = self.start_as(f'echo "$$ other" > {self.lock_file()}; export CIRRUS_UP_LOCK_PID=$$',
                                CIRRUS_UP_LOCK_TOKEN='mine')
        _, stderr = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 1, stderr)
        self.assertIn('changed while this start held it', stderr)
        self.assertEqual(self.calls(), [])

    def test_an_unlocked_handle_on_the_lock_file_does_not_count_as_holding_it(self):
        # Another start holds the lock; this one is handed a second, unlocked handle on the same
        # file. It must wait for the lock instead of starting.
        lock_dir = Path(f'/tmp/cirrus-compose-{os.geteuid()}')
        lock_dir.mkdir(mode=0o700, exist_ok=True)
        lock_file = lock_dir / f'{self.dev_project}.up.lock'
        holder = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, holder)
        fcntl.flock(holder, fcntl.LOCK_EX)
        lock_file.write_text(f'{os.getpid()} holder\n')
        handle = os.open(lock_file, os.O_RDWR)
        self.addCleanup(os.close, handle)
        process = subprocess.Popen(['bash', str(self.script), 'up', 'data'], cwd=self.root, pass_fds=(handle,),
                                   env=self.env(CIRRUS_UP_LOCK_FD=str(handle)),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, process)
        time.sleep(2)
        self.assertIsNone(process.poll())
        self.assertFalse(any(' up ' in f'{c} ' for c in self.calls()), self.calls())
        fcntl.flock(holder, fcntl.LOCK_UN)
        _, stderr = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertIn('waiting for another make up-*', stderr)

    def test_lock_directory_open_to_others_is_refused(self):
        # The lock directory is fixed in the script; a copy of the script next to it (same
        # checkout root) points it at a test directory.
        base = self.tmp / 'lockbase'
        lock_dir = base / f'cirrus-compose-{os.geteuid()}'
        lock_dir.mkdir(parents=True, mode=0o700)
        lock_dir.chmod(0o777)
        text = self.script.read_text()
        self.assertEqual(text.count('LOCK_BASE=/tmp\n'), 1)
        copy = self.script.with_name(f'.test-profile-{os.getpid()}.sh')
        copy.write_text(text.replace('LOCK_BASE=/tmp\n', f'LOCK_BASE={base}\n'))
        self.addCleanup(copy.unlink)
        result = subprocess.run(['bash', str(copy), 'up', 'data'], cwd=self.root, env=self.env(),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('must be a directory owned by you with mode 0700', result.stderr)
        self.assertEqual(self.calls(), [])

    def test_old_or_unreachable_docker_engine_is_refused(self):
        for version, message in (('27.5.1', 'too old'), ('', 'cannot read')):
            result, calls = self.run_script('up', 'data', FAKE_SERVER_VERSION=version)
            self.assertEqual(result.returncode, 1, version)
            self.assertIn(message, result.stderr)
            self.assertFalse(any(c.startswith('compose') for c in calls), calls)


class DevStackTests(RunnerTestCase):
    def test_up_and_down_use_this_checkouts_project_and_keep_the_database(self):
        result, calls = self.run_script('up', 'data')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.projects(calls), {self.dev_project})
        self.assertIn(f'{self.dev_project}_postgres-data', result.stdout)
        ups = [c for c in calls if ' up ' in c]
        self.assertEqual(len(ups), 1)
        self.assertIn('compose.ports.yaml', ups[0])
        self.assertIn('--profile data', ups[0])
        secret = self.local / self.dev_project / 'dev/postgres-password'
        self.assertGreaterEqual(len(secret.read_text().strip()), 32)
        self.assertEqual(secret.parent.stat().st_mode & 0o777, 0o700)

        self.log.unlink()
        result, calls = self.run_script('down')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.projects(calls), {self.dev_project})
        # Anonymous volumes (Kafka's) go with the containers; the named volume stays.
        removes = [c for c in calls if ' rm ' in c]
        self.assertEqual(len(removes), 1)
        self.assertIn('--volumes', removes[0])
        downs = [c for c in calls if ' down' in c]
        self.assertEqual(len(downs), 1)
        self.assertNotIn('--volumes', downs[0])

    def info(self, **extra):
        result, calls = self.run_script('info', **extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(c.startswith('compose') for c in calls), calls)
        return dict(line.split('=', 1) for line in result.stdout.splitlines())

    def test_info_names_this_checkouts_volume_and_password_directory(self):
        info = self.info()
        self.assertEqual(info['project'], self.dev_project)
        self.assertEqual(info['volume'], f'{self.dev_project}_postgres-data')
        self.assertEqual(info['volume_exists'], 'no')
        self.assertEqual(info['secrets_dir'], str(self.local / self.dev_project / 'dev'))
        self.assertEqual(info['legacy_password'], str(self.local / 'dev/postgres-password'))
        self.assertEqual(self.info(FAKE_VOLUME_EXISTS='1')['volume_exists'], 'yes')
        self.assertFalse(self.local.exists(), 'info must not create anything')

    def test_info_without_local_dir_override_uses_the_checkout(self):
        env = self.env()
        del env['CIRRUS_LOCAL_DIR']
        result = subprocess.run(['bash', str(self.script), 'info'], cwd=self.root, env=env,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        info = dict(line.split('=', 1) for line in result.stdout.splitlines())
        self.assertEqual(info['secrets_dir'], str(self.root / '.local/compose/dev'))
        self.assertEqual(info['legacy_password'], str(self.root / '.local/compose/dev/postgres-password'))

    def test_down_never_creates_a_password(self):
        result, _ = self.run_script('down')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.local / self.dev_project / 'dev/postgres-password').exists())

    def test_existing_password_is_kept(self):
        self.run_script('up', 'data')
        secret = self.local / self.dev_project / 'dev/postgres-password'
        first = secret.read_text()
        self.run_script('up', 'data', FAKE_VOLUME_EXISTS='1')
        self.assertEqual(secret.read_text(), first)

    def test_missing_password_with_existing_database_is_refused(self):
        result, calls = self.run_script('up', 'data', FAKE_VOLUME_EXISTS='1')
        self.assertEqual(result.returncode, 1)
        self.assertIn(f'volume {self.dev_project}_postgres-data exists', result.stderr)
        self.assertFalse((self.local / self.dev_project / 'dev/postgres-password').exists())
        self.assertFalse(any(' up ' in c for c in calls), calls)

    def test_failed_volume_check_never_creates_a_password(self):
        result, calls = self.run_script('up', 'data', FAKE_INSPECT_ERROR='permission denied')
        self.assertEqual(result.returncode, 1)
        self.assertIn('cannot check whether volume', result.stderr)
        self.assertFalse((self.local / self.dev_project / 'dev/postgres-password').exists())
        self.assertFalse(any(' up ' in f'{c} ' for c in calls), calls)

    def test_shared_local_dir_gives_each_checkout_its_own_password(self):
        other = self.tmp / 'other-clone'
        (other / 'scripts/compose').mkdir(parents=True)
        shutil.copy(self.script, other / 'scripts/compose/profile.sh')
        other_project = 'cirrus-' + hashlib.sha256(str(other).encode()).hexdigest()[:8]
        self.addCleanup(self.lock_path(other_project).unlink, missing_ok=True)
        result, _ = self.run_script('up', 'data')
        self.assertEqual(result.returncode, 0, result.stderr)
        result = subprocess.run(['bash', str(other / 'scripts/compose/profile.sh'), 'up', 'data'],
                                cwd=other, env=self.env(), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        mine = self.local / self.dev_project / 'dev/postgres-password'
        theirs = self.local / other_project / 'dev/postgres-password'
        self.assertNotEqual(mine.read_text(), theirs.read_text())
        self.assertFalse((self.local / 'dev').exists())

    def test_older_shared_password_is_pointed_to_not_replaced(self):
        legacy = self.local / 'dev/postgres-password'
        legacy.parent.mkdir(parents=True)
        legacy.write_text('older\n')
        result, calls = self.run_script('up', 'data', FAKE_VOLUME_EXISTS='1')
        self.assertEqual(result.returncode, 1)
        self.assertIn(f'older shared file {legacy}', result.stderr)
        self.assertFalse((self.local / self.dev_project / 'dev/postgres-password').exists())
        self.assertEqual(legacy.read_text(), 'older\n')
        self.assertFalse(any(' up ' in f'{c} ' for c in calls), calls)

    def test_running_first_version_stack_is_refused(self):
        result, calls = self.run_script('up', 'events', FAKE_LEGACY_RUNNING='abc123')
        self.assertEqual(result.returncode, 1)
        self.assertIn('docker compose -p cirrus down', result.stderr)
        self.assertFalse(any(' up ' in f'{c} ' for c in calls), calls)

    def test_first_version_database_is_never_silently_replaced(self):
        result, calls = self.run_script('up', 'data', FAKE_LEGACY_VOLUME='1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('found cirrus_postgres-data', result.stderr)
        self.assertIn('Moving from the first version', result.stderr)
        self.assertFalse(any(' up ' in f'{c} ' for c in calls), calls)
        self.assertFalse(any(c.startswith('volume rm') for c in calls), calls)
        # Explicit choice to leave it alone; events never uses the database.
        for args, extra in ((('up', 'data'), {'CIRRUS_LEGACY_VOLUME': 'keep'}), (('up', 'events'), {})):
            result, _ = self.run_script(*args, FAKE_LEGACY_VOLUME='1', **extra)
            self.assertEqual(result.returncode, 0, (args, result.stderr))
        # Once this checkout has its own database, the old volume no longer blocks.
        result, _ = self.run_script('up', 'data', FAKE_LEGACY_VOLUME='1', FAKE_VOLUME_EXISTS='1')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_empty_or_invalid_password_file_is_refused_unchanged(self):
        secret = self.local / self.dev_project / 'dev/postgres-password'
        secret.parent.mkdir(parents=True, mode=0o700)
        for content in ('', '\n', 'two\nlines\n', ' padded \n', '\0\n', 'pass\0word\n', 'pass\x1bword\n',
                        # trailing control characters that str.splitlines() would drop
                        'pass\x0b', 'pass\x1e\n', 'pass\r\n', 'pass\x85', 'pass\u2028\n'):
            secret.write_bytes(content.encode())
            for volume in ('', '1'):
                self.log.unlink(missing_ok=True)
                result, calls = self.run_script('up', 'data', FAKE_VOLUME_EXISTS=volume)
                self.assertEqual(result.returncode, 1, (content, volume, result.stderr))
                self.assertEqual(secret.read_bytes(), content.encode())
                self.assertFalse(any(' up ' in f'{c} ' for c in calls), calls)
                self.assertFalse(any(c.startswith('volume rm') for c in calls), calls)

    def test_concurrent_starts_share_one_password(self):
        processes = [subprocess.Popen(['bash', str(self.script), 'up', 'data'], cwd=self.root,
                                      env=self.env(), stdout=subprocess.DEVNULL,
                                      stderr=subprocess.PIPE, text=True) for _ in range(4)]
        for process in processes:
            self.addCleanup(self.stop, process)
        for process in processes:
            _, stderr = process.communicate(timeout=60)
            self.assertEqual(process.returncode, 0, stderr)
        files = list((self.local / self.dev_project / 'dev').iterdir())
        self.assertEqual([f.name for f in files], ['postgres-password'])

    def test_kafka_host_check_compares_output(self):
        result, calls = self.run_script('check-kafka-host')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('PASS: smoke-kafka-host output', result.stdout)
        self.assertTrue(any(c.startswith(f'compose -p {self.dev_project}') and
                            c.endswith('run --rm --no-deps -T smoke-kafka-host') for c in calls))

        result, _ = self.run_script('check-kafka-host', outputs={'kafka-host': ''})
        self.assertEqual(result.returncode, 1)
        self.assertIn('FAIL: smoke-kafka-host output differs', result.stderr)

    def test_parallel_kafka_host_checks_run_one_at_a_time(self):
        # The budget reserves room for one host-check client, so two checks must not overlap.
        runs = self.tmp / 'runs'
        env = self.env(FAKE_RUNS=str(runs), FAKE_RUN_SLEEP='1')
        processes = [subprocess.Popen(['bash', str(self.script), 'check-kafka-host'], cwd=self.root, env=env,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                     for _ in range(2)]
        for process in processes:
            self.addCleanup(self.stop, process)
        for process in processes:
            _, stderr = process.communicate(timeout=60)
            self.assertEqual(process.returncode, 0, stderr)
        events = [line.split()[0] for line in runs.read_text().splitlines()]
        self.assertEqual(events, ['start', 'end', 'start', 'end'])

    def test_host_check_topic_is_random_per_run(self):
        # Each run is a new container, where the shell's process ID is always the same.
        text = (self.root / 'infrastructure/compose/smoke/kafka-host.sh').read_text()
        topic = next(line for line in text.splitlines() if line.startswith('TOPIC='))
        self.assertIn('/proc/sys/kernel/random/uuid', topic)
        self.assertNotIn('$$', topic)

    def test_relative_local_dir_is_refused_before_docker(self):
        self.addCleanup(shutil.rmtree, self.root / 'relative-local', True)
        for action in (['up', 'data'], ['down'], ['smoke', 'data'], ['info']):
            self.log.unlink(missing_ok=True)
            result, calls = self.run_script(*action, CIRRUS_LOCAL_DIR='relative-local')
            self.assertEqual(result.returncode, 1, action)
            self.assertIn('CIRRUS_LOCAL_DIR must be an absolute path', result.stderr)
            self.assertEqual(calls, [], action)
        self.assertFalse((self.root / 'relative-local').exists())

    def test_kafka_host_check_fails_when_the_command_fails(self):
        result, _ = self.run_script('check-kafka-host', FAKE_RUN_STATUS='17')
        self.assertEqual(result.returncode, 1)
        self.assertIn('smoke-kafka-host exited with status 17', result.stderr)
        self.assertNotIn('PASS', result.stdout)

    def ignore_chmod(self):
        """Simulate a filesystem that ignores permissions: every chmod leaves 0777."""
        fake = self.tmp / 'bin/chmod'
        fake.write_text('#!/bin/sh\nfor last; do :; done\nexec /bin/chmod 777 "$last"\n')
        fake.chmod(0o755)

    def test_password_directory_that_cannot_be_private_is_refused(self):
        self.ignore_chmod()
        for args in (('up', 'data'), ('smoke', 'data')):
            self.log.unlink(missing_ok=True)
            result, calls = self.run_script(*args)
            self.assertEqual(result.returncode, 1, args)
            self.assertIn('has mode 0777', result.stderr)
            self.assertIn('CIRRUS_LOCAL_DIR', result.stderr)
            self.assertFalse(any(' up ' in f'{c} ' for c in calls), calls)
            self.assertEqual(list(self.local.rglob('postgres-password')), [])

    def test_password_file_writable_by_others_is_refused(self):
        secret = self.local / self.dev_project / 'dev/postgres-password'
        secret.parent.mkdir(parents=True, mode=0o700)
        secret.write_text('kept\n')
        secret.chmod(0o666)
        result, calls = self.run_script('up', 'data')
        self.assertEqual(result.returncode, 1)
        self.assertIn('postgres-password has mode 0666', result.stderr)
        self.assertFalse(any(' up ' in f'{c} ' for c in calls), calls)

    def test_kafka_host_check_needs_running_kafka(self):
        result, calls = self.run_script('check-kafka-host', FAKE_KAFKA_RUNNING='')
        self.assertEqual(result.returncode, 1)
        self.assertIn('make up-events', result.stderr)
        self.assertFalse(any(' run --rm' in c for c in calls), calls)

    def test_unknown_profile_or_action_is_rejected(self):
        for args in (('up', 'all'), ('smoke',), ('start', 'data'), ('down', 'data'),
                     ('check-kafka-host', 'events')):
            result, calls = self.run_script(*args)
            self.assertEqual(result.returncode, 2, args)
            self.assertEqual(calls, [], args)


class PasswordFailureTests(RunnerTestCase):
    def setUp(self):
        super().setUp()
        self.secret = self.local / self.dev_project / 'dev/postgres-password'
        self.secret.parent.mkdir(parents=True, mode=0o700)

    def fault(self, source):
        """Inject a fault only into the runner's password subprocess."""
        # Isolate each injection so Python cannot reuse bytecode from another subtest.
        source_dir = Path(tempfile.mkdtemp(dir=self.tmp))
        (source_dir / 'sitecustomize.py').write_text(
            'import os, secrets, sys, tempfile\n'
            'if sys.argv[0] in ("-", "-c") and sys.argv[1:2] == [os.environ["TEST_SECRET_FILE"]]:\n'
            '    def injected_failure(*args, **kwargs):\n'
            '        raise PermissionError(13, "synthetic private error detail")\n'
            + textwrap.indent(textwrap.dedent(source).strip(), '    ') + '\n'
        )
        return {'PYTHONPATH': str(source_dir), 'TEST_SECRET_FILE': str(self.secret)}

    def assert_stops(self, message, **env):
        result, calls = self.run_script('up', 'data', **env)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stderr, f'FAIL: {message}\n')
        self.assertFalse(any(' up ' in f' {call} ' for call in calls), calls)

    def assert_existing_failure(self, message, **env):
        self.secret.write_bytes(b'kept\n')
        self.secret.chmod(0o644)
        self.assert_stops(message, **env)
        self.assertEqual(self.secret.read_bytes(), b'kept\n')
        self.assertEqual(self.secret.stat().st_mode & 0o777, 0o644)
        self.assertEqual(list(self.secret.parent.iterdir()), [self.secret])

    def assert_creation_failure(self, message, source):
        self.assert_stops(message, **self.fault(source))
        self.assertEqual(list(self.secret.parent.iterdir()), [])

    def test_permission_inspection_failures_preserve_existing_password(self):
        # The directory and the file are both read with lstat and fstat (never following a
        # link), so each failure is injected for one of them only.
        lstat_fails_for = '''
            real_lstat = os.lstat
            def lstat_fails_for_target(path, *args, **kwargs):
                if os.fspath(path) == {target}:
                    injected_failure()
                return real_lstat(path, *args, **kwargs)
            os.lstat = lstat_fails_for_target
        '''
        fstat_fails_for = '''
            import stat
            real_fstat = os.fstat
            def fstat_fails_for_kind(fd):
                if stat.{kind}(real_fstat(fd).st_mode):
                    injected_failure()
                return real_fstat(fd)
            os.fstat = fstat_fails_for_kind
        '''
        for target, message, source in (
            ('directory lstat', 'cannot read the permissions of the database password directory',
             lstat_fails_for.format(target='os.path.dirname(os.environ["TEST_SECRET_FILE"])')),
            ('file lstat', 'cannot read the permissions of postgres-password',
             lstat_fails_for.format(target='"postgres-password"')),
            ('directory fstat', 'cannot read the permissions of the database password directory',
             fstat_fails_for.format(kind='S_ISDIR')),
            ('file fstat', 'cannot read the permissions of postgres-password',
             fstat_fails_for.format(kind='S_ISREG')),
        ):
            with self.subTest(target=target):
                self.log.unlink(missing_ok=True)
                self.assert_existing_failure(message, **self.fault(source))

    def test_valid_existing_password_never_invokes_generation(self):
        self.secret.write_bytes(b'kept\n')
        self.secret.chmod(0o644)
        fault = self.fault('''
            def observe_generation(*args):
                with open(os.environ["TEST_SECRET_FILE"] + ".generation", "w"):
                    pass
                raise RuntimeError("synthetic private error detail")
            secrets.token_urlsafe = observe_generation
        ''')
        result, calls = self.run_script('up', 'data', FAKE_VOLUME_EXISTS='1', **fault)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(' up ' in f' {call} ' for call in calls), calls)
        self.assertEqual(list(self.secret.parent.iterdir()), [self.secret])
        self.assertEqual(self.secret.read_bytes(), b'kept\n')
        self.assertEqual(self.secret.stat().st_mode & 0o777, 0o644)

    def test_symlink_to_public_password_is_refused(self):
        target = self.tmp / 'public-file'
        target.write_bytes(b'kept\n')
        target.chmod(0o644)
        self.secret.symlink_to(target)
        self.assert_stops('postgres-password must be a regular file')
        self.assertEqual(self.secret.readlink(), target)
        self.assertEqual(target.read_bytes(), b'kept\n')
        self.assertEqual(target.stat().st_mode & 0o777, 0o644)

    def test_hard_link_to_external_password_is_refused_unchanged(self):
        target = self.tmp / 'external-password'
        content = b'synthetic-password\n'
        target.write_bytes(content)
        target.chmod(0o644)
        os.link(target, self.secret)
        original = target.lstat()
        self.assertEqual(original.st_nlink, 2)

        self.assert_stops('postgres-password must have exactly one hard link')

        for filename in (target, self.secret):
            with self.subTest(filename=filename):
                current = filename.lstat()
                self.assertEqual((current.st_dev, current.st_ino), (original.st_dev, original.st_ino))
                self.assertEqual(current.st_mode, original.st_mode)
                self.assertEqual(current.st_nlink, 2)
                self.assertEqual(filename.read_bytes(), content)

    def test_concurrent_password_validation_waits_for_publication_cleanup(self):
        # Run the password subprocess directly so the outer checkout lock does not
        # serialize the two calls before they reach the password directory.
        source = self.script.read_text().split("<<'PY'\n", 1)[1].split('\nPY\n', 1)[0]
        command = [sys.executable, '-c', source, str(self.secret)]
        publisher_fault = self.fault('''
            real_link = os.link
            def pause_after_link(*args, **kwargs):
                real_link(*args, **kwargs)
                print("published", flush=True)
                input()
            os.link = pause_after_link
        ''')
        # Keep stdin available to resume the publisher after the contender blocks.
        publisher = subprocess.Popen(command, env=self.env(**publisher_fault), stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, publisher)
        self.assertTrue(select.select([publisher.stdout], [], [], 10)[0])
        self.assertEqual(publisher.stdout.readline(), 'published\n')
        published = self.secret.stat()
        self.assertEqual(published.st_nlink, 2)

        contender_fault = self.fault('''
            import fcntl
            real_flock = fcntl.flock
            def observe_contention(fd, operation):
                try:
                    real_flock(fd, operation | fcntl.LOCK_NB)
                except BlockingIOError:
                    print("waiting", flush=True)
                    real_flock(fd, operation)
            fcntl.flock = observe_contention
        ''')
        contender = subprocess.Popen(command, env=self.env(**contender_fault),
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, contender)
        self.assertTrue(select.select([contender.stdout], [], [], 10)[0])
        self.assertEqual(contender.stdout.readline(), 'waiting\n')

        _, stderr = publisher.communicate(input='\n', timeout=10)
        self.assertEqual(publisher.returncode, 0, stderr)
        _, stderr = contender.communicate(timeout=10)
        self.assertEqual(contender.returncode, 0, stderr)
        self.assertEqual(list(self.secret.parent.iterdir()), [self.secret])
        final = self.secret.stat()
        self.assertEqual(final.st_ino, published.st_ino)
        self.assertEqual(final.st_nlink, 1)

    def test_dangling_symlink_is_refused(self):
        target = self.tmp / 'absent-file'
        self.secret.symlink_to(target)
        self.assert_stops('postgres-password must be a regular file', FAKE_VOLUME_EXISTS='1')
        self.assertEqual(self.secret.readlink(), target)
        self.assertFalse(target.exists())

    def test_nonregular_password_is_refused_without_opening(self):
        for create in (Path.mkdir, os.mkfifo):
            with self.subTest(create=create.__name__):
                create(self.secret)
                original = self.secret.lstat()
                self.assert_stops('postgres-password must be a regular file', **self.fault('''
                    real_open = os.open
                    def refuse_password_open(path, *args, **kwargs):
                        if path == "postgres-password":
                            return injected_failure()
                        return real_open(path, *args, **kwargs)
                    os.open = refuse_password_open
                '''))
                self.assertEqual(self.secret.lstat(), original)
                if self.secret.is_dir():
                    self.secret.rmdir()
                else:
                    self.secret.unlink()

    def test_symlink_substituted_before_open_is_refused(self):
        self.secret.write_bytes(b'kept\n')
        target = self.tmp / 'public-file'
        target.write_bytes(b'outside\n')
        target.chmod(0o644)
        self.assert_stops('cannot read postgres-password', **self.fault('''
            real_open = os.open
            def replace_before_open(path, *args, dir_fd=None, **kwargs):
                if path == "postgres-password":
                    os.rename(path, path + ".original", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
                    os.symlink(os.path.join(os.environ["TMPDIR"], "public-file"), path,
                               dir_fd=dir_fd)
                return real_open(path, *args, dir_fd=dir_fd, **kwargs)
            os.open = replace_before_open
        '''))
        self.assertEqual(self.secret.readlink(), target)
        self.assertEqual(target.read_bytes(), b'outside\n')
        self.assertEqual(self.secret.with_suffix('.original').read_bytes(), b'kept\n')

    def test_symlinked_password_directory_is_refused_untouched(self):
        # The password directory replaced by a link to another directory of yours: nothing is
        # chmod-ed or written through the link, and Docker is never called.
        for mode in (0o755, 0o700):
            with self.subTest(mode=oct(mode)):
                elsewhere = self.tmp / f'elsewhere-{mode:o}'
                elsewhere.mkdir(mode=mode)
                elsewhere.chmod(mode)
                link = self.local / self.dev_project / 'dev'
                if link.is_symlink():
                    link.unlink()
                else:
                    link.rmdir()  # The empty password directory this class's setUp made.
                link.symlink_to(elsewhere)
                self.log.unlink(missing_ok=True)
                result, calls = self.run_script('up', 'data')
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('must be a real directory, not a symbolic link', result.stderr)
                self.assertNotIn('Traceback', result.stderr)
                self.assertFalse(any(' up ' in f'{c} ' for c in calls), calls)
                self.assertEqual(list(elsewhere.iterdir()), [])
                self.assertEqual(elsewhere.stat().st_mode & 0o777, mode)
                self.assertTrue(link.is_symlink())

    def test_directory_chmod_failure_preserves_existing_password(self):
        fake = self.tmp / 'bin/chmod'
        fake.write_text('#!/bin/sh\necho "synthetic private error detail" >&2\nexit 1\n')
        fake.chmod(0o755)
        self.assert_existing_failure('cannot set permissions on the database password directory')

    def test_password_generation_failure_creates_no_file(self):
        self.assert_creation_failure('cannot generate the database password', '''
            def generation_failure(*args):
                raise RuntimeError("synthetic private error detail")
            secrets.token_urlsafe = generation_failure
        ''')

    def test_mkstemp_failure_creates_no_file(self):
        self.assert_creation_failure('cannot create a temporary database password file', '''
            real_open = os.open
            def creation_fails(path, flags, *args, **kwargs):
                if flags & os.O_CREAT:
                    injected_failure()
                return real_open(path, flags, *args, **kwargs)
            os.open = creation_fails
        ''')

    def test_temporary_file_chmod_failure_cleans_up(self):
        self.assert_creation_failure('cannot set permissions on the temporary database password file',
                                     'os.fchmod = injected_failure')

    def test_temporary_file_ignored_chmod_cleans_up(self):
        self.assert_creation_failure('cannot set permissions on the temporary database password file',
                                     'os.fchmod = lambda *args: None')

    def test_publish_failure_cleans_up(self):
        self.assert_creation_failure('cannot publish the database password file',
                                     'os.link = injected_failure')


    # Replace the password directory with another private directory (or a link to one) at
    # a chosen moment. The open call that triggers the swap still goes ahead.
    SWAP = '''
        import shutil
        real_open = os.open
        def swap_then_open(path, flags, *args, **kwargs):
            if {when}:
                directory = os.path.dirname(os.environ["TEST_SECRET_FILE"])
                os.rename(directory, directory + ".moved")
                replacement = os.environ["TEST_REPLACEMENT"]
                if replacement.endswith("link"):
                    os.mkdir(replacement[:-len("link")], 0o700)
                    os.symlink(replacement[:-len("link")], directory)
                else:
                    os.mkdir(directory, 0o700)
                    {populate}
                os.open = real_open
            return real_open(path, flags, *args, **kwargs)
        os.open = swap_then_open
    '''
    CHANGED = ('the database password directory was moved or replaced while in use. '
               'Nothing was started. Check who else can change it, then run the command again.')

    def assert_swap_refused(self, when, populate='pass', existing=False):
        for kind in ('directory', 'link'):
            with self.subTest(replacement=kind):
                directory = self.secret.parent
                moved = directory.with_name(directory.name + '.moved')
                target = self.tmp / 'replacement'
                for leftover in (moved, target, directory):
                    if leftover.is_symlink():
                        leftover.unlink()
                    elif leftover.exists():
                        shutil.rmtree(leftover)
                directory.mkdir(mode=0o700)
                if existing:
                    self.secret.write_bytes(b'kept\n')
                    self.secret.chmod(0o644)
                self.log.unlink(missing_ok=True)
                replacement = str(target) + ('link' if kind == 'link' else '')
                self.assert_stops(self.CHANGED, FAKE_VOLUME_EXISTS='1' if existing else '',
                                  TEST_REPLACEMENT=replacement,
                                  **self.fault(self.SWAP.format(when=when, populate=populate)))
                # Nothing was written through the new path; the verified directory kept its
                # one password file and no temporary name.
                new_files = sorted(p.name for p in (target if kind == 'link' else directory).iterdir())
                if populate != 'pass' and kind == 'directory':
                    self.assertEqual(new_files, ['postgres-password'])
                    self.assertEqual(self.secret.read_bytes(), b'other\n')
                else:
                    self.assertEqual(new_files, [])
                self.assertEqual(sorted(p.name for p in moved.iterdir()), ['postgres-password'])
                if existing:
                    self.assertEqual((moved / 'postgres-password').read_bytes(), b'kept\n')

    def test_directory_swapped_before_it_is_opened_is_refused(self):
        self.assert_swap_refused('flags & os.O_DIRECTORY', existing=True)

    def test_directory_swapped_during_creation_cannot_redirect_the_password(self):
        self.assert_swap_refused('flags & os.O_CREAT')

    def test_directory_swapped_after_the_password_is_read_is_refused(self):
        # The replacement holds a valid password of its own, so only the final identity
        # check can tell that Docker Compose would read a different file.
        populate = '''
                    with open(os.path.join(directory, "postgres-password"), "w") as f:
                        f.write("other\\n")
                    os.chmod(os.path.join(directory, "postgres-password"), 0o644)'''
        self.assert_swap_refused('path == "postgres-password" and not flags & os.O_CREAT',
                                 populate=populate.strip(), existing=True)


class ComposeFileTests(unittest.TestCase):
    def services(self, text):
        block = text.split('\nservices:\n', 1)[1]
        block = re.split(r'\n(?=\S)', block, maxsplit=1)[0]
        return re.findall(r'^  ([a-z][a-z-]*):\n((?:    .*\n|\n)*)', block + '\n', re.M)

    def test_every_service_has_profile_memory_limit_and_no_new_privileges(self):
        services = self.services(COMPOSE.read_text())
        self.assertEqual({name for name, _ in services},
                         {'postgres', 'kafka', 'smoke-data', 'smoke-events', 'smoke-kafka-host'})
        for name, body in services:
            self.assertRegex(body, r'\n?    profiles: \[', name)
            self.assertRegex(body, r'    mem_limit: [1-9]\d*[mg]\n', name)
            self.assertIn('no-new-privileges:true', body, name)

    def test_smoke_services_are_never_started_by_up(self):
        for name, body in self.services(COMPOSE.read_text()):
            if name.startswith('smoke-'):
                self.assertIn('profiles: [smoke]', body)
            else:
                self.assertNotIn('smoke', body.split('\n')[0])

    def test_project_name_comes_from_the_runner(self):
        self.assertNotRegex(COMPOSE.read_text(), r'(?m)^name:')

    def test_ports_only_in_ports_file_and_only_on_loopback(self):
        self.assertNotRegex(COMPOSE.read_text(), r'(?m)^\s+ports:')
        ports = re.findall(r'(?m)^\s+- (.+:\d+)$', PORTS.read_text())
        self.assertEqual(len(ports), 2)
        for port in ports:
            self.assertTrue(port.startswith('127.0.0.1:'), port)

    def test_kafka_host_port_is_one_setting_everywhere(self):
        port = '${CIRRUS_KAFKA_PORT:-9092}'
        text = COMPOSE.read_text()
        self.assertIn(f'HOST://localhost:{port}', text)
        self.assertIn(f'SERVER: localhost:{port}', text)
        self.assertIn(f'127.0.0.1:{port}:9092', PORTS.read_text())
        self.assertEqual(text.count('localhost:9092'), 0)

    def test_secret_comes_from_generated_file_not_from_the_repository(self):
        text = COMPOSE.read_text()
        self.assertIn('POSTGRES_PASSWORD_FILE: /run/secrets/postgres-password', text)
        self.assertNotRegex(text, r'POSTGRES_PASSWORD:')
        self.assertIn('${CIRRUS_SECRETS_DIR:?', text)

    def test_ci_runs_each_profile_and_a_non_default_kafka_port(self):
        job = WORKFLOW.read_text().split('\n  compose-smoke:\n', 1)[1]
        self.assertIn('run: make smoke-data smoke-events smoke-full', job)
        for command in ('make up-events', 'make check-kafka-host', 'make down'):
            self.assertIn(f'run: {command}', job)
        self.assertIn('if: always()', job)
        self.assertRegex(job, r'CIRRUS_KAFKA_PORT: "(?!9092")\d+"')

    def test_fixtures_have_no_volatile_values(self):
        for path in FIXTURES.glob('*.expected'):
            text = path.read_text()
            self.assertTrue(text.endswith('status=ok\n'), path)
            self.assertNotRegex(text, r'\d{4}-\d{2}-\d{2}|[0-9a-f]{8}-[0-9a-f]{4}-', path)


if __name__ == '__main__':
    unittest.main()
