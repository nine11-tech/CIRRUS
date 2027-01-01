"""S04-01 rehearsal: release, release again and roll back a sample image. Python 3.12+, stdlib, Docker.

    make release-rehearsal          (python3 scripts/release/rehearse.py)

Everything is throwaway and named cirrus-s04-01-*: a clone of this repository's HEAD in a
temporary folder, a registry container from the digest-pinned images.registry in
infrastructure/versions.toml (published on 127.0.0.1:80, so references carry no port and match
the chart's image pattern), the stub deployment target and the release history. Nothing on the
host is deployed and no existing container, image or builder is touched.

Steps (each must pass):
  1. build the S01-06 sample image at commit A, labelled with A, push it, release it
  2. make commit B in the clone, build and push again, release it
  3. roll back: the target must run A's digest again, recorded as commit A
  then refusals that must change nothing: an unknown digest, a tag without digest, a dirty
  tree, an image built from another commit, and a rollback with no previous release.
After each release and the rollback, the deployed reference is pulled from the registry by
digest and run (no network), and the S03-11 chart is rendered with the release values overlay:
the service's Deployment must use exactly that reference and pass the chart's hardening checks.
Exit 0 = PASS, 1 = FAIL.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
RELEASE = ROOT / 'scripts/release/release.py'
SAMPLE = 'infrastructure/docker/reproducibility-sample'
SERVICE = 'notifications'
REPOSITORY = 'cirrus-s04-01-sample'
PREFIX = 'cirrus-s04-01'
SOURCE_DATE_EPOCH = '1795305600'  # as in S01-06, so only the commit label differs between builds
TIMEOUT = int(os.environ.get('CIRRUS_CI_CHECK_TIMEOUT', '900'))
GIT_ENV = {'GIT_AUTHOR_NAME': 'CIRRUS rehearsal', 'GIT_AUTHOR_EMAIL': 'rehearsal@example.invalid',
           'GIT_COMMITTER_NAME': 'CIRRUS rehearsal', 'GIT_COMMITTER_EMAIL': 'rehearsal@example.invalid'}


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


k8s = load(ROOT / 'scripts/checks/k8s_render.py', 'k8s_render')


class Failed(Exception):
    pass


def run(command, check=True, env=None, cwd=None):
    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=TIMEOUT,
                            env=dict(os.environ, **(env or {})), cwd=cwd)
    if check and result.returncode:
        raise Failed(f'{" ".join(command)} (exit {result.returncode}): {result.stderr.strip()[-1500:]}')
    return result


def docker(*args, check=True):
    return run(['docker', *args], check=check)


class Rehearsal:
    def __init__(self, work):
        self.work = Path(work)
        self.clone = self.work / 'repo'
        self.state = self.work / 'state'
        self.target = self.work / 'target'
        self.registry = f'{PREFIX}-registry-{os.getpid()}'
        self.tags = []
        release = load(RELEASE, 'cirrus_release')
        self.history = release.History(self.state)
        self.stub = release.StubTarget(self.target)

    # --- setup ----------------------------------------------------------------------------

    def start_registry(self):
        image = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text())['images']['registry']['target']
        if docker('container', 'inspect', self.registry, check=False).returncode == 0:
            raise Failed(f'container {self.registry} already exists; refusing to touch it')
        docker('run', '-d', '--name', self.registry, '-p', '127.0.0.1:80:5000', image)
        for _ in range(60):
            try:
                with urllib.request.urlopen('http://localhost/v2/', timeout=2) as response:
                    if response.status == 200:
                        print(f'registry {image} on localhost:80')
                        return
            except OSError:
                time.sleep(0.5)
        raise Failed('the registry did not answer on http://localhost/v2/')

    def git(self, *args):
        return run(['git', '-C', str(self.clone), *args], env=GIT_ENV).stdout.strip()

    def build_and_push(self):
        commit = self.git('rev-parse', 'HEAD')
        tag = f'localhost/{REPOSITORY}:{commit[:12]}'
        docker('build', '--quiet', '--label', f'org.opencontainers.image.revision={commit}',
               '--build-arg', f'SOURCE_DATE_EPOCH={SOURCE_DATE_EPOCH}', '--tag', tag,
               str(self.clone / SAMPLE))
        self.tags.append(tag)
        docker('push', '--quiet', tag)
        digests = json.loads(docker('image', 'inspect', '--format', '{{json .RepoDigests}}', tag).stdout)
        found = [d.split('@', 1)[1] for d in digests if d.startswith(f'localhost/{REPOSITORY}@')]
        if len(found) != 1:
            raise Failed(f'{tag}: expected one registry digest, got {digests}')
        # Drop the local copy, so running the release must pull it from the registry by digest.
        docker('image', 'rm', tag)
        return commit, f'{tag}@{found[0]}', found[0]

    # --- release script and checks --------------------------------------------------------

    def release_script(self, *args):
        return run([sys.executable, str(RELEASE), *args, '--repo', str(self.clone), '--state',
                    str(self.state), '--target', str(self.target)], check=False)

    def must_pass(self, *args):
        result = self.release_script(*args)
        if result.returncode:
            raise Failed(f'{args[0]} failed: {result.stderr.strip()}')
        record = json.loads(result.stdout)
        print(f'  {record["action"]} #{record["seq"]}: commit {record["commit"]} digest {record["digest"]}')
        return record

    def must_refuse(self, label, reason, *args):
        before = (self.history.records(), self.stub.deployed(SERVICE))
        result = self.release_script(*args)
        after = (self.history.records(), self.stub.deployed(SERVICE))
        if result.returncode != 1 or reason not in result.stderr:
            raise Failed(f'{label}: expected refusal with "{reason}", got exit {result.returncode}: '
                         f'{(result.stderr or result.stdout).strip()}')
        if before != after:
            raise Failed(f'{label}: refused but the history or target changed')
        print(f'  refused as expected: {label}: {result.stderr.strip().splitlines()[-1][:160]}')

    def deployed_runs(self, reference):
        """The stub target's image, pulled by digest from the registry, runs."""
        if self.stub.deployed(SERVICE) != reference:
            raise Failed(f'target runs {self.stub.deployed(SERVICE)}, expected {reference}')
        output = docker('run', '--rm', '--network', 'none', '--pull', 'missing', reference).stdout
        if json.loads(output).get('status') != 'ok':
            raise Failed(f'{reference} printed {output!r}')
        docker('image', 'rm', reference, check=False)
        print(f'  target runs {reference}: {output.strip()}')

    def chart_renders(self, reference):
        overlay = json.loads((self.state / 'values-release.json').read_text())
        status, out, err = k8s.helm(ROOT, override=overlay)
        if status:
            raise Failed(f'helm (exit {status}): {err.strip()[-1500:]}')
        docs = k8s.parse_converted(out)
        images = [c['image'] for doc, name, spec in k8s.workloads(docs) if name == f'cirrus-{SERVICE}'
                  for c in k8s.containers(spec)]
        # Every container of the workload must use the released reference: since dev, the
        # install-secret-files init container runs the service image too.
        if not images or set(images) != {reference}:
            raise Failed(f'chart renders cirrus-{SERVICE} with {images}, expected only {reference}')
        problems = k8s.check_resources(docs) + k8s.check_security(docs) + k8s.check_secrets(docs)
        if problems:
            raise Failed('rendered chart: ' + '; '.join(problems))
        print(f'  chart renders cirrus-{SERVICE} with {reference}')

    def check_record(self, record, action, commit, digest, previous):
        got = (record['action'], record['service'], record['commit'], record['digest'], record['previous'])
        if got != (action, SERVICE, commit, digest, previous):
            raise Failed(f'record {record} is not ({action}, {SERVICE}, {commit}, {digest}, {previous})')

    # --- the rehearsal --------------------------------------------------------------------

    def run(self):
        run(['git', 'clone', '--quiet', '--no-local', str(ROOT), str(self.clone)])
        self.start_registry()

        print('1. release commit A')
        commit_a, ref_a, digest_a = self.build_and_push()
        record = self.must_pass('release', '--service', SERVICE, '--image', ref_a)
        self.check_record(record, 'release', commit_a, digest_a, None)
        self.deployed_runs(ref_a)
        self.chart_renders(ref_a)

        print('2. release commit B')
        self.git('commit', '--quiet', '--allow-empty', '-m', 'S04-01 rehearsal: second release')
        commit_b, ref_b, digest_b = self.build_and_push()
        if digest_b == digest_a:
            raise Failed('commit B built the same digest as commit A')
        record = self.must_pass('release', '--service', SERVICE, '--image', ref_b)
        self.check_record(record, 'release', commit_b, digest_b, 1)
        self.deployed_runs(ref_b)
        self.chart_renders(ref_b)

        print('3. roll back')
        record = self.must_pass('rollback', '--service', SERVICE)
        self.check_record(record, 'rollback', commit_a, digest_a, None)
        if (record['restores'], record['replaces']) != (1, 2):
            raise Failed(f'rollback restores {record["restores"]} and replaces {record["replaces"]}')
        self.deployed_runs(ref_a)
        self.chart_renders(ref_a)

        print('4. refusals')
        unknown = f'localhost/{REPOSITORY}:unknown@sha256:{os.urandom(32).hex()}'
        self.must_refuse('unknown digest', 'does not have it (404)',
                         'release', '--service', SERVICE, '--image', unknown)
        self.must_refuse('tag without digest', 'a tag alone is not a release',
                         'release', '--service', SERVICE, '--image', ref_b.split('@')[0])
        (self.clone / 'DIRTY.txt').write_text('uncommitted\n')
        self.must_refuse('dirty tree', 'is not clean', 'release', '--service', SERVICE, '--image', ref_b)
        (self.clone / 'DIRTY.txt').unlink()
        self.must_refuse('image from commit A while HEAD is B', 'not from commit',
                         'release', '--service', SERVICE, '--image', ref_a)
        self.must_refuse('rollback past the first release', 'no previous release',
                         'rollback', '--service', SERVICE)

        print('history:')
        print(self.release_script('history').stdout.rstrip())

    def cleanup(self):
        docker('rm', '--force', '--volumes', self.registry, check=False)
        for tag in self.tags:
            docker('image', 'rm', tag, check=False)


def main():
    work = tempfile.mkdtemp(prefix=f'{PREFIX}-')
    rehearsal = Rehearsal(work)
    try:
        rehearsal.run()
    except (Failed, subprocess.TimeoutExpired, OSError, KeyError, ValueError) as error:
        print(f'FAIL: {error}')
        return 1
    finally:
        rehearsal.cleanup()
        shutil.rmtree(work, ignore_errors=True)
    print('PASS: release A, release B, rollback to A by digest; every refusal changed nothing')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
