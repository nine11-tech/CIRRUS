"""S03-18 gateway check: the pinned Traefik in front of two sample backends, in containers.

    python3 scripts/gateway/gateway_check.py        (make gateway-check)

Starts, on a private Docker network with no outside access:
  - two sample backends (scripts/gateway/sample_backend.py, pinned Python image), a and b;
  - the gateway: the pinned Traefik image with infrastructure/kubernetes/gateway/check/.
Then runs scripts/gateway/probe.py in a container on the same network, phase by phase:
ready, routing, distribution, failover (backend b is stopped under load), rejoin (b is
started again). This script only drives Docker; every HTTP request is sent from inside the
network. Containers and the network carry a random cirrus-gw-<id> prefix and are removed
at the end, also on failure. Exit 0 = PASS, 1 = a phase failed, 2 = Docker problem.
"""
import json
from pathlib import Path
import subprocess
import sys
import time
import tomllib
import uuid

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / 'infrastructure/kubernetes/gateway/check'
SCRIPTS = ROOT / 'scripts/gateway'
HARDENED = ['--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
            '--user', '65534:65534', '--pids-limit', '128']
PROBE_CMD = ['python3', '-I', '-B', '/app/probe.py']
STOP_AFTER = 3.0  # seconds of two-backend load before b is stopped


def image(name):
    manifest = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text(encoding='utf-8'))
    return manifest['images'][name]['target']


def docker(*args, check=True, timeout=120):
    result = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError(f'docker {" ".join(args[:2])} failed: {result.stderr.strip()}')
    return result


class Check:
    def __init__(self):
        self.prefix = f'cirrus-gw-{uuid.uuid4().hex[:10]}'
        self.network = f'{self.prefix}-net'
        self.containers = []
        self.python, self.traefik = image('python'), image('traefik')

    def run(self, name, alias, args, command, memory='64m'):
        full = f'{self.prefix}-{name}'
        self.containers.append(full)
        net = ['--network', self.network] + (['--network-alias', alias] if alias else [])
        docker('run', '-d', '--name', full, *net, *HARDENED, '--memory', memory, *args, *command)
        return full

    def start(self):
        docker('network', 'create', '--internal', self.network)
        for instance in ('a', 'b'):
            self.run(f'backend-{instance}', f'backend-{instance}',
                     ['-e', f'CIRRUS_INSTANCE={instance}', '-v', f'{SCRIPTS}:/app:ro', self.python],
                     ['python3', '-I', '-B', '/app/sample_backend.py', '--port', '8080'])
        # Buffered bodies over 1 MiB spill to /tmp, hence a small tmpfs on a read-only root.
        self.run('gateway', 'gateway',
                 ['--tmpfs', '/tmp:size=32m', '-v', f'{CONFIG}:/etc/traefik:ro', self.traefik],
                 ['--configFile=/etc/traefik/traefik.toml'], memory='256m')

    def probe(self, phase, *extra, detach=False):
        name = f'{self.prefix}-probe-{phase}'
        self.containers.append(name)
        args = ['run', '--name', name, '--network', self.network, *HARDENED, '--memory', '96m',
                '-v', f'{SCRIPTS}:/app:ro', self.python, *PROBE_CMD, phase, *extra]
        if detach:
            docker(args[0], '-d', *args[1:])
            return name
        docker(*args, check=False, timeout=180)
        return self.result(name)

    def result(self, name):
        logs = docker('logs', name, check=False)
        lines = [line for line in logs.stdout.splitlines() if line.startswith('{')]
        if not lines:
            raise RuntimeError(f'{name} printed no result:\n{logs.stdout}{logs.stderr}')
        return json.loads(lines[-1])

    def under_load(self, phase, action, delay):
        """Start a probe phase, wait until its load runs, `delay` s later do `action`."""
        name = self.probe(phase, detach=True)
        deadline = time.monotonic() + 30
        while 'LOAD started' not in docker('logs', name, check=False).stderr:
            if time.monotonic() > deadline:
                raise RuntimeError(f'{phase} probe did not start')
            time.sleep(0.2)
        time.sleep(delay)
        docker(*action)
        docker('wait', name, timeout=120)
        return self.result(name)

    def failover(self):
        return self.under_load('failover', ('stop', '-t', '5', f'{self.prefix}-backend-b'), STOP_AFTER)

    def rejoin(self):
        return self.under_load('rejoin', ('start', f'{self.prefix}-backend-b'), 1.0)

    def cleanup(self):
        for name in reversed(self.containers):
            docker('rm', '-f', name, check=False)
        docker('network', 'rm', self.network, check=False)

    def diagnostics(self):
        logs = docker('logs', '--tail', '20', f'{self.prefix}-gateway', check=False)
        return (logs.stdout + logs.stderr).strip()


def report(result):
    status = 'PASS' if result['ok'] else 'FAIL'
    detail = {k: v for k, v in result.items() if k not in ('phase', 'ok', 'problems')}
    print(f'{status}: {result["phase"]} {json.dumps(detail, sort_keys=True)}')
    for problem in result['problems']:
        print(f'  {problem}')
    return result['ok']


def main():
    check = Check()
    try:
        docker('version', '--format', '{{.Server.Version}}')
    except (OSError, RuntimeError) as error:
        print(f'FAIL: Docker is not available: {error}')
        return 2
    print(f'gateway={check.traefik}\nbackends={check.python}\nrun={check.prefix}')
    ok = True
    try:
        check.start()
        steps = [lambda: check.probe('ready'), lambda: check.probe('routing'),
                 lambda: check.probe('distribution'), check.failover, check.rejoin]
        for step in steps:
            ok = report(step())
            if not ok:
                print(f'gateway logs:\n{check.diagnostics()}')
                break
    except (RuntimeError, subprocess.TimeoutExpired, ValueError) as error:
        print(f'FAIL: {error}')
        ok = False
    finally:
        check.cleanup()
    print(f'gateway-check: {"PASS" if ok else "FAIL"}')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
