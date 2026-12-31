"""Publish the five checked service images (S03, #61), and on request the migrations and
teacher-web images. Python 3.12+, standard library.

    python3 -B scripts/build/publish_service_images.py --commit <HEAD> --check-source
        refuse early unless HEAD is the given commit and the tree is clean
    python3 -B scripts/build/publish_service_images.py --commit <HEAD> [--registry R] [--tag T]
        push, read back, pin (make publish-service-images)
    python3 -B scripts/build/publish_service_images.py --verify
        read the pinned digests back, without credentials, with a pull-only token scope
        (after the packages are public; only publishing asks for pull,push)
    ... [--also migrations] [--also teacher-web]
        include those images in the same run (and in --verify)

Publishing pushes the OCI archives that `make service-images` built and checked
(.local/service-images/<service>.tar), byte for byte, through the registry's HTTP API. It does
not rebuild. It refuses before any network use unless:
- --commit is the full 40-hex HEAD and the tree is clean;
- .local/service-images/build.json (written by a passing `make service-images`) names that commit,
  a clean tree, both platforms and the no-cache rebuild, and lists all five services;
- each archive's SHA-256 is the recorded one, every blob in it hashes to its name, its index
  digest is the recorded one, and every platform config carries the label
  org.opencontainers.image.revision = --commit (scripts/release/release.py requires it).
It then pushes every blob, the platform manifests and the index (tag --tag, default
git-<12 hex of the commit>) to <registry>/cirrus-<service>, reads the index back by tag and by
digest and checks both against the local digest. Only when all five match does it write
infrastructure/versions.toml (target and current = <registry>/cirrus-<service>:<tag>@<digest>,
status "candidate", placeholder removed) and replace the five placeholders in the render fixture
(infrastructure/kubernetes/fixtures/values-fixture.yaml), then runs scripts/checks/pins.py.

Both files are computed before the first request, from the recorded index digests: a manifest
entry already pinned to another digest, or a placeholder the fixture does not name, is refused
before anything is pushed. After the readback they are written together: each goes to a temporary
file first, and if the second rename fails the first file is put back, so the pins are never
half written.

The release values template (S03-24, #209): when scripts/checks/release_values.py offers
--pin-images, it runs right after the pins, so the template's placeholder images become the new
pins (otherwise scripts/checks/pins.py refuses the template). Without that script or option,
the step is printed as the next thing to run; this step does not depend on #209's files.

--also is an opt-in, all or nothing with the five: nothing is pushed unless every image named
checks out. --also migrations needs the chart's Job image in the same build record
(`service_images.py --build --rebuild --also migrations`, .local/service-images/migrations.tar).
--also teacher-web needs .local/teacher-web/build.json from a passing `web_image.py --build
--release --rebuild` of the same commit and clean tree, and VITE_KEYSTONE_PROJECT_ID in the
environment equal to the project ID that record says is built in (the value is fixed in the
image; publishing one built for another project is refused). Including either changes nothing in
the five service images: each is its own build, archive and repository.

Trusted origins: the Authorization header, the credentials and every blob go only to the
registry's own origin (https://<host>, the same scheme, host and port), and plain HTTP only with
--local-registry to a loopback host. An upload Location elsewhere (another host, http:// on an
HTTPS registry, a user name in the URL) is refused before anything is sent to it. A bearer
challenge's token realm must be on the registry's origin (ghcr.io's is https://ghcr.io/token), or
named exactly with --token-url; any other realm is refused before the credentials leave.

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

web_image = service_images.web_image
SERVICES = tuple(service_images.SERVICES)
ALSO = ('migrations', 'teacher-web')
WEB_OUT, WEB_RECORD, PROJECT_SETTING = web_image.OUT, web_image.RECORD, web_image.PROJECT_SETTING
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


def record_problems(record, commit, also=()):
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
    if 'migrations' in also and 'migrations' not in (record.get('also') or {}):
        problems.append(f'{RECORD}: no migrations image: build with service_images.py --build --rebuild --also migrations '
                        '(make service-images ALSO=migrations)')
    return problems


def web_record_problems(web, commit, project_id):
    """The teacher-web build record (.local/teacher-web/build.json) against the publish."""
    where = f'{WEB_OUT}/{WEB_RECORD}'
    problems = web_image.project_id_problems(project_id, release=True)
    if web.get('commit') != commit:
        problems.append(f'{where} was built from {web.get("commit")}, not {commit}: run make web-image-release')
    if web.get('clean') is not True:
        problems.append(f'{where}: the tree was not clean during the build')
    if tuple(web.get('platforms') or ()) != PLATFORMS:
        problems.append(f'{where}: platforms {web.get("platforms")}, expected {list(PLATFORMS)}')
    if web.get('rebuild') is not True:
        problems.append(f'{where}: the build was not compared with a no-cache rebuild')
    if web.get('release') is not True:
        problems.append(f'{where}: not a release build (web_image.py --build --release)')
    if project_id and web.get('project_id') != project_id:
        problems.append(f'{where}: built for the Keystone project {web.get("project_id")!r}, '
                        f'not the {PROJECT_SETTING} given ({project_id})')
    return problems


def load_web_record(root):
    path = Path(root) / WEB_OUT / WEB_RECORD
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise Refused(f'{WEB_OUT}/{WEB_RECORD} is missing: run make web-image-release (it builds with --rebuild) first')
    except ValueError as error:
        raise Refused(f'{WEB_OUT}/{WEB_RECORD} is not JSON: {error}')


def targets(root, record, also=(), web=None):
    """{image name: (record entry, archive path)}: the five services, then the opted-in images."""
    root = Path(root)
    out = {s: (record['services'][s], root / OUT / record['services'][s].get('archive', f'{s}.tar')) for s in SERVICES}
    if 'migrations' in also:
        entry = record['also']['migrations']
        out['migrations'] = (entry, root / OUT / entry.get('archive', 'migrations.tar'))
    if 'teacher-web' in also:
        out['teacher-web'] = (web, root / WEB_OUT / web.get('archive', 'image.tar'))
    return out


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


def archive_problems(root, record, also=(), web=None):
    problems = []
    for service, (entry, path) in targets(root, record, also, web).items():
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
            for platform, labels in sorted(service_images.oci_labels(path).items()):
                problems += [f'{service} {platform}: {p}'
                             for p in service_images.revision_problems(labels, record.get('commit'))]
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


DEFAULT_PORTS = {'https': 443, 'http': 80}


def origin(url):
    """(scheme, host, port) of a URL, or None when it has a user name, no host or another scheme."""
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    try:
        port = parts.port
    except ValueError:
        return None
    if scheme not in DEFAULT_PORTS or not parts.hostname or '@' in parts.netloc:
        return None
    return scheme, parts.hostname.lower(), port or DEFAULT_PORTS[scheme]


def token_url_problems(url, local):
    """--token-url: an exact HTTPS URL (plain HTTP only to a loopback host with --local-registry)."""
    found = origin(url)
    if not found:
        return [f'--token-url "{url}" is not an http(s) URL with a host and no user name']
    if found[0] != 'https' and not (local and found[1] in ('localhost', '127.0.0.1', '::1')):
        return [f'--token-url "{url}" must be HTTPS (plain HTTP only to a loopback host with --local-registry)']
    return []


class Registry:
    """Just enough of the OCI distribution API to push and read manifests and blobs.

    Every request it sends, with or without credentials, goes to the registry's own origin; a
    token realm on another origin is used only when named exactly in token_urls.

    Bearer tokens are asked for scope repository:<name>:pull unless push=True: --verify only reads,
    and GHCR refuses an anonymous token for a pull,push scope even on a public package (#61)."""

    def __init__(self, host, plain_http=False, login=None, token_urls=(), push=False):
        self.host, self.login = host, login
        self.actions = 'pull,push' if push else 'pull'
        self.base = f'{"http" if plain_http else "https"}://{host}'
        self.origin = origin(self.base)
        if not self.origin:
            raise RegistryError(f'registry host "{host}" is not a host[:port]')
        self.token_urls = tuple(token_urls)
        self.opener = urllib.request.build_opener(NoRedirect)
        self.bearer = {}

    def trusted_realm(self, realm):
        """True for a token endpoint on the registry's origin, or one named exactly in token_urls."""
        return bool(realm) and (origin(realm) == self.origin or realm in self.token_urls)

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
        realm = fields.get('realm', '')
        # Checked before anything is sent: the Basic credentials go to this URL.
        if '?' in realm or '#' in realm or not self.trusted_realm(realm):
            raise RegistryError(f'{self.host}: token realm "{realm}" is not the registry\'s own origin '
                                f'({self.base}) nor a --token-url; refusing to send credentials to it')
        query = {'service': fields.get('service', ''), 'scope': f'repository:{repository}:{self.actions}'}
        request = urllib.request.Request(realm + '?' + urllib.parse.urlencode(query))
        if self.login:
            request.add_header('Authorization', 'Basic ' + base64.b64encode(':'.join(self.login).encode()).decode())
        try:
            with self.opener.open(request, timeout=TIMEOUT) as response:
                reply = json.loads(response.read())
        except urllib.error.HTTPError as error:
            if self.login:
                raise RegistryError(f'{self.host}: the token service refused ({error.code}) scope '
                                    f'{self.actions}; check the credentials')
            raise RegistryError(f'{self.host}: the token service refused ({error.code}) an anonymous {self.actions} '
                                f'token for {repository}; is the package public?')
        issued = reply.get('token') or reply.get('access_token')
        if not issued:
            raise RegistryError(f'{self.host}: the token service gave no token')
        self.bearer[repository] = 'Bearer ' + issued

    def request(self, method, repository, path, data=None, headers=None, url=None):
        """(status, headers, body). Retries once after a 401 challenge."""
        target = url or f'{self.base}/v2/{repository}/{path}'
        if origin(target) != self.origin:
            # Never reached through push_blob, which checks first; a guard for any other caller.
            raise RegistryError(f'{self.host}: refusing to send to {target}, not the registry\'s origin {self.base}')
        for attempt in range(2):
            request = urllib.request.Request(target, data=data, method=method)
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
        # Redact the whole reply first: cut first, a credential split at the cut would no longer match.
        return RegistryError(self.redact(f'{what}: HTTP {status} {body.decode("utf-8", "replace")}')[:400])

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
        if origin(location) != self.origin:
            # Same scheme, host and port: an http:// Location on an HTTPS registry is refused too,
            # since the blob and the Authorization header would follow it.
            raise RegistryError(f'{repository}: upload location {location} is not on the registry\'s origin '
                                f'{self.base}; nothing sent to it')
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

def planned_references(root, registry, record, tag, local, also=(), web=None):
    """{image: reference} the push will produce: host/namespace/cirrus-<image>:<tag>@<recorded index>."""
    host, namespace = split_registry(registry, local)
    return {service: f'{host}/{namespace}/cirrus-{service}:{tag}@{entry["index"]}'
            for service, (entry, _) in targets(root, record, also, web).items()}


def push(root, registry, record, tag, local, also=(), web=None, token_urls=()):
    """{image: reference}, after every index is read back with the local digest."""
    host, namespace = split_registry(registry, local)
    client = Registry(host, plain_http=local, login=credentials(host), token_urls=token_urls, push=True)
    pinned = {}
    for service, (_, path) in targets(root, record, also, web).items():
        repository = f'{namespace}/cirrus-{service}'
        with Archive(path) as archive:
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


def pinned_texts(root, pinned):
    """{relative path: (old text, new text)} for versions.toml and the fixture. Raises Refused
    for an entry pinned to another digest or a placeholder the fixture does not name, so it is
    called before the push as well as after it."""
    root = Path(root)
    old_manifest = (root / MANIFEST).read_text(encoding='utf-8')
    manifest_text, placeholders = pin_manifest(old_manifest, pinned)
    old_fixture = (root / FIXTURE).read_text(encoding='utf-8')
    fixture_text = old_fixture
    for placeholder, reference in placeholders.items():
        if placeholder not in fixture_text:
            raise Refused(f'{FIXTURE}: does not name {placeholder}, the placeholder {MANIFEST} lists')
        fixture_text = fixture_text.replace(placeholder, reference)
    return {MANIFEST: (old_manifest, manifest_text), FIXTURE: (old_fixture, fixture_text)}, len(placeholders)


def write_together(root, texts):
    """Write {relative path: (old, new)} as one change: every new text goes to a temporary file
    beside its target, then each is renamed into place; if any step fails, the files already
    replaced get their old text back and the temporary files are removed."""
    root = Path(root)
    staged, replaced = [], []
    try:
        for rel, (_, new) in texts.items():
            target = root / rel
            temporary = target.with_name(f'.{target.name}.pin-{os.getpid()}')
            temporary.write_text(new, encoding='utf-8')
            os.chmod(temporary, target.stat().st_mode & 0o777)
            staged.append((rel, temporary))
        for rel, temporary in staged:
            os.replace(temporary, root / rel)
            replaced.append(rel)
    except OSError:
        for rel in replaced:
            (root / rel).write_text(texts[rel][0], encoding='utf-8')
        raise
    finally:
        for _, temporary in staged:
            temporary.unlink(missing_ok=True)


def pin_files(root, pinned):
    texts, replaced = pinned_texts(root, pinned)
    write_together(root, texts)
    print(f'pinned {len(pinned)} images in {MANIFEST}; replaced {replaced} placeholders in {FIXTURE}')


RELEASE_VALUES = 'scripts/checks/release_values.py'
RELEASE_VALUES_NEXT = (f'NEXT: if this tree has a release values template (S03-24, #209), pin its images to these '
                       f'digests: make release-values-pin (python3 -B {RELEASE_VALUES} --pin-images), then make pins')


def run_release_values(root):
    """0 when the release values template was pinned or there is nothing to run here; else 1.
    Runs `release_values.py --pin-images` only when the script exists and offers the option."""
    script = Path(root) / RELEASE_VALUES
    if not script.is_file():
        print(f'{RELEASE_VALUES} is not in this tree; nothing else to pin here.\n{RELEASE_VALUES_NEXT}')
        return 0
    command = [sys.executable, '-B', RELEASE_VALUES]
    offered = subprocess.run([*command, '--help'], cwd=root, capture_output=True, text=True, check=False,
                             timeout=TIMEOUT)
    if offered.returncode or '--pin-images' not in offered.stdout:
        print(f'{RELEASE_VALUES} has no --pin-images here; nothing else was pinned.\n{RELEASE_VALUES_NEXT}')
        return 0
    result = subprocess.run([*command, '--pin-images'], cwd=root, capture_output=True, text=True, check=False,
                            timeout=TIMEOUT)
    print((result.stdout + result.stderr).strip()[-2000:])
    return result.returncode


def run_pins(root):
    result = subprocess.run([sys.executable, '-B', 'scripts/checks/pins.py'], cwd=root, capture_output=True,
                            text=True, check=False, timeout=TIMEOUT)
    print((result.stdout + result.stderr).strip()[-2000:])
    return result.returncode


# --- verify -------------------------------------------------------------------------------------

def verify(root, local, anonymous=True, also=()):
    manifest = tomllib.loads((Path(root) / MANIFEST).read_text(encoding='utf-8'))
    problems = []
    for service in (*SERVICES, *also):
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
    parser.add_argument('--also', action='append', choices=ALSO, default=[],
                        help='also publish (or --verify) this image; repeat for both')
    parser.add_argument('--token-url', action='append', default=[],
                        help='trust this exact token endpoint when it is not on the registry\'s origin '
                             '(not needed for ghcr.io: https://ghcr.io/token is its own origin)')
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    also = tuple(dict.fromkeys(args.also))
    try:
        if args.verify:
            found = verify(root, args.local_registry, also=also)
            for problem in found:
                print(f'FAIL: {problem}')
            if not found:
                print(f'PASS: the {len(SERVICES) + len(also)} pinned images read back with their digests')
            return 1 if found else 0
        if not args.commit:
            parser.error('--commit is required')
        tag = args.tag or f'git-{args.commit[:12]}'
        if not TAG.fullmatch(tag) or 'latest' in tag.lower():
            raise Refused(f'--tag "{tag}" is not a valid, non-floating tag')
        split_registry(args.registry, args.local_registry)
        problems = [p for url in args.token_url for p in token_url_problems(url, args.local_registry)]
        problems += source_problems(root, args.commit)
        project_id = os.environ.get(PROJECT_SETTING, '')
        if 'teacher-web' in also:
            problems += web_image.project_id_problems(project_id, release=True)
        web = None
        if not problems and not args.check_source:
            record = load_record(root)
            problems = record_problems(record, args.commit, also)
            if 'teacher-web' in also:
                web = load_web_record(root)
                problems += web_record_problems(web, args.commit, project_id)
            problems = problems or archive_problems(root, record, also, web)
        if problems:
            raise Refused('\n'.join(problems))
        if args.check_source:
            print(f'PASS: HEAD is {args.commit} and the tree is clean')
            return 0
        shown = f'{OUT}/{RECORD}' + (f' and {WEB_OUT}/{WEB_RECORD}' if web else '')
        # Everything that can refuse is decided here, before the first request to the registry.
        planned = planned_references(root, args.registry, record, tag, args.local_registry, also, web)
        pinned_texts(root, planned)
        print(f'commit {args.commit}: archives match {shown}; publishing {len(SERVICES) + len(also)} images '
              f'to {args.registry} as {tag}')
        pinned = push(root, args.registry, record, tag, args.local_registry, also, web, tuple(args.token_url))
        if pinned != planned:
            raise RegistryError(f'pushed {pinned}, planned {planned}')
        pin_files(root, pinned)
        if run_release_values(root):
            print(f'FAIL: {MANIFEST} and {FIXTURE} are pinned, but {RELEASE_VALUES} --pin-images failed '
                  f'(above); fix it, then run make release-values-pin and make pins')
            return 1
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
