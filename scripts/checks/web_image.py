"""S03-24: the teacher-web image (infrastructure/docker/teacher-web). Python 3.12+, standard library.

    python3 -B scripts/checks/web_image.py --config         the recipe's rules (part of make validate)
    python3 -B scripts/checks/web_image.py --dist DIR       a built apps/web dist/ folder
    python3 -B scripts/checks/web_image.py --image REF [--platform P]
                                                            the dist/ inside an image, then the image run
    python3 -B scripts/checks/web_image.py --build [--release] [--rebuild]
                                                            make web-image / make web-image-release:
                                                            build and check (needs Docker)

--dist and --image reject a demo build: no mockServiceWorker.js and no Mock Service Worker
(MSW) code anywhere, only index.html and assets/<file>, no source map, no inline script (the
page's Content-Security-Policy allows none), and the REST client's Keystone token call present.

--image also checks the image configuration (user 10001:10001, port 8080, nginx in the
foreground, no build-time VITE_ settings left in its environment), then runs it read-only,
without capabilities and with no outside network, and probes it from the pinned Python image
on the same private network: the page and every asset it references, the security headers,
404 for anything else (including /mockServiceWorker.js) and refusal of every method but GET
and HEAD.

--build runs the BuildKit pinned in infrastructure/versions.toml in a throwaway container
(privileged, as `docker buildx` runs its own) and calls its buildctl directly, so the host
needs Docker only. It builds linux/amd64 and linux/arm64 into .local/teacher-web/image.tar
(OCI), loads each platform into Docker from the same build, checks that the loaded image is
the one in the index, and runs --image on each. A platform that is not the host's runs under
emulation: that is not a test on the target CPU. --rebuild builds again without cache and
compares the digests.

The Keystone project the teacher signs in to is fixed in the image at build time: --build
reads VITE_KEYSTONE_PROJECT_ID from the environment (make web-image VITE_KEYSTONE_PROJECT_ID=<id>)
and passes it as the build argument of the same name. It is visible to every browser, so it
is never a secret, but no real value is committed. A local or test build (make web-image) may
leave it empty: the sign-in form then asks for it. A release build (--release, make
web-image-release) stops before anything is built when it is empty or not the shape Keystone
gives project IDs (32 lowercase hex digits). Whenever a value is given, it must have that
shape and the built JavaScript must contain it. Downloads: the base images, npm and the npm packages of the lockfile.

A passing --build --release --rebuild writes .local/teacher-web/build.json: the commit, whether the
tree was clean before and after, the project ID built in, the archive's SHA-256 and the index
digest. scripts/build/publish_service_images.py --also teacher-web publishes only an archive that
record vouches for, and only when its VITE_KEYSTONE_PROJECT_ID is the recorded one.
Exit 0 = PASS, 1 = FAIL, 2 = usage or Docker problem.
"""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import uuid

ROOT = Path(__file__).resolve().parents[2]
RECIPE = 'infrastructure/docker/teacher-web'
DOCKERFILE = f'{RECIPE}/Dockerfile'
IGNORE = f'{RECIPE}/Dockerfile.dockerignore'
NGINX = f'{RECIPE}/nginx.conf'
HEADERS = f'{RECIPE}/security-headers.conf'
MANIFEST = 'infrastructure/versions.toml'
OUT = '.local/teacher-web'
RECORD = 'build.json'
PLATFORMS = ('linux/amd64', 'linux/arm64')
# Fixed build time (2026-11-22T00:00:00Z), as in scripts/build/reproducible-sample.sh.
SOURCE_DATE_EPOCH = '1795305600'
TIMEOUT = int(os.environ.get('CIRRUS_CI_CHECK_TIMEOUT', '900'))

# What the chart and the gateway rely on (charts/cirrus/values.yaml services.teacher-web,
# gateway/ingressroutes.yaml cirrus-teacher-web). scripts/checks/k8s_render.py imports these.
PORT = 8080
USER = '10001:10001'
HEALTH_PATH = '/healthz'
HTML_ROOT = '/usr/share/cirrus/teacher-web'
ENTRYPOINT = ['nginx', '-g', 'daemon off;']
# The served files: index.html and one level of Vite's content-hashed assets.
ASSET = re.compile(r'assets/[A-Za-z0-9][A-Za-z0-9._-]*')
# Strings that only Mock Service Worker brings into a bundle: its worker script name, its log
# prefix and its worker handshake message (all three are in the demo chunk of msw 3.0.7).
MSW_MARKERS = ('mockServiceWorker', '[MSW]', 'INTEGRITY_CHECK_REQUEST')
# The REST client's Keystone sign-in call (apps/web/src/api/rest-client.ts). A demo build
# does not contain it.
REST_MARKER = '/auth/tokens'
# Keystone's project IDs: uuid4().hex, 32 lowercase hex digits (as in swift_container_plan.py).
PROJECT_ID = re.compile(r'[0-9a-f]{32}', re.ASCII)
PROJECT_SETTING = 'VITE_KEYSTONE_PROJECT_ID'
CSP_REQUIRED = ("default-src 'none'", "script-src 'self'", "connect-src 'self'", "worker-src 'none'",
                "object-src 'none'", "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'")
HEADERS_REQUIRED = {'x-content-type-options': 'nosniff', 'referrer-policy': 'no-referrer',
                    'x-frame-options': 'DENY', 'cross-origin-opener-policy': 'same-origin'}
VITE_SETTINGS = ('VITE_API_BASE', 'VITE_KEYSTONE_BASE', 'VITE_KEYSTONE_USER_DOMAIN',
                 'VITE_KEYSTONE_PROJECT_ID')


# --- dist/ ---------------------------------------------------------------------------------

def project_id_problems(value, release):
    """Problems with the project ID for a build. Empty is allowed only outside a release."""
    if not value:
        return [f'{PROJECT_SETTING} is empty: a release build needs the Keystone project '
                '(make web-image-release VITE_KEYSTONE_PROJECT_ID=<id>)'] if release else []
    if not PROJECT_ID.fullmatch(value):
        return [f'{PROJECT_SETTING} is not a Keystone project ID (32 lowercase hex digits): {value!r}']
    return []


def dist_problems(dist, project_id=''):
    """Problems with a built dist/ folder: anything that is not the REST build."""
    dist = Path(dist)
    project_seen = False
    if not (dist / 'index.html').is_file():
        return [f'{dist}: no index.html']
    problems, scripts, rest = [], [], False
    for path in sorted(p for p in dist.rglob('*') if not p.is_dir()):
        rel = path.relative_to(dist).as_posix()
        if path.is_symlink() or not path.is_file():
            problems.append(f'{rel}: not a regular file')
            continue
        if 'mockserviceworker' in rel.lower():
            problems.append(f'{rel}: the MSW worker script must not be in a REST build')
        elif rel != 'index.html' and not ASSET.fullmatch(rel):
            problems.append(f'{rel}: only index.html and assets/<file> are served')
        if rel.endswith('.map'):
            problems.append(f'{rel}: source maps are not shipped')
        text = path.read_bytes().decode('utf-8', 'replace')
        problems += [f'{rel}: contains MSW code ({marker!r})' for marker in MSW_MARKERS if marker in text]
        if rel.endswith('.js'):
            scripts.append(rel)
            rest = rest or REST_MARKER in text
            project_seen = project_seen or bool(project_id) and project_id in text
    if not scripts:
        problems.append('no JavaScript under assets/')
    elif not rest:
        problems.append(f'no JavaScript contains the REST client ({REST_MARKER!r}): '
                        'built without VITE_API_MODE=rest?')
    if project_id and scripts and not project_seen:
        problems.append(f'no JavaScript contains the project ID {project_id}: '
                        f'built without the {PROJECT_SETTING} build argument?')
    index = (dist / 'index.html').read_text(encoding='utf-8', errors='replace')
    for tag in re.findall(r'<script\b[^>]*>', index, re.I):
        if not re.search(r'\ssrc=', tag, re.I):
            problems.append("index.html: inline <script>; the Content-Security-Policy allows only 'self'")
    for ref in re.findall(r'(?:src|href)="([^"]+)"', index):
        if not ref.startswith('/assets/') or not (dist / ref.lstrip('/')).is_file():
            problems.append(f'index.html: references {ref}, which is not a file under /assets/')
    return problems


# --- the recipe (static) -------------------------------------------------------------------

def stages(dockerfile):
    """[(FROM line, body lines)] of a Dockerfile, with continuation lines joined."""
    text = re.sub(r'\\\n', ' ', dockerfile)
    out = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        if re.match(r'FROM\s', stripped, re.I):
            out.append((stripped, []))
        elif out:
            out[-1][1].append(stripped)
    return out


def config_problems(root=ROOT):
    root = Path(root)
    manifest = tomllib.loads((root / MANIFEST).read_text(encoding='utf-8'))
    images = manifest.get('images', {})
    node, nginx = images.get('node', {}).get('target'), images.get('nginx-unprivileged', {}).get('target')
    problems = []
    found = stages((root / DOCKERFILE).read_text(encoding='utf-8'))
    if len(found) != 2:
        return [f'{DOCKERFILE}: expected two stages (build, runtime), found {len(found)}']
    (build_from, build), (run_from, run) = found
    if build_from != f'FROM --platform=$BUILDPLATFORM {node} AS build':
        problems.append(f'{DOCKERFILE}: the build stage must be "FROM --platform=$BUILDPLATFORM '
                        f'<images.node> AS build" ({node})')
    if run_from != f'FROM {nginx}':
        problems.append(f'{DOCKERFILE}: the runtime stage must be "FROM <images.nginx-unprivileged>" ({nginx})')
    build_text = '\n'.join(build)
    if not re.search(r'^ENV VITE_API_MODE=rest\b', build_text, re.M):
        problems.append(f'{DOCKERFILE}: the build stage must set ENV VITE_API_MODE=rest '
                        '(vite.config.ts reads the environment; otherwise it builds the demo)')
    if re.search(r'^ARG VITE_API_MODE\b', build_text, re.M):
        problems.append(f'{DOCKERFILE}: VITE_API_MODE must not be a build argument')
    if not re.search(r'^ARG VITE_KEYSTONE_PROJECT_ID=$', build_text, re.M):
        problems.append(f'{DOCKERFILE}: ARG VITE_KEYSTONE_PROJECT_ID must have an empty default')
    if not re.search(r'^RUN npm ci\b', build_text, re.M):
        problems.append(f'{DOCKERFILE}: dependencies must come from the lockfile (npm ci)')
    if not re.search(r'^ADD --checksum=sha256:[0-9a-f]{64} ', build_text, re.M):
        problems.append(f'{DOCKERFILE}: npm must be fetched with ADD --checksum=sha256:<64 hex>')
    for line in run:
        word = line.split()[0].upper()
        if word in ('RUN', 'ADD', 'ARG', 'ENV'):
            problems.append(f'{DOCKERFILE}: the runtime stage must not have {word} '
                            '(no per-platform step, no build setting in the image)')
    if not any(line.startswith('COPY --from=build --chown=0:0 ') for line in run):
        problems.append(f'{DOCKERFILE}: dist/ must be copied as --chown=0:0 (read-only to the server user)')
    if f'USER {USER}' not in run:
        problems.append(f'{DOCKERFILE}: the runtime stage must end as USER {USER} (charts/cirrus serviceSecurity)')
    if f'EXPOSE {PORT}' not in run:
        problems.append(f'{DOCKERFILE}: the runtime stage must EXPOSE {PORT}')
    if f'ENTRYPOINT {json.dumps(ENTRYPOINT)}' not in run:
        problems.append(f'{DOCKERFILE}: ENTRYPOINT must start nginx directly: {json.dumps(ENTRYPOINT)}')

    ignore = [line.strip() for line in (root / IGNORE).read_text(encoding='utf-8').splitlines()
              if line.strip() and not line.lstrip().startswith('#')]
    if not ignore or ignore[0] != '*':
        problems.append(f'{IGNORE}: must start with "*" and add back only what the build needs')
    for line in ignore:
        if line.startswith('!') and re.search(r'public|\.env|tests/|node_modules|dist', line):
            problems.append(f'{IGNORE}: must not send {line[1:]}')
    for needed in ('**/.env', '**/.env.*'):
        if needed not in ignore:
            problems.append(f'{IGNORE}: must exclude {needed}')

    conf = (root / NGINX).read_text(encoding='utf-8')
    code = '\n'.join(line.split('#', 1)[0] for line in conf.splitlines())
    if re.findall(r'^\s*listen\s+([^;]+);', code, re.M) != [str(PORT)]:
        problems.append(f'{NGINX}: must listen on {PORT} only')
    for word in ('proxy_pass', 'fastcgi_pass', 'uwsgi_pass', 'scgi_pass', 'grpc_pass', 'autoindex on', 'alias'):
        if re.search(rf'\b{word}\b', code):
            problems.append(f'{NGINX}: "{word}" is not allowed in a static file server')
    if not re.search(r'^\s*pid\s+/tmp/', code, re.M):
        problems.append(f'{NGINX}: pid must be under /tmp (read-only root filesystem)')
    for temp in re.findall(r'^\s*(\w+_temp_path)\s+(\S+);', code, re.M):
        if not temp[1].startswith('/tmp/'):
            problems.append(f'{NGINX}: {temp[0]} must be under /tmp')
    if re.findall(r'^\s*root\s+([^;]+);', code, re.M) != [HTML_ROOT]:
        problems.append(f'{NGINX}: root must be {HTML_ROOT}, where the Dockerfile copies dist/')
    if not re.search(r'^\s*server_tokens\s+off;', code, re.M):
        problems.append(f'{NGINX}: server_tokens must be off')
    for location, body in re.findall(r'location\s+([^{]+?)\s*\{((?:[^{}]|\{[^{}]*\})*)\}', code):
        if location == f'= {HEALTH_PATH}':
            continue
        if 'include /etc/nginx/cirrus/security-headers.conf;' not in body:
            problems.append(f'{NGINX}: location {location} must include security-headers.conf')
        if 'try_files' in body and 'limit_except GET { deny all; }' not in body:
            problems.append(f'{NGINX}: location {location} serves files and must allow GET/HEAD only')
    csp = re.search(r'add_header Content-Security-Policy "([^"]+)" always;',
                    (root / HEADERS).read_text(encoding='utf-8'))
    if not csp:
        problems.append(f'{HEADERS}: no Content-Security-Policy')
    else:
        problems += [f'{HEADERS}: Content-Security-Policy lacks "{d}"' for d in CSP_REQUIRED if d not in csp[1]]
        if 'unsafe' in csp[1]:
            problems.append(f'{HEADERS}: Content-Security-Policy must not allow unsafe sources')
    return problems


# --- probe (runs inside a container on the private network) --------------------------------

def fetch(host, port, method, path):
    conn = http.client.HTTPConnection(host, port, timeout=10)
    try:
        conn.request(method, path, headers={'Connection': 'close'})
        response = conn.getresponse()
        return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
    finally:
        conn.close()


def header_problems(where, headers):
    problems = []
    csp = headers.get('content-security-policy', '')
    problems += [f'{where}: Content-Security-Policy lacks "{d}"' for d in CSP_REQUIRED if d not in csp]
    for name, value in HEADERS_REQUIRED.items():
        if headers.get(name) != value:
            problems.append(f'{where}: {name} is {headers.get(name)!r}, expected {value!r}')
    if re.search(r'\d', headers.get('server', '')):
        problems.append(f'{where}: Server header shows a version ({headers["server"]})')
    return problems


def probe(url):
    """Problems seen from a client of a running teacher-web container."""
    host, _, port = url.removeprefix('http://').rstrip('/').partition(':')
    port = int(port or 80)
    problems = []
    status, headers, body = fetch(host, port, 'GET', '/')
    if status != 200 or not headers.get('content-type', '').startswith('text/html'):
        return [f'GET /: {status} {headers.get("content-type")}, expected 200 text/html']
    problems += header_problems('GET /', headers)
    if headers.get('cache-control') != 'no-cache':
        problems.append(f'GET /: Cache-Control {headers.get("cache-control")!r}, expected no-cache')
    page = body.decode('utf-8', 'replace')
    assets = sorted(set(re.findall(r'(?:src|href)="(/assets/[^"]+)"', page)))
    if not assets:
        problems.append('GET /: the page references no /assets/ file')
    for path in ['/index.html'] + assets:
        status, headers, _ = fetch(host, port, 'GET', path)
        if status != 200:
            problems.append(f'GET {path}: {status}, expected 200')
            continue
        problems += header_problems(f'GET {path}', headers)
        if path.startswith('/assets/') and 'immutable' not in headers.get('cache-control', ''):
            problems.append(f'GET {path}: assets must be cached as immutable')
        kind = headers.get('content-type', '')
        if path.endswith('.js') and 'javascript' not in kind:
            problems.append(f'GET {path}: Content-Type {kind!r}, expected JavaScript (nosniff)')
        if path.endswith('.css') and not kind.startswith('text/css'):
            problems.append(f'GET {path}: Content-Type {kind!r}, expected text/css (nosniff)')
    status, _, _ = fetch(host, port, 'GET', HEALTH_PATH)
    if status != 200:
        problems.append(f'GET {HEALTH_PATH}: {status}, expected 200 (readiness probe)')
    for path in ('/mockServiceWorker.js', '/assets/', '/assets/missing.js', '/.env', '/src/main.tsx',
                 '/package.json', '/index.htm', '/api/v1/auth/me', '/identity/v3/auth/tokens'):
        status, headers, _ = fetch(host, port, 'GET', path)
        if status != 404:
            problems.append(f'GET {path}: {status}, expected 404')
        elif path == '/mockServiceWorker.js':
            problems += header_problems(f'GET {path}', headers)
    for path in ('/..%2fetc/passwd', '/assets/..%2f..%2fetc/passwd', '/assets/%2e%2e/%2e%2e/etc/passwd'):
        status, _, body = fetch(host, port, 'GET', path)
        if status not in (400, 404) or b'root:' in body:
            problems.append(f'GET {path}: {status}, expected 400 or 404 (no path traversal)')
    status, _, _ = fetch(host, port, 'HEAD', '/')
    if status != 200:
        problems.append(f'HEAD /: {status}, expected 200')
    for method, path in (('POST', '/'), ('PUT', '/index.html'), ('DELETE', assets[0] if assets else '/'),
                         ('PATCH', '/'), ('OPTIONS', '/')):
        status, _, _ = fetch(host, port, method, path)
        if status not in (403, 405):
            problems.append(f'{method} {path}: {status}, expected 403 or 405 (GET and HEAD only)')
    return problems


# --- Docker --------------------------------------------------------------------------------

def docker(*args, check=True, timeout=TIMEOUT, **kwargs):
    result = subprocess.run(['docker', *args], capture_output=True, timeout=timeout, check=False, **kwargs)
    if check and result.returncode:
        err = result.stderr.decode('utf-8', 'replace') if isinstance(result.stderr, bytes) else result.stderr
        raise RuntimeError(f'docker {" ".join(args[:2])} failed: {err.strip()[-3000:]}')
    return result


# The OCI revision label: the commit the image was built from (scripts/release/release.py checks it).
REVISION_LABEL = 'org.opencontainers.image.revision'
COMMIT = re.compile(r'[0-9a-f]{40}')


def revision_problems(labels, revision=None):
    """The revision label of one image config: a full commit, and `revision` when it is given."""
    found = (labels or {}).get(REVISION_LABEL)
    if not found:
        return [f'no {REVISION_LABEL} label (scripts/release/release.py refuses an image without it)']
    if not COMMIT.fullmatch(found):
        return [f'{REVISION_LABEL} is {found!r}, not a full 40-character commit']
    if revision is not None and found != revision:
        return [f'{REVISION_LABEL} is {found}, expected {revision}']
    return []


def oci_labels(archive):
    """{platform: config labels} of every platform image in a buildctl OCI tar."""
    with tarfile.open(archive) as tar:
        def blob(digest):
            return json.load(tar.extractfile(f'blobs/sha256/{digest.removeprefix("sha256:")}'))
        top = json.load(tar.extractfile('index.json'))['manifests'][0]['digest']
        document = blob(top)
        entries = document['manifests'] if 'manifests' in document else [{'digest': top}]
        out = {}
        for entry in entries:
            config = blob(blob(entry['digest'])['config']['digest'])
            out[f'{config.get("os")}/{config.get("architecture")}'] = (config.get('config') or {}).get('Labels') or {}
        return out


def source_revision(root):
    """HEAD of the checkout the build context comes from. The context is the working tree, not a
    commit, so any change or untracked file means HEAD does not name what would be built."""
    def git(*args):
        # -c safe.directory: the checkout may belong to another uid inside the CI container.
        result = subprocess.run(['git', '-c', f'safe.directory={root}', '-C', str(root), *args],
                                capture_output=True, text=True, check=False, timeout=60)
        if result.returncode:
            raise RuntimeError(f'git {args[0]} in {root} failed: {result.stderr.strip()[-500:]}')
        return result.stdout
    commit = git('rev-parse', '--verify', 'HEAD^{commit}').strip()
    if not COMMIT.fullmatch(commit):
        raise RuntimeError(f'HEAD of {root} is {commit!r}, not a full commit')
    changed = git('status', '--porcelain', '--untracked-files=all', '--ignore-submodules=none').splitlines()
    if changed:
        listed = ', '.join(line[3:] for line in changed[:5]) + (' ...' if len(changed) > 5 else '')
        raise RuntimeError(f'the tree in {root} has changes ({listed}); commit first, so the '
                           f'{REVISION_LABEL} label names exactly what is built')
    return commit


def source_state(root):
    """(commit, clean) of the checkout: HEAD and whether `git status` lists anything. Build
    outputs live in .local/, which git ignores, so building does not make the tree dirty."""
    def git(*args):
        # -c safe.directory: the checkout may belong to another uid inside the CI container.
        result = subprocess.run(['git', '-c', f'safe.directory={root}', '-C', str(root), *args],
                                capture_output=True, text=True, check=False, timeout=60)
        if result.returncode:
            raise RuntimeError(f'git {" ".join(args)} failed: {result.stderr.strip()[-300:]}')
        return result.stdout
    return git('rev-parse', 'HEAD').strip(), not git('status', '--porcelain', '--untracked-files=all').strip()


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            digest.update(chunk)
    return 'sha256:' + digest.hexdigest()


def pinned(name, root=ROOT):
    return tomllib.loads((Path(root) / MANIFEST).read_text(encoding='utf-8'))['images'][name]['target']


def image_config_problems(info, revision=None):
    """revision: the commit the label must name; None for an unlabelled local build of a changed tree."""
    config = info.get('Config') or {}
    problems = [f'image {p}' for p in revision_problems(config.get('Labels'), revision)] if revision else []
    if config.get('User') != USER:
        problems.append(f'image user is {config.get("User")!r}, expected {USER!r}')
    if f'{PORT}/tcp' not in (config.get('ExposedPorts') or {}):
        problems.append(f'image does not expose {PORT}/tcp')
    if config.get('Entrypoint') != ENTRYPOINT or config.get('Cmd'):
        problems.append(f'image entrypoint {config.get("Entrypoint")} {config.get("Cmd")}, expected {ENTRYPOINT}')
    leaked = [e.split('=', 1)[0] for e in config.get('Env') or [] if e.startswith('VITE_')]
    if leaked:
        problems.append(f'image environment carries build settings: {", ".join(leaked)}')
    return problems


def extract_dist(ref, platform, into):
    """Copy HTML_ROOT out of the image into `into`: (the folder, files not owned by root)."""
    created = docker('create', '--platform', platform, ref, text=True).stdout.strip()
    try:
        archive = docker('cp', f'{created}:{HTML_ROOT}', '-').stdout
    finally:
        docker('rm', '-f', created, check=False)
    tar = Path(into) / 'html.tar'
    tar.write_bytes(archive)
    with tarfile.open(tar) as handle:
        owned = sorted(m.name for m in handle.getmembers() if (m.uid, m.gid) != (0, 0))
        handle.extractall(into, filter='data')
    return Path(into) / PurePosixPath(HTML_ROOT).name, owned


def loaded_image_matches(loaded, manifest, config):
    """Docker inspect reports a config ID on classic storage or a manifest ID on containerd storage."""
    return loaded in (config, manifest)


def check_image(ref, platform, root=ROOT, project_id='', revision=None):
    info = json.loads(docker('image', 'inspect', ref, text=True).stdout)[0]
    arch = f'{info.get("Os")}/{info.get("Architecture")}'
    problems = [] if arch == platform else [f'{ref}: platform {arch}, expected {platform}']
    problems += [f'{ref}: {p}' for p in image_config_problems(info, revision)]
    with tempfile.TemporaryDirectory() as temp:
        folder, owned = extract_dist(ref, platform, temp)
        problems += [f'{ref} dist: {p}' for p in dist_problems(folder, project_id)]
        problems += [f'{ref} dist: {name} is not owned by root:root' for name in owned]
    prefix = f'cirrus-web-{uuid.uuid4().hex[:10]}'
    network, web, client = f'{prefix}-net', f'{prefix}-web', f'{prefix}-probe'
    hardened = ['--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
                '--pids-limit', '64']
    try:
        docker('network', 'create', '--internal', network)
        docker('run', '-d', '--name', web, '--network', network, '--network-alias', 'web', '--platform', platform,
               *hardened, '--user', USER, '--memory', '64m', '--tmpfs', '/tmp:size=16m', ref)
        result = docker('run', '--name', client, '--network', network, *hardened, '--user', '65534:65534',
                        '--memory', '64m', '-v', f'{Path(root).resolve() / "scripts/checks"}:/cirrus/scripts/checks:ro',
                        pinned('python', root), 'python3', '-I', '-B', '/cirrus/scripts/checks/web_image.py',
                        '--probe', f'http://web:{PORT}', '--wait', check=False, text=True, timeout=300)
        lines = [line for line in result.stdout.splitlines() if line.startswith('{')]
        if not lines:
            logs = docker('logs', web, check=False, text=True)
            problems.append(f'{ref}: probe printed no result: {result.stdout}{result.stderr}'
                            f'\nserver logs: {logs.stdout[-1500:]}{logs.stderr[-1500:]}')
        else:
            problems += [f'{ref} running: {p}' for p in json.loads(lines[-1])['problems']]
    finally:
        for name in (client, web):
            docker('rm', '-f', name, check=False)
        docker('network', 'rm', network, check=False)
    return problems


# --- build ---------------------------------------------------------------------------------

def oci_digests(archive):
    """(index digest, {platform: (manifest digest, config digest)}) of a buildctl OCI tar."""
    with tarfile.open(archive) as tar:
        def blob(digest):
            return json.load(tar.extractfile(f'blobs/sha256/{digest.removeprefix("sha256:")}'))
        top = json.load(tar.extractfile('index.json'))['manifests'][0]['digest']
        out = {}
        for entry in blob(top)['manifests']:
            p = entry.get('platform') or {}
            out[f'{p.get("os")}/{p.get("architecture")}'] = (entry['digest'], blob(entry['digest'])['config']['digest'])
        return top, out


class Builder:
    """A throwaway buildkitd from the pinned BuildKit image, driven with its own buildctl."""

    def __init__(self, root, project_id='', revision=None):
        self.project_id, self.revision = project_id, revision
        self.root, self.out = Path(root).resolve(), Path(root).resolve() / OUT
        self.name = f'cirrus-web-buildkit-{uuid.uuid4().hex[:10]}'
        self.image = pinned('buildkit', root)

    def __enter__(self):
        self.out.mkdir(parents=True, exist_ok=True)
        docker('run', '-d', '--name', self.name, '--privileged', '-v', f'{self.root}:/src:ro',
               '-v', f'{self.out}:/out', self.image)
        for _ in range(60):
            if not docker('exec', self.name, 'buildctl', 'debug', 'workers', check=False).returncode:
                return self
            time.sleep(1)
        raise RuntimeError('buildkitd did not start')

    def __exit__(self, *_):
        docker('rm', '-f', '-v', self.name, check=False)

    def build(self, platforms, output, no_cache=False):
        args = ['exec', self.name, 'buildctl', 'build', '--frontend', 'dockerfile.v0',
                '--local', 'context=/src', '--local', f'dockerfile=/src/{RECIPE}',
                '--opt', 'filename=Dockerfile', '--opt', f'platform={",".join(platforms)}',
                '--opt', f'build-arg:SOURCE_DATE_EPOCH={SOURCE_DATE_EPOCH}', '--output', output]
        if self.project_id:
            args += ['--opt', f'build-arg:{PROJECT_SETTING}={self.project_id}']
        if self.revision:
            if not COMMIT.fullmatch(self.revision):
                raise RuntimeError(f'revision {self.revision!r} is not a full commit')
            args += ['--opt', f'label:{REVISION_LABEL}={self.revision}']
        result = docker(*args, *(['--no-cache'] if no_cache else []), check=False, text=True)
        if result.returncode:
            raise RuntimeError(f'buildctl build failed:\n{result.stderr[-6000:]}')


def build(root=ROOT, rebuild=False, project_id='', release=False):
    root = Path(root).resolve()
    problems = project_id_problems(project_id, release) + config_problems(root)
    if problems:
        return problems
    kind = 'release' if release else 'local'
    (root / OUT / RECORD).unlink(missing_ok=True)
    try:
        start = source_state(root)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        # Not a git checkout: the image is built and checked, but no record vouches for it.
        print(f'no build record: {error}')
        start = None
    if release and not (start and start[1]):
        # The release image carries the revision label, which must name exactly what is built.
        return [f'a release build needs a clean checkout (git status lists nothing): it is labelled '
                f'{REVISION_LABEL} = HEAD' + ('' if start else ' and this is not a git checkout')]
    revision = start[0] if start and start[1] else None
    with Builder(root, project_id, revision) as builder:
        print(f'buildkit={builder.image}\nplatforms={",".join(PLATFORMS)}\nSOURCE_DATE_EPOCH={SOURCE_DATE_EPOCH}'
              f'\nbuild={kind}\n{PROJECT_SETTING}={project_id or "(empty: the sign-in form asks for it)"}'
              f'\n{REVISION_LABEL}={revision or "(none: the tree has changes, a local build only)"}')
        builder.build(PLATFORMS, 'type=oci,dest=/out/image.tar,rewrite-timestamp=true')
        index, manifests = oci_digests(builder.out / 'image.tar')
        print(f'index digest: {index}')
        if revision:
            for platform, labels in sorted(oci_labels(builder.out / 'image.tar').items()):
                problems += [f'{platform} (OCI index): {p}' for p in revision_problems(labels, revision)]
        for platform in PLATFORMS:
            if platform not in manifests:
                problems.append(f'{platform}: not in the image index')
                continue
            arch = platform.split('/')[1]
            tag = f'cirrus-teacher-web:{kind}-{arch}'
            builder.build([platform], f'type=docker,name={tag},dest=/out/{arch}.tar,rewrite-timestamp=true')
            docker('load', '-i', str(builder.out / f'{arch}.tar'))
            loaded = docker('image', 'inspect', '--format', '{{.Id}}', tag, text=True).stdout.strip()
            manifest, config = manifests[platform]
            print(f'{platform}: manifest {manifest} config {config} loaded as {tag}')
            if not loaded_image_matches(loaded, manifest, config):
                problems.append(f'{platform}: loaded image {loaded} is not the indexed one ({manifest} or {config})')
            problems += check_image(tag, platform, root, project_id, revision)
        if rebuild:
            builder.build(PLATFORMS, 'type=oci,dest=/out/rebuild.tar,rewrite-timestamp=true', no_cache=True)
            again, _ = oci_digests(builder.out / 'rebuild.tar')
            print(f'rebuild index digest: {again}')
            if again != index:
                problems.append(f'rebuild without cache gave {again}, first build {index}')
        if not problems and rebuild and revision:
            end = source_state(root)
            record = {'commit': start[0], 'clean': start[1] and end[1] and start[0] == end[0],
                      'platforms': list(PLATFORMS), 'rebuild': True, 'release': release, 'buildkit': builder.image,
                      'source_date_epoch': SOURCE_DATE_EPOCH, 'project_id': project_id, 'revision': revision,
                      'archive': 'image.tar', 'sha256': file_sha256(builder.out / 'image.tar'), 'index': index,
                      'manifests': {p: m for p, (m, _) in manifests.items()}}
            (builder.out / RECORD).write_text(json.dumps(record, indent=2, sort_keys=True) + '\n', encoding='utf-8')
            print(f'record {OUT}/{RECORD}: commit {record["commit"]}, clean {record["clean"]}, {kind}')
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--config', action='store_true', help='check the recipe only')
    mode.add_argument('--dist', type=Path, help='check a built dist/ folder')
    mode.add_argument('--image', help='check an image (local reference)')
    mode.add_argument('--build', action='store_true', help='build for every platform and check')
    mode.add_argument('--probe', help=argparse.SUPPRESS)
    parser.add_argument('--platform', default=PLATFORMS[0])
    parser.add_argument('--rebuild', action='store_true', help='with --build: rebuild without cache, compare')
    parser.add_argument('--release', action='store_true',
                        help=f'with --build: a release build; {PROJECT_SETTING} must be a Keystone project ID')
    parser.add_argument('--project-id', default='',
                        help='with --dist or --image: the project ID the build must contain')
    parser.add_argument('--wait', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args(argv)
    if args.release and not args.build:
        parser.error('--release goes with --build')
    if args.project_id and not (args.dist or args.image):
        parser.error(f'--project-id goes with --dist or --image; --build reads {PROJECT_SETTING}')
    project_id = os.environ.get(PROJECT_SETTING, '') if args.build else args.project_id
    if not args.build and project_id_problems(project_id, False):
        parser.error(project_id_problems(project_id, False)[0])
    if args.probe:
        if args.wait:
            host, _, port = args.probe.removeprefix('http://').partition(':')
            for _ in range(100):
                try:
                    fetch(host, int(port or 80), 'GET', HEALTH_PATH)
                    break
                except OSError:
                    time.sleep(0.2)
        try:
            found = probe(args.probe)
        except (OSError, http.client.HTTPException) as error:
            found = [f'{type(error).__name__}: {error}']
        print(json.dumps({'problems': found}))
        return 0
    try:
        if args.config:
            found = config_problems(args.root)
        elif args.dist:
            found = dist_problems(args.dist, project_id)
        elif args.image:
            found = config_problems(args.root) + check_image(args.image, args.platform, args.root, project_id)
        else:
            found = build(args.root, args.rebuild, project_id, args.release)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(f'FAIL: {error}')
        return 2
    for problem in found:
        print(f'FAIL: {problem}')
    if not found:
        print('PASS: teacher-web ' + ('recipe' if args.config else 'REST build, no MSW'
                                      + ('' if args.dist else ', image and running server')))
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
