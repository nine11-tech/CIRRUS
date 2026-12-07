"""S04-01: release a service image by Git commit + image digest, and roll back. Python 3.12+, stdlib.

    python3 scripts/release/release.py release  --service NAME --image NAME:TAG@sha256:<64 hex>
    python3 scripts/release/release.py rollback --service NAME
    python3 scripts/release/release.py history  [--service NAME]

Common options: --repo DIR (the Git checkout the image was built from; default: this repository),
--state DIR (the release history; default .local/s04-01/state), --target DIR (the stub deployment
target; default .local/s04-01/target), --registry-url URL (default: from the image's registry host,
http for localhost, https otherwise; or CIRRUS_REGISTRY_URL).

A release is one line in <state>/releases.jsonl: the service, the Git commit, the full image
reference and its digest, and the release that was deployed before it. It is written only after
the target reports the new image. The checks, in order:

  release   the service is one of the five; the image is name:tag@sha256:<64 hex> (no "latest",
            not the all-zero placeholder digest); the Git tree is clean and HEAD is a commit;
            the registry serves that digest and its bytes hash to it; every platform image carries
            org.opencontainers.image.revision equal to HEAD; the target still runs what the last
            record says; the image is not already the deployed one.
  rollback  there is a release, the target still runs it, it has a previous release, and the
            registry still serves that previous digest with its recorded commit.

Release and rollback hold an exclusive lock on <state>/release.lock from the drift check to the
history append, so two overlapping commands on the same state run one after the other and each
records the release it actually replaced. Registry verification happens before the lock.

Registry hosts with a port (localhost:5000/...) are refused on purpose: the chart's image pattern
(values.schema.json, the cirrus.image helper, k8s_render.py) has no port, so such a release could
not be rendered. Use a registry on its default port.

Rollback restores the previous release's digest and records it as a new "rollback" line, so the
history only grows. A second rollback goes one release further back.

The deployment target here is a stub: <target>/deployed.json maps each service to the image it
runs. <state>/values-release.json is the Helm values overlay for the chart in
infrastructure/kubernetes/charts/cirrus ({"services": {NAME: {"image": REF}}}). No cluster is
touched. Exit 0 = done, 1 = refused (nothing changed), 2 = usage error.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STATE = ROOT / '.local/s04-01/state'
DEFAULT_TARGET = ROOT / '.local/s04-01/target'
SERVICES = ('auth', 'students', 'attendance', 'notifications', 'recognition')
# The chart's image pattern (values.schema.json, scripts/checks/k8s_render.py), with groups.
IMAGE_REF = re.compile(r'^(?P<name>[a-z0-9][a-z0-9._/-]*):(?P<tag>[A-Za-z0-9._+-]+)'
                       r'@(?P<digest>sha256:[0-9a-f]{64})$')
PLACEHOLDER_DIGEST = 'sha256:' + '0' * 64
REVISION_LABEL = 'org.opencontainers.image.revision'
INDEX_TYPES = ('application/vnd.oci.image.index.v1+json',
               'application/vnd.docker.distribution.manifest.list.v2+json')
MANIFEST_TYPES = ('application/vnd.oci.image.manifest.v1+json',
                  'application/vnd.docker.distribution.manifest.v2+json')
TIMEOUT = 30
SCHEMA = 1


class Refused(Exception):
    """A check failed; nothing was changed."""


# --- inputs -------------------------------------------------------------------------------

def parse_image(ref):
    """(registry host, repository, digest) of a digest-pinned reference, or Refused."""
    match = IMAGE_REF.match(ref or '')
    if not match and re.match(r'^[a-z0-9][a-z0-9.-]*:[0-9]+/', ref or ''):
        raise Refused(f'image "{ref}" names a registry port; the chart\'s image pattern has none, '
                      'so use a registry on its default port')
    if not match:
        raise Refused(f'image "{ref}" must be name:tag@sha256:<64 hex>; a tag alone is not a release')
    if match['tag'].lower() == 'latest':
        raise Refused(f'image "{ref}" uses the floating tag "latest"')
    if match['digest'] == PLACEHOLDER_DIGEST:
        raise Refused(f'image "{ref}" has the all-zero placeholder digest; release a built image')
    first, _, rest = match['name'].partition('/')
    if rest and ('.' in first or first == 'localhost'):
        return first, rest, match['digest']
    # Docker Hub: no registry host in the name.
    return 'registry-1.docker.io', match['name'] if rest else f'library/{match["name"]}', match['digest']


def check_service(service):
    if service not in SERVICES:
        raise Refused(f'service "{service}" is not one of {", ".join(SERVICES)}')


def git_commit(repo):
    """HEAD of a clean checkout, or Refused."""
    def git(*args):
        result = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True,
                                check=False, timeout=TIMEOUT)
        if result.returncode:
            raise Refused(f'git {" ".join(args)} failed in {repo}: {result.stderr.strip()}')
        return result.stdout
    commit = git('rev-parse', '--verify', 'HEAD^{commit}').strip()
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise Refused(f'HEAD "{commit}" is not a full commit id')
    dirty = git('status', '--porcelain', '--untracked-files=normal')
    if dirty.strip():
        listed = ', '.join(line[3:] for line in dirty.splitlines()[:5])
        raise Refused(f'the Git tree in {repo} is not clean ({listed}); commit first, '
                      'so the release names exactly what was built')
    return commit


# --- registry -----------------------------------------------------------------------------

def registry_base(host, override=None):
    if override:
        return override.rstrip('/')
    scheme = 'http' if host.split(':')[0] in ('localhost', '127.0.0.1') else 'https'
    return f'{scheme}://{host}'


def fetch(url, accept):
    request = urllib.request.Request(url, headers={'Accept': accept})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.read(), response.headers.get('Content-Type', '')
    except urllib.error.HTTPError as error:
        error.close()
        if error.code == 404:
            raise Refused(f'{url}: the registry does not have it (404)') from None
        raise Refused(f'{url}: registry answered {error.code}') from None
    except (urllib.error.URLError, OSError) as error:
        raise Refused(f'{url}: registry unreachable ({error})') from None


def fetch_verified(url, accept, digest):
    """Content-addressed fetch: the bytes must hash to the digest asked for."""
    body, content_type = fetch(url, accept)
    actual = 'sha256:' + hashlib.sha256(body).hexdigest()
    if actual != digest:
        raise Refused(f'{url}: content hashes to {actual}, not {digest}')
    return body, content_type


def image_revisions(base, repository, digest):
    """The revision label of every platform image behind a digest."""
    body, content_type = fetch_verified(f'{base}/v2/{repository}/manifests/{digest}',
                                        ', '.join(INDEX_TYPES + MANIFEST_TYPES), digest)
    document = json.loads(body)
    media_type = document.get('mediaType') or content_type.split(';')[0].strip()
    if media_type in INDEX_TYPES or 'manifests' in document:
        children = [m['digest'] for m in document.get('manifests') or []
                    if (m.get('platform') or {}).get('os', 'unknown') != 'unknown'
                    and m.get('mediaType', MANIFEST_TYPES[0]) in MANIFEST_TYPES]
        if not children:
            raise Refused(f'{repository}@{digest}: the index lists no platform image')
    else:
        children = [None]
    revisions = []
    for child in children:
        manifest = document
        if child:
            manifest = json.loads(fetch_verified(f'{base}/v2/{repository}/manifests/{child}',
                                                 ', '.join(MANIFEST_TYPES), child)[0])
        config = (manifest.get('config') or {}).get('digest')
        if not config:
            raise Refused(f'{repository}@{child or digest}: manifest has no config')
        blob, _ = fetch_verified(f'{base}/v2/{repository}/blobs/{config}', '*/*', config)
        labels = (json.loads(blob).get('config') or {}).get('Labels') or {}
        revisions.append(labels.get(REVISION_LABEL))
    return revisions


def verify_image(ref, commit, registry_url=None):
    host, repository, digest = parse_image(ref)
    base = registry_base(host, registry_url or os.environ.get('CIRRUS_REGISTRY_URL'))
    revisions = image_revisions(base, repository, digest)
    wrong = sorted({str(r) for r in revisions if r != commit})
    if wrong:
        raise Refused(f'image "{ref}" was built from {", ".join(wrong)} ({REVISION_LABEL}), '
                      f'not from commit {commit}')
    return digest


# --- state and the stub target ------------------------------------------------------------

def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    os.replace(temporary, path)


class History:
    def __init__(self, state):
        self.state = Path(state)
        self.path = self.state / 'releases.jsonl'

    def records(self):
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding='utf-8').splitlines() if line]

    def current(self, service):
        found = [r for r in self.records() if r['service'] == service]
        return found[-1] if found else None

    def get(self, seq):
        return next(r for r in self.records() if r['seq'] == seq)

    def append(self, record):
        record = dict(record, schema=SCHEMA, seq=len(self.records()) + 1,
                      at=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(record, sort_keys=True) + '\n')
        deployed = {}
        for entry in self.records():
            deployed[entry['service']] = entry['image']
        write_json(self.state / 'values-release.json',
                   {'services': {name: {'image': image} for name, image in sorted(deployed.items())}})
        return record


@contextmanager
def state_lock(history):
    """Exclusive, inter-process: one release or rollback at a time per state directory. The
    kernel drops the lock if the holder dies, so a crash never leaves it stuck."""
    history.state.mkdir(parents=True, exist_ok=True)
    with open(history.state / 'release.lock', 'a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


class StubTarget:
    """Stand-in for the cluster: records which image each service runs."""

    def __init__(self, directory):
        self.path = Path(directory) / 'deployed.json'

    def deployed(self, service):
        if not self.path.exists():
            return None
        return json.loads(self.path.read_text(encoding='utf-8')).get(service)

    def apply(self, service, image):
        current = json.loads(self.path.read_text(encoding='utf-8')) if self.path.exists() else {}
        current[service] = image
        write_json(self.path, current)


def check_drift(history, target, service):
    current = history.current(service)
    expected = current['image'] if current else None
    running = target.deployed(service)
    if running != expected:
        raise Refused(f'{service}: the target runs {running} but the last release is {expected}; '
                      'someone changed it outside this script, so fix that first')
    return current


def deploy(target, service, image):
    target.apply(service, image)
    if target.deployed(service) != image:
        raise Refused(f'{service}: the target did not take {image}')


# --- commands -----------------------------------------------------------------------------

def release(service, image, repo, history, target, registry_url=None):
    check_service(service)
    parse_image(image)
    commit = git_commit(repo)
    digest = verify_image(image, commit, registry_url)
    with state_lock(history):
        current = check_drift(history, target, service)
        if current and current['digest'] == digest:
            raise Refused(f'{service}: {digest} is already the deployed release ({current["seq"]})')
        deploy(target, service, image)
        return history.append({'action': 'release', 'service': service, 'commit': commit,
                               'image': image, 'digest': digest,
                               'previous': current['seq'] if current else None})


def rollback(service, history, target, registry_url=None):
    check_service(service)
    # The registry check needs to know what will be restored, so it runs under the lock here.
    with state_lock(history):
        current = check_drift(history, target, service)
        if current is None:
            raise Refused(f'{service}: nothing has been released, so there is nothing to roll back')
        if current['previous'] is None:
            raise Refused(f'{service}: release {current["seq"]} has no previous release to roll back to')
        restored = history.get(current['previous'])
        verify_image(restored['image'], restored['commit'], registry_url)
        deploy(target, service, restored['image'])
        return history.append({'action': 'rollback', 'service': service, 'commit': restored['commit'],
                               'image': restored['image'], 'digest': restored['digest'],
                               'previous': restored['previous'], 'restores': restored['seq'],
                               'replaces': current['seq']})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('command', choices=('release', 'rollback', 'history'))
    parser.add_argument('--service')
    parser.add_argument('--image')
    parser.add_argument('--repo', type=Path, default=ROOT)
    parser.add_argument('--state', type=Path, default=DEFAULT_STATE)
    parser.add_argument('--target', type=Path, default=DEFAULT_TARGET)
    parser.add_argument('--registry-url')
    args = parser.parse_args(argv)
    history, target = History(args.state), StubTarget(args.target)
    if args.command == 'history':
        for record in history.records():
            if args.service in (None, record['service']):
                print(json.dumps(record, sort_keys=True))
        return 0
    if not args.service or (args.command == 'release' and not args.image):
        parser.error(f'{args.command} needs --service' + (' and --image' if args.command == 'release' else ''))
    try:
        if args.command == 'release':
            record = release(args.service, args.image, args.repo, history, target, args.registry_url)
        else:
            record = rollback(args.service, history, target, args.registry_url)
    except Refused as error:
        print(f'REFUSED: {error}', file=sys.stderr)
        return 1
    print(json.dumps(record, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
