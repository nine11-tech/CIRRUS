"""Publish the five checked service images (S03, #61). Python 3.12+, standard library.

    python3 -B scripts/build/publish_service_images.py --commit <HEAD> --check-source
        refuse early unless HEAD is the given commit and the tree is clean
    python3 -B scripts/build/publish_service_images.py --commit <HEAD> [--registry R] [--tag T]
        push, read back, pin (make publish-service-images)
    python3 -B scripts/build/publish_service_images.py --verify
        read the pinned digests back, without credentials (after the packages are public)

Publishing pushes the OCI archives that `make service-images` built and checked
(.local/service-images/<service>.tar), byte for byte, through the registry's HTTP API. It does
not rebuild. It refuses before any network use unless:
- --commit is the full 40-hex HEAD and the tree is clean;
- .local/service-images/build.json (written by a passing `make service-images`) names that commit,
  a clean tree, both platforms and the no-cache rebuild, and lists all five services;
- each archive's SHA-256 is the recorded one, every blob in it hashes to its name, and its index
  digest is the recorded one.
It then pushes every blob, the platform manifests and the index (tag --tag, default
git-<12 hex of the commit>) to <registry>/cirrus-<service>, reads the index back by tag and by
digest and checks both against the local digest. Only when all five match does it write
infrastructure/versions.toml (target and current = <registry>/cirrus-<service>:<tag>@<digest>,
status "candidate", placeholder removed) and replace the five placeholders in the render fixture
(infrastructure/kubernetes/fixtures/values-fixture.yaml), then runs scripts/checks/pins.py.

Credentials: CIRRUS_REGISTRY_USER and CIRRUS_REGISTRY_PASSWORD from the environment, else the
`docker login` state for the registry host ($DOCKER_CONFIG/config.json or ~/.docker/config.json:
an "auths" entry or a credential helper). Never an argument; never printed. --local-registry
allows plain HTTP to a loopback registry, for the dry run with a local registry container.
Exit 0 = PASS, 1 = FAIL, 2 = refused before publishing (usage, source, record or archive).
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tomllib
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/checks'))
import service_images  # noqa: E402

SERVICES = tuple(service_images.SERVICES)
PLATFORMS = service_images.PLATFORMS
OUT = service_images.OUT
RECORD = service_images.RECORD
MANIFEST = 'infrastructure/versions.toml'
FIXTURE = 'infrastructure/kubernetes/fixtures/values-fixture.yaml'
REGISTRY = 'ghcr.io/nine11-tech'
ENV_USER, ENV_KEY = 'CIRRUS_REGISTRY_USER', 'CIRRUS_REGISTRY_PASSWORD'
COMMIT = re.compile(r'[0-9a-f]{40}')
TAG = re.compile(r'[A-Za-z0-9_][A-Za-z0-9._-]{0,127}')
REGISTRY_NAME = re.compile(r'([a-z0-9.-]+(?::[0-9]+)?)((?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+)')
LOOPBACK = {'localhost', '127.0.0.1', '[::1]'}
INDEX_TYPES = ('application/vnd.oci.image.index.v1+json',
               'application/vnd.docker.distribution.manifest.list.v2+json')
MANIFEST_TYPES = INDEX_TYPES + ('application/vnd.oci.image.manifest.v1+json',
                                'application/vnd.docker.distribution.manifest.v2+json')
TIMEOUT = 600


class Refused(Exception):
    """A problem found before anything is pushed (exit 2)."""


# --- source and build record ----------------------------------------------------------------

def source_problems(root, commit):
    if not COMMIT.fullmatch(commit or ''):
        return [f'--commit must be the full 40-hex commit, got "{commit}"']
    head, clean = service_images.source_state(root)
    problems = []
    if head != commit:
        problems.append(f'HEAD is {head}, not the intended commit {commit}')
    if not clean:
        problems.append('the working tree is not clean (git status lists changes)')
    return problems


def record_problems(record, commit):
    problems = []
    if record.get('commit') != commit:
        problems.append(f'{RECORD} was built from {record.get("commit")}, not {commit}: run make service-images')
    if record.get('clean') is not True:
        problems.append(f'{RECORD}: the tree was not clean during the build')
    if tuple(record.get('platforms') or ()) != PLATFORMS:
        problems.append(f'{RECORD}: platforms {record.get("platforms")}, expected {list(PLATFORMS)}')
    if record.get('rebuild') is not True:
        problems.append(f'{RECORD}: the build was not compared with a no-cache rebuild')
    if set(record.get('services') or {}) != set(SERVICES):
        problems.append(f'{RECORD}: services {sorted(record.get("services") or {})}, expected {sorted(SERVICES)}')
    return problems


def load_record(root):
    path = Path(root) / OUT / RECORD
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise Refused(f'{OUT}/{RECORD} is missing: run make service-images (all services, --rebuild) first')
    except ValueError as error:
        raise Refused(f'{OUT}/{RECORD} is not JSON: {error}')


# --- OCI archive ------------------------------------------------------------------------------

class Archive:
    """An OCI image layout in a tar (buildctl type=oci): the blobs an index reaches."""

    def __init__(self, path):
        self.path = Path(path)
        self.tar = tarfile.open(self.path)
        layout = json.load(self.tar.extractfile('index.json'))['manifests']
        if len(layout) != 1 or layout[0].get('mediaType') not in INDEX_TYPES:
            raise Refused(f'{self.path.name}: index.json must name exactly one image index')
        self.top = layout[0]
        self.manifests, self.blobs = [], []   # descriptors, in push order: blobs, then manifests

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.tar.close()

    def read(self, digest):
        algorithm, _, hexdigest = digest.partition(':')
        if algorithm != 'sha256' or not re.fullmatch(r'[0-9a-f]{64}', hexdigest):
            raise Refused(f'{self.path.name}: unsupported digest {digest}')
        try:
            data = self.tar.extractfile(f'blobs/sha256/{hexdigest}').read()
        except KeyError:
            raise Refused(f'{self.path.name}: blob {digest} is missing')
        if 'sha256:' + hashlib.sha256(data).hexdigest() != digest:
            raise Refused(f'{self.path.name}: blob {digest} does not hash to its name')
        return data

    def walk(self):
        """Check every reachable blob; fill self.blobs and self.manifests (children first)."""
        seen = set()

        def visit(descriptor):
            digest = descriptor['digest']
            if digest in seen:
                return
            seen.add(digest)
            data = self.read(digest)
            if len(data) != descriptor.get('size', len(data)):
                raise Refused(f'{self.path.name}: blob {digest} has size {len(data)}, descriptor says {descriptor["size"]}')
            if descriptor.get('mediaType') in MANIFEST_TYPES:
                document = json.loads(data)
                for child in document.get('manifests', []):
                    visit(child)
                for child in [document['config']] if 'config' in document else []:
                    visit(child)
                for child in document.get('layers', []):
                    visit(child)
                if descriptor is not self.top:
                    self.manifests.append(descriptor)
            else:
                self.blobs.append(descriptor)

        visit(self.top)
        return self


def archive_problems(root, record):
    problems = []
    for service in SERVICES:
        entry = record['services'][service]
        path = Path(root) / OUT / entry.get('archive', f'{service}.tar')
        if not path.is_file():
            problems.append(f'{service}: archive {path.name} is missing')
            continue
        if service_images.file_sha256(path) != entry.get('sha256'):
            problems.append(f'{service}: {path.name} is not the archive the build recorded')
            continue
        try:
            with Archive(path) as archive:
                archive.walk()
                if archive.top['digest'] != entry.get('index'):
                    problems.append(f'{service}: index {archive.top["digest"]} is not the recorded {entry.get("index")}')
        except (Refused, KeyError, ValueError, tarfile.TarError) as error:
            problems.append(f'{service}: {error}')
    return problems


# --- registry client -------------------------------------------------------------------------

class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: it would carry the Authorization header to another host."""

    def redirect_request(self, *args, **kwargs):
        return None


def docker_login(host):
    """(user, key) from the docker login state for host, or None."""
    folder = Path(os.environ.get('DOCKER_CONFIG') or Path.home() / '.docker')
    try:
        config = json.loads((folder / 'config.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    helper = (config.get('credHelpers') or {}).get(host) or config.get('credsStore')
    entry = (config.get('auths') or {}).get(host) or {}
    if entry.get('auth'):
        user, _, key = base64.b64decode(entry['auth']).decode('utf-8').partition(':')
        return (user, key) if user and key else None
    if helper:
        try:
            result = subprocess.run([f'docker-credential-{helper}', 'get'], input=host, capture_output=True,
                                    text=True, check=False, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode:
            return None
        reply = json.loads(result.stdout)
        return (reply.get('Username'), reply.get('Secret')) if reply.get('Username') else None
    return None


def credentials(host):
    user, key = os.environ.get(ENV_USER), os.environ.get(ENV_KEY)
    if user or key:
        if not (user and key):
            raise Refused(f'set both {ENV_USER} and {ENV_KEY}, or neither')
        return user, key
    return docker_login(host)


class RegistryError(Exception):
    pass


class Registry:
    """Just enough of the OCI distribution API to push and read manifests and blobs."""

    def __init__(self, host, plain_http=False, login=None):
        self.host, self.login = host, login
        self.base = f'{"http" if plain_http else "https"}://{host}'
        self.opener = urllib.request.build_opener(NoRedirect)
        self.bearer = {}

    def redact(self, text):
        for value in self.login or ():
            if value:
                text = text.replace(value, '[REDACTED]')
        for header in self.bearer.values():
            text = text.replace(header.split(' ', 1)[-1], '[REDACTED]')
        return text

    def authorize(self, repository, challenge):
        scheme, _, params = challenge.partition(' ')
        if scheme.lower() == 'basic':
            if not self.login:
                raise RegistryError(f'{self.host} needs credentials ({ENV_USER}/{ENV_KEY} or docker login)')
            self.bearer[repository] = 'Basic ' + base64.b64encode(':'.join(self.login).encode()).decode()
            return
        if scheme.lower() != 'bearer':
            raise RegistryError(f'{self.host}: unsupported authentication "{scheme}"')
        fields = dict(re.findall(r'(\w+)="([^"]*)"', params))
        if not fields.get('realm', '').startswith('https://') and not self.base.startswith('http://'):
            raise RegistryError(f'{self.host}: token realm must be HTTPS')
        query = {'service': fields.get('service', ''), 'scope': f'repository:{repository}:pull,push'}
        request = urllib.request.Request(fields['realm'] + '?' + urllib.parse.urlencode(query))
        if self.login:
            request.add_header('Authorization', 'Basic ' + base64.b64encode(':'.join(self.login).encode()).decode())
        try:
            with self.opener.open(request, timeout=TIMEOUT) as response:
                reply = json.loads(response.read())
        except urllib.error.HTTPError as error:
            raise RegistryError(f'{self.host}: the token service refused ({error.code}); check the credentials')
        issued = reply.get('token') or reply.get('access_token')
        if not issued:
            raise RegistryError(f'{self.host}: the token service gave no token')
        self.bearer[repository] = 'Bearer ' + issued

    def request(self, method, repository, path, data=None, headers=None, url=None):
        """(status, headers, body). Retries once after a 401 challenge."""
        for attempt in range(2):
            request = urllib.request.Request(url or f'{self.base}/v2/{repository}/{path}', data=data, method=method)
            for name, value in (headers or {}).items():
                request.add_header(name, value)
            if repository in self.bearer:
                request.add_header('Authorization', self.bearer[repository])
            try:
                with self.opener.open(request, timeout=TIMEOUT) as response:
                    return response.status, response.headers, response.read()
            except urllib.error.HTTPError as error:   # also every 3xx, which NoRedirect does not follow
                body = error.read()
                if error.code == 401 and attempt == 0 and error.headers.get('WWW-Authenticate'):
                    self.authorize(repository, error.headers['WWW-Authenticate'])
                    continue
                return error.code, error.headers, body
            except urllib.error.URLError as error:
                raise RegistryError(f'{self.host}: {error.reason}')
        raise AssertionError('unreachable')

    def fail(self, what, status, body):
        return RegistryError(self.redact(f'{what}: HTTP {status} {body[:300].decode("utf-8", "replace")}'))

    def has_blob(self, repository, digest):
        status, _, _ = self.request('HEAD', repository, f'blobs/{digest}')
        return status in (200, 307)

    def push_blob(self, repository, digest, data):
        if self.has_blob(repository, digest):
            return False
        status, headers, body = self.request('POST', repository, 'blobs/uploads/', data=b'',
                                             headers={'Content-Length': '0'})
        if status != 202 or not headers.get('Location'):
            raise self.fail(f'{repository}: start upload of {digest}', status, body)
        location = urllib.parse.urljoin(self.base + '/', headers['Location'])
        if urllib.parse.urlsplit(location).netloc != urllib.parse.urlsplit(self.base).netloc:
            raise RegistryError(f'{repository}: upload location is on another host')
        location += ('&' if '?' in location else '?') + urllib.parse.urlencode({'digest': digest})
        status, _, body = self.request('PUT', repository, '', data=data, url=location,
                                       headers={'Content-Type': 'application/octet-stream',
                                                'Content-Length': str(len(data))})
        if status != 201:
            raise self.fail(f'{repository}: upload of {digest}', status, body)
        return True

    def put_manifest(self, repository, reference, media_type, data, digest):
        status, headers, body = self.request('PUT', repository, f'manifests/{reference}', data=data,
                                             headers={'Content-Type': media_type})
        if status != 201:
            raise self.fail(f'{repository}: manifest {reference}', status, body)
        echoed = headers.get('Docker-Content-Digest')
        if echoed and echoed != digest:
            raise RegistryError(f'{repository}: registry stored {reference} as {echoed}, pushed {digest}')

    def manifest_digest(self, repository, reference):
        """(digest the registry reports, sha256 of the bytes it serves, media type)."""
        status, headers, body = self.request('GET', repository, f'manifests/{reference}',
                                             headers={'Accept': ', '.join(MANIFEST_TYPES)})
        if status != 200:
            raise self.fail(f'{repository}: read back {reference}', status, body)
        return headers.get('Docker-Content-Digest'), 'sha256:' + hashlib.sha256(body).hexdigest(), \
            headers.get('Content-Type', '').split(';')[0], body


def split_registry(registry, local):
    match = REGISTRY_NAME.fullmatch(registry or '')
    if not match:
        raise Refused(f'--registry must be host[:port]/namespace, got "{registry}"')
    host, namespace = match.group(1), match.group(2).lstrip('/')
    if local and host.rsplit(':', 1)[0] not in LOOPBACK:
        raise Refused(f'--local-registry allows plain HTTP to a loopback host only, not {host}')
    return host, namespace


# --- push and read back ----------------------------------------------------------------------

def push(root, registry, record, tag, local):
    """{service: reference}, after every index is read back with the local digest."""
    host, namespace = split_registry(registry, local)
    client = Registry(host, plain_http=local, login=credentials(host))
    pinned = {}
    for service in SERVICES:
        repository = f'{namespace}/cirrus-{service}'
        entry = record['services'][service]
        with Archive(Path(root) / OUT / entry['archive']) as archive:
            archive.walk()
            sent = 0
            for descriptor in archive.blobs:
                sent += client.push_blob(repository, descriptor['digest'], archive.read(descriptor['digest']))
            for descriptor in archive.manifests:
                client.put_manifest(repository, descriptor['digest'], descriptor['mediaType'],
                                    archive.read(descriptor['digest']), descriptor['digest'])
            top = archive.top
            client.put_manifest(repository, tag, top['mediaType'], archive.read(top['digest']), top['digest'])
            print(f'{service}: pushed {len(archive.blobs)} blobs ({sent} new), {len(archive.manifests)} manifests, '
                  f'index {top["digest"]} as {host}/{repository}:{tag}')
        for reference in (tag, top['digest']):
            reported, served, media_type, _ = client.manifest_digest(repository, reference)
            if reported != top['digest'] or served != top['digest'] or media_type != top['mediaType']:
                raise RegistryError(f'{service}: {reference} reads back as {reported} (bytes {served}, '
                                    f'{media_type}), pushed {top["digest"]}')
        print(f'{service}: read back {tag} and {top["digest"]}: digest matches')
        pinned[service] = f'{host}/{repository}:{tag}@{top["digest"]}'
    return pinned


# --- versions.toml and fixture -----------------------------------------------------------------

def table_span(text, key):
    header = re.search(rf'^\[images\.{re.escape(key)}\]\s*$', text, re.M)
    if not header:
        raise Refused(f'{MANIFEST}: no [images.{key}] table')
    following = re.compile(r'^\[', re.M).search(text, header.end())
    return header.end(), following.start() if following else len(text)


def pin_manifest(text, pinned):
    """versions.toml text with each service's target, current and status set and placeholder removed."""
    manifest = tomllib.loads(text)
    placeholders = {}
    for service, reference in pinned.items():
        key = f'cirrus-{service}'
        entry = manifest['images'].get(key) or {}
        if entry.get('status') != 'tbd' and entry.get('target') != reference:
            raise Refused(f'{MANIFEST}: {key} is already pinned to {entry.get("target")}, not {reference}')
        if entry.get('placeholder'):
            placeholders[entry['placeholder']] = reference
        start, end = table_span(text, key)
        body = text[start:end]
        for field, value in (('current', reference), ('target', reference), ('status', 'candidate')):
            body, count = re.subn(rf'^{field} = .*$', f'{field} = "{value}"', body, count=1, flags=re.M)
            if count != 1:
                raise Refused(f'{MANIFEST}: [images.{key}] has no {field} line')
        body = re.sub(r'^placeholder = .*\n', '', body, flags=re.M)
        text = text[:start] + body + text[end:]
    check = tomllib.loads(text)
    for service, reference in pinned.items():
        entry = check['images'][f'cirrus-{service}']
        assert entry['target'] == reference and entry['status'] == 'candidate' and 'placeholder' not in entry
    return text, placeholders


def pin_files(root, pinned):
    root = Path(root)
    manifest_text, placeholders = pin_manifest((root / MANIFEST).read_text(encoding='utf-8'), pinned)
    fixture = root / FIXTURE
    fixture_text = fixture.read_text(encoding='utf-8')
    for placeholder, reference in placeholders.items():
        fixture_text = fixture_text.replace(placeholder, reference)
    (root / MANIFEST).write_text(manifest_text, encoding='utf-8')
    fixture.write_text(fixture_text, encoding='utf-8')
    print(f'pinned {len(pinned)} images in {MANIFEST}; replaced {len(placeholders)} placeholders in {FIXTURE}')


def run_pins(root):
    result = subprocess.run([sys.executable, '-B', 'scripts/checks/pins.py'], cwd=root, capture_output=True,
                            text=True, check=False, timeout=TIMEOUT)
    print((result.stdout + result.stderr).strip()[-2000:])
    return result.returncode


# --- verify -------------------------------------------------------------------------------------

def verify(root, local, anonymous=True):
    manifest = tomllib.loads((Path(root) / MANIFEST).read_text(encoding='utf-8'))
    problems = []
    for service in SERVICES:
        entry = manifest['images'][f'cirrus-{service}']
        reference = entry.get('target', '')
        if entry.get('status') == 'tbd' or '@' not in reference:
            problems.append(f'cirrus-{service}: not pinned in {MANIFEST}')
            continue
        name, digest = reference.split('@')
        registry, _, _ = name.rpartition(':')
        host, _, repository = registry.partition('/')
        split_registry(registry.rsplit('/', 1)[0], local)
        client = Registry(host, plain_http=local, login=None if anonymous else credentials(host))
        try:
            reported, served, media_type, body = client.manifest_digest(repository, digest)
        except RegistryError as error:
            problems.append(f'cirrus-{service}: {error}')
            continue
        platforms = {f'{m["platform"]["os"]}/{m["platform"]["architecture"]}'
                     for m in json.loads(body).get('manifests', []) if 'platform' in m}
        if reported != digest or served != digest:
            problems.append(f'cirrus-{service}: {digest} reads back as {reported} (bytes {served})')
        elif media_type not in INDEX_TYPES or not set(PLATFORMS) <= platforms:
            problems.append(f'cirrus-{service}: {media_type} with platforms {sorted(platforms)}')
        else:
            print(f'cirrus-{service}: {reference} readable{" without credentials" if anonymous else ""}, '
                  f'platforms {", ".join(sorted(platforms))}')
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--commit', help='the full commit to publish; must be HEAD')
    parser.add_argument('--registry', default=REGISTRY, help=f'host/namespace (default {REGISTRY})')
    parser.add_argument('--tag', help='tag for the index (default git-<12 hex of the commit>)')
    parser.add_argument('--local-registry', action='store_true', help='plain HTTP to a loopback registry (dry run)')
    parser.add_argument('--check-source', action='store_true', help='only check --commit and the tree')
    parser.add_argument('--verify', action='store_true', help='read the pinned digests back without credentials')
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.verify:
            found = verify(root, args.local_registry)
            for problem in found:
                print(f'FAIL: {problem}')
            if not found:
                print('PASS: the five pinned service images read back with their digests')
            return 1 if found else 0
        if not args.commit:
            parser.error('--commit is required')
        tag = args.tag or f'git-{args.commit[:12]}'
        if not TAG.fullmatch(tag) or 'latest' in tag.lower():
            raise Refused(f'--tag "{tag}" is not a valid, non-floating tag')
        split_registry(args.registry, args.local_registry)
        problems = source_problems(root, args.commit)
        if not problems and not args.check_source:
            record = load_record(root)
            problems = record_problems(record, args.commit) or archive_problems(root, record)
        if problems:
            raise Refused('\n'.join(problems))
        if args.check_source:
            print(f'PASS: HEAD is {args.commit} and the tree is clean')
            return 0
        print(f'commit {args.commit}: archives match {OUT}/{RECORD}; publishing to {args.registry} as {tag}')
        pinned = push(root, args.registry, record, tag, args.local_registry)
        pin_files(root, pinned)
        if run_pins(root):
            print('FAIL: make pins does not pass after pinning')
            return 1
    except Refused as error:
        for line in str(error).splitlines():
            print(f'REFUSED: {line}')
        return 2
    except (RegistryError, OSError) as error:
        print(f'FAIL: {error}')
        return 1
    for service, reference in pinned.items():
        print(f'cirrus-{service}: {reference}')
    print('PASS: pushed, read back and pinned; review and commit infrastructure/versions.toml and the fixture')
    return 0


if __name__ == '__main__':
    sys.exit(main())
