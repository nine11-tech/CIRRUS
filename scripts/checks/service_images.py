"""S03 release images of the five services (infrastructure/docker/<service>). Python 3.12+, standard library.

    python3 -B scripts/checks/service_images.py --config        the recipes' rules (part of make validate)
    python3 -B scripts/checks/service_images.py --image REF --service NAME [--platform P] [--revision SHA]
                                                                 an image's configuration, then the image run
    python3 -B scripts/checks/service_images.py --build [--service NAME ...] [--platform P ...] [--rebuild]
                                                                 make service-images: build and check (needs Docker)

--config reads each Dockerfile and its Dockerfile.dockerignore without Docker:
- the bases are the pinned python image (and the pinned postgres image as the libpq source);
- packages come only from the service's hash-locked files (pip --require-hashes --no-deps,
  wheels only), with no other package manager and no ADD;
- the final stage sets PYTHONDONTWRITEBYTECODE and PYTHONUNBUFFERED, runs as 10001:10001 and
  has the service's real start command;
- the build context is exactly what the service needs. The files the dockerignore sends must
  equal, both ways, the service's own package plus the repository modules its imports reach
  (a static closure over every import, function-local ones included), the data files those
  modules read, and its locks. Every sent file is copied, layout preserved, root-owned and
  read-only (COPY --chmod=u=rwX,go=rX).

--image checks the image configuration (with --revision, that its org.opencontainers.image.revision
label is that commit; without it, that the label is some full commit), then runs it with no
network, a read-only root, no capabilities and the chart's user. Inside, it checks the user,
that sh, rm and cat exist (the chart's credential-file init container runs `sh -c 'umask 0377; rm -f ...; cat ... > ...'` in
the service image), that /opt/cirrus holds exactly the expected files and none is writable,
that the installed distributions are exactly the locks' pins, that every module of the image
imports, and that libpq, OpenCV and the Kafka client load where the service uses them. Then it
runs the default command (and the read API's chart command on the recognition image) with no
settings: it must refuse with the service's own message, never with a missing module. Last, it
starts each of the image's long-running processes with synthetic settings and the fakes of
scripts/checks/service_stop_fakes.py (no peer, no model weights) and stops it with a plain
`docker stop -t 10`, which sends the image's stop signal: it must exit within the 10 s with 0 or
130, never be killed (137). As PID 1, a process ignores SIGTERM unless it installs a handler.
Auth and Students (services/startup.py) handle SIGTERM. Notifications, the Recognition worker
and its read API stop only on SIGINT, and so does Attendance's bare default command (its factory
commands, #202, handle both), so those three images declare STOPSIGNAL SIGINT. containerd's CRI (v2.2.10-k3s1, the one k3s v1.35.10+k3s1 bundles)
takes the stop signal from the image config too. Auth and Students need Keystone (and Students
PostgreSQL) to reach their loop, so their stop is not part of this check.

--build runs the BuildKit pinned in infrastructure/versions.toml in a throwaway container and
calls its buildctl directly, as scripts/checks/web_image.py does. It builds each image for the
platforms (default linux/amd64, the Nova guests' CPU) into .local/service-images/<name>.tar
(OCI), loads each platform into Docker from the same build, checks that the loaded image is the
one in the index, and runs --image on it. --rebuild builds again without cache and compares
the index digests. A platform that is not the host's runs under emulation, which is not a test
on the target CPU. Downloads: the base images and the packages of the locks.

--build stamps every image with the label org.opencontainers.image.revision = the checkout's HEAD
(buildctl --opt label:..., so the recipes stay as they are), the label scripts/release/release.py
requires (S04-01). The build context is the working tree, so --build refuses a tree with any
change or untracked file: the label must name exactly what was built. It then checks the label
in every platform config of the OCI index and of each loaded image. The digests therefore depend
on the commit: two commits give two digests, and a rebuild of one commit gives the same one.

When a --build of all five services for both platforms with --rebuild passes, it writes
.local/service-images/build.json: the commit built, whether the tree was clean before and after
the build, and each archive's SHA-256 and digests. scripts/build/publish_service_images.py pushes
only archives that record vouches for.
Exit 0 = PASS, 1 = FAIL, 2 = usage or Docker problem.
"""
import argparse
import ast
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tomllib
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import web_image  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
RECIPES = 'infrastructure/docker'
MANIFEST = 'infrastructure/versions.toml'
OUT = '.local/service-images'
RECORD = 'build.json'
PLATFORMS = ('linux/amd64', 'linux/arm64')
SOURCE_DATE_EPOCH = web_image.SOURCE_DATE_EPOCH
TIMEOUT = web_image.TIMEOUT
USER = '10001:10001'
APP = '/opt/cirrus'
CHMOD = '--chmod=u=rwX,go=rX'
# The libraries the libpq stage copies: libpq and what it links that the python base lacks
# (both trixie; libssl, libcrypto, zlib, zstd and libresolv come from the python base).
LIBPQ_LIBS = ('libpq.so.5', 'libgssapi_krb5.so.2', 'libkrb5.so.3', 'libk5crypto.so.3', 'libkrb5support.so.0',
              'libcom_err.so.2', 'libkeyutils.so.1', 'libldap.so.2', 'liblber.so.2', 'libsasl2.so.2')
PIP_FLAGS = ('--require-hashes', '--no-deps', '--only-binary=:all:', '--no-compile', '--no-cache-dir')
CONTRACTS = 'tests/contracts/requirements.lock'
KAFKA = 'tests/kafka/requirements.lock'
ATTENDANCE_LOCK = 'services/attendance/requirements.lock'

# Per image: its own packages (every module directly in them is shipped), extra import roots
# (modules loaded by name at run time, or by code not on dev yet), the hash-locked files, the
# start command, the port, and how the start refuses without settings (the last line it prints).
SERVICES = {
    'auth': {
        'packages': ('services/auth',), 'roots': (), 'libpq': False,
        'locks': (CONTRACTS,),
        'cmd': ['python3', '-B', '-m', 'services.auth'], 'port': 8080,
        'refusals': {(): 'Auth cannot start: CIRRUS_AUTH_BIND_HOST must be set'},
        'stopsignal': None, 'stops': {},
    },
    'students': {
        'packages': ('services/students',), 'roots': (), 'libpq': True,
        'locks': (CONTRACTS, 'services/students/requirements.lock'),
        'cmd': ['python3', '-B', '-m', 'services.students'], 'port': 8080,
        'refusals': {(): 'Students cannot start: CIRRUS_STUDENTS_BIND_HOST must be set'},
        'stopsignal': None, 'stops': {},
    },
    'attendance': {
        'packages': ('services/attendance',),
        # The identity factory the chart names (CIRRUS_ATTENDANCE_AUTH_FACTORY), and what the
        # #202 runtime factory (services/attendance/runtime_factory.py, run by chart #205) imports.
        'roots': ('services.auth.keystone', 'services.startup', 'services.libpq_env', 'services.auth.service_token'),
        'libpq': True,
        'locks': (ATTENDANCE_LOCK,),
        'cmd': ['python3', '-B', '-m', 'services.attendance'], 'port': 8080,
        # dev's main() raises ValueError for a missing setting (a traceback, no import error).
        'refusals': {(): 'ValueError: CIRRUS_MAX_PHOTO_BYTES must be configured'},
        # The chart's two commands (#205): `--factory` makes __main__ run runtime_main (#202), which
        # handles SIGTERM and SIGINT. The bare default command (main()) stops only on SIGINT, so the
        # image's stop signal is SIGINT, which ends both.
        'stopsignal': 'SIGINT',
        'stops': {
            'http': {'command': ['python3', '-B', '-m', 'services.attendance', '--factory', 'service_stop_fakes:attendance',
                                 '--mode', 'http', '--bind', '127.0.0.1', '--port', '8080'], 'port': 8080},
            'finalizer': {'command': ['python3', '-B', '-m', 'services.attendance', '--factory',
                                      'service_stop_fakes:attendance_outbox', '--mode', 'outbox']},
        },
    },
    'notifications': {
        'packages': ('services/notifications/notifications',), 'roots': (), 'libpq': True,
        'locks': (CONTRACTS, KAFKA, 'services/notifications/requirements.lock'),
        'cmd': ['python3', '-B', '-m', 'services.notifications.notifications', '--from-environment'], 'port': None,
        'refusals': {(): 'FAIL: KAFKA_BOOTSTRAP_SERVERS must be set'},
        'stopsignal': 'SIGINT',
        # The local mode (SQLite) runs the same consume loop (runner.run) as --from-environment,
        # which needs PostgreSQL; the broker address answers nothing. It has no port, so it is in
        # its loop once its Kafka consumers log their first refused connection (`ready_log`): a
        # stop before that (under a busy builder, the imports alone can outlast a fixed wait)
        # interrupts the imports and tests nothing.
        'stops': {
            'consumer': {'command': ['python3', '-B', '-m', 'services.notifications.notifications',
                                     '--bootstrap', '127.0.0.1:9', '--db', '/tmp/notifications-stop.sqlite3'],
                         'ready_log': r'rdkafka#consumer-\d+\|.*127\.0\.0\.1:9'},
        },
    },
    'recognition': {
        'packages': ('services/recognition',),
        # The read API's identity factory (CIRRUS_RECOGNITION_AUTH_FACTORY).
        'roots': ('services.auth.keystone',), 'libpq': True,
        'locks': (ATTENDANCE_LOCK, 'services/recognition/experiments/requirements.lock'),
        'cmd': ['python3', '-B', '-m', 'services.recognition.consumer'], 'port': None,
        # The worker (default command) and the read API (the chart's command), both from dev.
        'refusals': {(): 'ValueError: Kafka bootstrap servers are required',
                     ('python3', '-B', '-m', 'services.recognition'): "KeyError: 'CIRRUS_RECOGNITION_PROJECT_ID'"},
        'stopsignal': 'SIGINT',
        'stops': {
            'worker': {'command': None, 'env': {
                'KAFKA_BOOTSTRAP_SERVERS': '127.0.0.1:9', 'CIRRUS_MAX_PHOTO_BYTES': '10485760',
                'CIRRUS_RECOGNITION_FACTORY': 'service_stop_fakes:recognition'}},
            'read-api': {'command': ['sh', '-c', 'umask 077; printf "host=127.0.0.1 dbname=synthetic\\n" > /tmp/dsn; '
                                     'printf synthetic > /tmp/bearer; exec python3 -B -m services.recognition'],
                         'port': 8003, 'env': {
                'CIRRUS_RECOGNITION_PROJECT_ID': '1' * 32,
                'CIRRUS_ATTENDANCE_BASE_URL': 'https://attendance.invalid/api/v1/attendance',
                'CIRRUS_ATTENDANCE_CA_FILE': '/etc/ssl/certs/ca-certificates.crt',
                'CIRRUS_RECOGNITION_AUTH_FACTORY': 'service_stop_fakes:validator',
                'CIRRUS_RECOGNITION_DSN_FILE': '/tmp/dsn', 'CIRRUS_RECOGNITION_ATTENDANCE_TOKEN_FILE': '/tmp/bearer',
                'CIRRUS_RECOGNITION_BIND_HOST': '127.0.0.1', 'CIRRUS_RECOGNITION_PORT': '8003'}},
        },
    },
}
# Directories the code puts on sys.path before importing by a bare name
# (notifications/handlers.py and runner.py: scripts/kafka; recognition/baseline.py: its own folder).
EXTRA_PATHS = ('scripts/kafka', 'services/recognition')
# Files a module reads (or loads by path) next to its own path.
DATA = {
    'scripts/checks/contracts.py': ('contracts/common/*.json', 'contracts/http/v1/*.json',
                                    'contracts/kafka/*.json', 'contracts/kafka/v1/*.json'),
    'scripts/kafka/events.py': ('infrastructure/kafka/topics.json', 'scripts/checks/contracts.py'),
    'services/recognition/experiments/feasibility.py': ('services/recognition/experiments/models.lock.json',
                                                        'services/recognition/experiments/requirements.lock'),
}
# Never in an image (AGENTS.md: no credentials, photographs, embeddings or model weights).
FORBIDDEN = re.compile(r'(^|/)(\.env[^/]*|[^/]*\.(onnx|pt|pth|bin|npy|npz|pem|key|crt|jpe?g|png|webp|sqlite3?|db))$',
                       re.I)
SKIP_DIRS = {'.git', 'node_modules', '.local', '__pycache__', '.venv'}


# --- what an image needs (static) ----------------------------------------------------------

def module_file(root, name):
    """The repository file of a dotted module name, or None (third party, or not a module)."""
    for base in (root, *(root / p for p in EXTRA_PATHS)):
        path = base.joinpath(*name.split('.'))
        for candidate in (path / '__init__.py', path.with_suffix('.py')):
            if candidate.is_file():
                return candidate
    return None


def imports(path, name):
    """Every module name a file imports, anywhere in it (function-local imports included)."""
    tree = ast.parse(path.read_text(encoding='utf-8'), str(path))
    package = name if path.name == '__init__.py' else name.rpartition('.')[0]
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split('.')
                base = '.'.join(parts[:len(parts) - node.level + 1] + ([node.module] if node.module else []))
            else:
                base = node.module
            found.append(base)
            found += [f'{base}.{alias.name}' for alias in node.names]
    return found


def dotted(root, path):
    """The module name of a repository file, from the repository root."""
    parts = Path(path).relative_to(root).with_suffix('').parts
    return '.'.join(parts[:-1] if parts[-1] == '__init__' else parts)


def in_repository(root, top):
    """A top-level name the repository provides (module, package or namespace folder)."""
    return module_file(root, top) is not None or any((base / top).is_dir()
                                                     for base in (root, *(root / p for p in EXTRA_PATHS)))


def closure(root, service):
    """(repository files, third-party top-level names) an image needs."""
    root = Path(root)
    spec = SERVICES[service]
    todo = list(spec['roots'])
    for package in spec['packages']:
        todo += [dotted(root, p) for p in sorted((root / package).glob('*.py'))]
    files, third, seen = set(), set(), set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        path = module_file(root, name)
        if path is None:
            top = name.split('.')[0]
            if not in_repository(root, top) and top not in sys.stdlib_module_names and not top.startswith('_'):
                third.add(top)
            continue
        rel = path.relative_to(root).as_posix()
        if rel in files:
            continue
        files.add(rel)
        parts = name.split('.')
        todo += ['.'.join(parts[:i]) for i in range(1, len(parts))]
        todo += imports(path, name)
        for pattern in DATA.get(rel, ()):
            for data in sorted(root.glob(pattern)):
                if data.suffix == '.py':
                    todo.append(dotted(root, data))
                else:
                    files.add(data.relative_to(root).as_posix())
    return files, third


def needed(root, service):
    """Every file the build context must send: the closure plus the locks."""
    files, _ = closure(root, service)
    return files | set(SERVICES[service]['locks'])


def third_party(root, service):
    return sorted(closure(root, service)[1])


# --- .dockerignore -------------------------------------------------------------------------

def ignore_patterns(text):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        negated = line.startswith('!')
        pattern = line[1:] if negated else line
        out.append((negated, pattern.strip('/'), pattern_regex(pattern.strip('/'))))
    return out


def pattern_regex(pattern):
    """A Docker ignore pattern as a regular expression ('**' crosses folders, '*' does not)."""
    out, i = '', 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith('**/', i):
            out, i = out + '(?:.*/)?', i + 3
        elif pattern.startswith('**', i):
            out, i = out + '.*', i + 2
        elif c == '*':
            out, i = out + '[^/]*', i + 1
        elif c == '?':
            out, i = out + '[^/]', i + 1
        elif c == '[':
            end = pattern.index(']', i)
            out, i = out + pattern[i:end + 1], end + 1
        else:
            out, i = out + re.escape(c), i + 1
    return re.compile(out + r'\Z')


def is_sent(rel, patterns):
    """Docker's rule: the last pattern that matches the path, or one of its folders, decides."""
    parts = rel.split('/')
    prefixes = ['/'.join(parts[:i]) for i in range(1, len(parts) + 1)]
    sent = True
    for negated, _, regex in patterns:
        if any(regex.match(p) for p in prefixes):
            sent = negated
    return sent


def tree(root, start=''):
    root = Path(root)
    base = root / start
    if base.is_file():
        yield start
        return
    for folder, dirs, names in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in names:
            yield (Path(folder) / name).relative_to(root).as_posix()


def walk_roots(patterns):
    """Where sent files can be: with '*' first, only under the literal start of each '!' pattern."""
    if not patterns or patterns[0][:2] != (False, '*'):
        return {''}
    roots = set()
    for negated, pattern, _ in patterns:
        if negated:
            literal = re.split(r'[*?\[]', pattern, maxsplit=1)[0]
            roots.add(literal if literal == pattern else literal.rpartition('/')[0])
    return {r for r in roots if not any(r != o and r.startswith(o + '/') for o in roots if o)} if '' not in roots else {''}


def sent_files(root, service):
    text = (Path(root) / RECIPES / service / 'Dockerfile.dockerignore').read_text(encoding='utf-8')
    patterns = ignore_patterns(text)
    return {rel for start in sorted(walk_roots(patterns)) for rel in tree(root, start) if is_sent(rel, patterns)}


# --- the recipe (static) -------------------------------------------------------------------

def copy_args(line):
    words = line.split()[1:]
    flags = [w for w in words if w.startswith('--')]
    rest = [w for w in words if not w.startswith('--')]
    return flags, rest[:-1], rest[-1] if rest else ''


def image_files(root, service, sent=None):
    """Repository paths of the files the final stage copies into /opt/cirrus."""
    sent = sent_files(root, service) if sent is None else sent
    stages = web_image.stages((Path(root) / RECIPES / service / 'Dockerfile').read_text(encoding='utf-8'))
    sources = []
    for line in stages[-1][1] if stages else []:
        if line.upper().startswith('COPY ') and '--from=' not in line:
            sources += copy_args(line)[1]
    return {f for f in sent if any(f == s or (s.endswith('/') and f.startswith(s)) for s in sources)}


def config_problems(root=ROOT, service=None):
    root = Path(root)
    if service is None:
        problems = []
        for name in SERVICES:
            problems += config_problems(root, name)
        return problems
    spec = SERVICES[service]
    dockerfile = f'{RECIPES}/{service}/Dockerfile'
    ignore = f'{RECIPES}/{service}/Dockerfile.dockerignore'
    for path in (dockerfile, ignore):
        if not (root / path).is_file():
            return [f'{path}: missing']
    images = tomllib.loads((root / MANIFEST).read_text(encoding='utf-8')).get('images', {})
    python, postgres = images['python']['target'], images['postgres']['target']
    found = web_image.stages((root / dockerfile).read_text(encoding='utf-8'))
    expected = ([f'FROM {postgres} AS libpq'] if spec['libpq'] else []) + [f'FROM {python} AS deps', f'FROM {python}']
    if [s[0] for s in found] != expected:
        return [f'{dockerfile}: stages must be {expected}, found {[s[0] for s in found]}']
    problems = []
    named = dict(zip(['libpq', 'deps', 'final'] if spec['libpq'] else ['deps', 'final'], [s[1] for s in found]))
    for stage, lines in named.items():
        for line in lines:
            word = line.split()[0].upper()
            if word == 'ADD':
                problems.append(f'{dockerfile} ({stage}): no ADD; every input comes from a pinned image or a lock')
            if word == 'RUN' and re.search(r'\b(apt|apt-get|dpkg -i|apk|curl|wget|easy_install|uv|conda)\b', line):
                problems.append(f'{dockerfile} ({stage}): no package manager or download besides pip with the locks')
            if word == 'RUN' and re.search(r'\bpip[0-9.]*\s+(install|download|wheel)\b|-m\s+pip\b', line) \
                    and stage != 'deps':
                problems.append(f'{dockerfile} ({stage}): pip runs only in the deps stage')
    if spec['libpq']:
        run = [line for line in named['libpq'] if line.upper().startswith('RUN ')]
        if len(run) != 1 or any(lib not in run[0] for lib in LIBPQ_LIBS):
            problems.append(f'{dockerfile} (libpq): one RUN that copies exactly {", ".join(LIBPQ_LIBS)}')
    deps = named['deps']
    copies = [copy_args(line)[1:] for line in deps if line.upper().startswith('COPY ')]
    sources = [s for srcs, _ in copies for s in srcs]
    if sorted(sources) != sorted(spec['locks']) or any(not d.startswith('/locks/') for _, d in copies):
        problems.append(f'{dockerfile} (deps): must COPY exactly the locks {list(spec["locks"])} into /locks/')
    runs = [line for line in deps if line.upper().startswith('RUN ')]
    installs = [r for r in runs if 'pip install' in r]
    if len(installs) != 1:
        problems.append(f'{dockerfile} (deps): one RUN with pip install')
    else:
        install = installs[0].split('&&')[0]
        problems += [f'{dockerfile} (deps): pip install needs {flag}' for flag in PIP_FLAGS if flag not in install.split()]
        wanted = sorted(d for _, d in copies)
        if sorted(re.findall(r'-r\s+(\S+)', install)) != wanted:
            problems.append(f'{dockerfile} (deps): pip install must read exactly -r {" -r ".join(wanted)}')
        if 'pip check' not in installs[0]:
            problems.append(f'{dockerfile} (deps): run pip check after the install (no missing dependency)')
    final = named['final']
    text = '\n'.join(final)
    for env in ('PYTHONDONTWRITEBYTECODE=1', 'PYTHONUNBUFFERED=1'):
        if not re.search(rf'^ENV\b.*\b{env}\b', text, re.M):
            problems.append(f'{dockerfile}: the final stage must set ENV {env}')
    if final.count(f'USER {USER}') != 1 or not final or final[-1].split()[0].upper() not in ('CMD', 'EXPOSE', 'USER'):
        problems.append(f'{dockerfile}: the final stage must run as USER {USER} (charts/cirrus serviceSecurity)')
    if f'WORKDIR {APP}' not in final:
        problems.append(f'{dockerfile}: WORKDIR {APP} (the code runs from the repository layout)')
    if final[-1:] != [f'CMD {json.dumps(spec["cmd"])}']:
        problems.append(f'{dockerfile}: must end with CMD {json.dumps(spec["cmd"])} (the service\'s start command)')
    signals = [line for line in final if line.upper().startswith('STOPSIGNAL')]
    if signals != ([f'STOPSIGNAL {spec["stopsignal"]}'] if spec['stopsignal'] else []):
        problems.append(f'{dockerfile}: STOPSIGNAL must be {spec["stopsignal"] or "absent (SIGTERM)"} '
                        '(the signal its processes stop on as PID 1)')
    if any(line.upper().startswith('ENTRYPOINT') for line in final):
        problems.append(f'{dockerfile}: no ENTRYPOINT; the chart sets command for a second entry point')
    exposed = [line for line in final if line.upper().startswith('EXPOSE')]
    if exposed != ([f'EXPOSE {spec["port"]}'] if spec['port'] else []):
        problems.append(f'{dockerfile}: EXPOSE must be {spec["port"] or "absent"} (the chart\'s port)')
    if spec['libpq'] and not any(line.startswith('RUN ldconfig') for line in final):
        problems.append(f'{dockerfile}: RUN ldconfig after copying libpq (psycopg finds it in the loader cache)')
    if not any(line == 'COPY --from=deps /install/ /usr/local/' for line in final):
        problems.append(f'{dockerfile}: COPY --from=deps /install/ /usr/local/')
    for line in final:
        if not line.upper().startswith('COPY ') or '--from=' in line:
            continue
        flags, srcs, dest = copy_args(line)
        if flags != [CHMOD]:
            problems.append(f'{dockerfile}: "{line}" must be COPY {CHMOD} (root-owned, read-only, any umask)')
        for src in srcs:
            want = src if src.endswith('/') else str(PurePosixPath(src).parent) + '/'
            if dest != want:
                problems.append(f'{dockerfile}: "{line}" must keep the repository layout ({src} -> {want})')

    patterns = [line.strip() for line in (root / ignore).read_text(encoding='utf-8').splitlines()
                if line.strip() and not line.lstrip().startswith('#')]
    if not patterns or patterns[0] != '*':
        problems.append(f'{ignore}: must start with "*" and add back only what the image needs')
    for needed_pattern in ('**/__pycache__', '**/*.py[co]'):
        if needed_pattern not in patterns:
            problems.append(f'{ignore}: must exclude {needed_pattern}')
    sent, want = sent_files(root, service), needed(root, service)
    problems += [f'{ignore}: {f} is imported or read by the image but not sent' for f in sorted(want - sent)]
    problems += [f'{ignore}: {f} is sent but the image does not need it' for f in sorted(sent - want)]
    problems += [f'{ignore}: {f} must never be in an image' for f in sorted(sent) if FORBIDDEN.search(f)]
    copied = image_files(root, service, sent)
    locks = set(spec['locks'])
    problems += [f'{dockerfile}: {f} is sent but not copied into {APP}' for f in sorted(sent - copied - locks)]
    return problems


# --- inside the image (runs in the service image, as the chart's user) ---------------------

def inside(modules, third):
    import importlib
    import importlib.metadata
    sys.path.insert(0, APP)
    os.chdir(APP)
    out = {'uid': os.getuid(), 'gid': os.getgid(), 'tools': {t: shutil.which(t) for t in ('sh', 'rm', 'cat')}}
    files, writable = [], []
    for folder, dirs, names in os.walk(APP):
        for name in dirs + names:
            path = os.path.join(folder, name)
            if os.access(path, os.W_OK):
                writable.append(os.path.relpath(path, APP))
        files += [os.path.relpath(os.path.join(folder, n), APP) for n in names]
    out['files'], out['writable'] = sorted(files), sorted(writable)
    out['dists'] = sorted(f'{normalize(d.metadata["Name"])}=={d.version}' for d in importlib.metadata.distributions())
    out['failed'] = {}
    for name in modules + third:
        try:
            importlib.import_module(name)
        except BaseException as error:  # noqa: BLE001 - report every kind, SystemExit included
            out['failed'][name] = f'{type(error).__name__}: {error}'[:300]
    loaded = {}
    if 'psycopg' in third and 'psycopg' not in out['failed']:
        import psycopg
        loaded['libpq'] = f'{psycopg.pq.__impl__} {psycopg.pq.version()}'
    if 'cv2' in third and 'cv2' not in out['failed']:
        import cv2
        import numpy
        ok, encoded = cv2.imencode('.png', numpy.zeros((4, 4, 3), dtype=numpy.uint8))
        frame = cv2.imdecode(encoded, cv2.IMREAD_COLOR) if ok else None
        loaded['cv2'] = f'{cv2.__version__} decode={"ok" if frame is not None and frame.shape == (4, 4, 3) else "failed"}'
    if 'confluent_kafka' in third and 'confluent_kafka' not in out['failed']:
        import confluent_kafka
        loaded['librdkafka'] = confluent_kafka.libversion()[0]
    out['loaded'] = loaded
    print(json.dumps(out))


def normalize(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def lock_pins(root, service):
    pins = set()
    for lock in SERVICES[service]['locks']:
        for match in re.finditer(r'^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)', (Path(root) / lock).read_text(), re.M):
            pins.add(f'{normalize(match[1])}=={match[2]}')
    return sorted(pins)


def module_names(root, service):
    files, _ = closure(root, service)
    return sorted(dotted(Path(root), Path(root) / f) for f in files if f.endswith('.py'))


def inside_problems(report, root, service):
    spec = SERVICES[service]
    problems = []
    if (report.get('uid'), report.get('gid')) != (10001, 10001):
        problems.append(f'runs as {report.get("uid")}:{report.get("gid")}, expected {USER}')
    problems += [f'no {t} in the image (the credential-file init container needs it)'
                 for t, where in report.get('tools', {}).items() if not where]
    want = sorted(str(PurePosixPath(f)) for f in image_files(root, service))
    if report.get('files') != want:
        extra, missing = set(report.get('files', [])) - set(want), set(want) - set(report.get('files', []))
        problems.append(f'{APP} differs from the recipe: extra {sorted(extra)}, missing {sorted(missing)}')
    if report.get('writable'):
        problems.append(f'writable by the service user under {APP}: {report["writable"][:5]}')
    pins = lock_pins(root, service)
    if report.get('dists') != pins:
        extra, missing = set(report.get('dists', [])) - set(pins), set(pins) - set(report.get('dists', []))
        problems.append(f'installed distributions differ from the locks: extra {sorted(extra)}, missing {sorted(missing)}')
    problems += [f'import {m}: {e}' for m, e in sorted(report.get('failed', {}).items())]
    loaded = report.get('loaded', {})
    if spec['libpq'] and not loaded.get('libpq', '').startswith('python '):
        problems.append(f'libpq did not load through psycopg: {loaded.get("libpq")}')
    if 'cv2' in third_party(root, service) and not loaded.get('cv2', '').endswith('decode=ok'):
        problems.append(f'OpenCV did not decode a synthetic frame: {loaded.get("cv2")}')
    if 'confluent_kafka' in third_party(root, service) and not loaded.get('librdkafka'):
        problems.append('the Kafka client did not load')
    return problems


# --- Docker --------------------------------------------------------------------------------

docker = web_image.docker
HARDENED = ['--network', 'none', '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
            '--pids-limit', '128', '--memory', '512m', '--user', USER, '--tmpfs', '/tmp:size=16m']


def image_config_problems(info, service, revision=None):
    spec = SERVICES[service]
    config = info.get('Config') or {}
    problems = [f'image {p}' for p in revision_problems(config.get('Labels'), revision)]
    if config.get('User') != USER:
        problems.append(f'image user is {config.get("User")!r}, expected {USER!r}')
    if config.get('Cmd') != spec['cmd'] or config.get('Entrypoint'):
        problems.append(f'image command {config.get("Entrypoint")} {config.get("Cmd")}, expected {spec["cmd"]}')
    if config.get('WorkingDir') != APP:
        problems.append(f'image working directory {config.get("WorkingDir")!r}, expected {APP}')
    env = set(config.get('Env') or [])
    problems += [f'image environment lacks {e}' for e in ('PYTHONDONTWRITEBYTECODE=1', 'PYTHONUNBUFFERED=1') if e not in env]
    ports = sorted(config.get('ExposedPorts') or {})
    if ports != ([f'{spec["port"]}/tcp'] if spec['port'] else []):
        problems.append(f'image exposes {ports}, expected {spec["port"] or "nothing"}')
    signal = config.get('StopSignal')
    if (signal != spec['stopsignal']) if spec['stopsignal'] else (signal not in (None, '', 'SIGTERM')):
        problems.append(f'image stop signal {signal!r}, expected {spec["stopsignal"] or "SIGTERM (unset)"}')
    return problems


STOP_TIMEOUT = 10


def stop_problems(label, seconds, exit_code, running_before):
    """A plain `docker stop -t 10` must end the process itself: within the timeout, exit 0 or 130."""
    problems = []
    if not running_before:
        problems.append(f'{label}: was not running before the stop')
    if exit_code == 137 or seconds >= STOP_TIMEOUT:
        problems.append(f'{label}: ignored the stop signal and was killed after {seconds:.1f} s (exit {exit_code})')
    elif exit_code not in (0, 130):
        problems.append(f'{label}: stopped with exit {exit_code} after {seconds:.1f} s, expected 0 or 130')
    return problems


def stop_check(ref, service, platform, root):
    """Start each long-running process with synthetic settings, then `docker stop -t 10` it."""
    import time
    problems = []
    for label, case in SERVICES[service]['stops'].items():
        name = f'cirrus-svc-stop-{uuid.uuid4().hex[:10]}'
        env = {'PYTHONPATH': '/cirrus-check/scripts/checks', **case.get('env', {})}
        args = ['run', '-d', '--name', name, '--platform', platform, *HARDENED,
                '-v', f'{root / "scripts/checks"}:/cirrus-check/scripts/checks:ro']
        for key, value in env.items():
            args += ['-e', f'{key}={value}']
        docker(*args, ref, *(case.get('command') or []), text=True, timeout=60)
        try:
            ready = False
            for _ in range(120):
                state = json.loads(docker('inspect', name, text=True).stdout)[0]['State']
                if not state['Running']:
                    break
                if case.get('port'):
                    probe = docker('exec', name, 'python3', '-I', '-c',
                                   'import socket; socket.create_connection(("127.0.0.1", %d), 1).close()' % case['port'],
                                   check=False, text=True, timeout=30)
                    ready = probe.returncode == 0
                elif case.get('ready_log'):
                    logs = docker('logs', name, check=False, text=True)
                    ready = bool(re.search(case['ready_log'], logs.stdout + logs.stderr))
                else:
                    ready = state['Running'] and _ >= 5
                if ready:
                    break
                time.sleep(0.5)
            if not ready:
                logs = docker('logs', name, check=False, text=True)
                problems.append(f'{ref} {label}: did not reach its loop: {(logs.stdout + logs.stderr).strip()[-600:]}')
                continue
            started = time.monotonic()
            docker('stop', '-t', str(STOP_TIMEOUT), name, text=True, timeout=STOP_TIMEOUT + 60)
            seconds = time.monotonic() - started
            state = json.loads(docker('inspect', name, text=True).stdout)[0]['State']
            found = stop_problems(f'{ref} {label}', seconds, state['ExitCode'], ready)
            if found:
                logs = docker('logs', name, check=False, text=True)
                found[-1] += f': {(logs.stdout + logs.stderr).strip()[-400:]}'
            problems += found
            signal = json.loads(docker('image', 'inspect', ref, text=True).stdout)[0]['Config'].get('StopSignal') or 'SIGTERM'
            print(f'{ref}: {label} stopped by {signal} in {seconds:.1f} s, exit {state["ExitCode"]}')
        finally:
            docker('rm', '-f', '-v', name, check=False, text=True)
    return problems


def refusal_problems(command, returncode, output, expected):
    """A start with no settings must stop with the service's message, never a missing module."""
    shown = ' '.join(command) or 'default command'
    problems = []
    if returncode in (0, None):
        problems.append(f'{shown}: exit {returncode} with no settings, expected a refusal')
    if re.search(r'ModuleNotFoundError|ImportError|No module named|cannot open shared object', output):
        problems.append(f'{shown}: a missing module or library: {output.strip()[-400:]}')
    lines = [line for line in output.strip().splitlines() if line.strip()]
    if not lines or expected not in lines[-1]:
        problems.append(f'{shown}: last line {lines[-1:]!r}, expected {expected!r}')
    return problems


def check_image(ref, service, platform=PLATFORMS[0], root=ROOT, revision=None):
    root = Path(root).resolve()
    info = json.loads(docker('image', 'inspect', ref, text=True).stdout)[0]
    arch = f'{info.get("Os")}/{info.get("Architecture")}'
    problems = [] if arch == platform else [f'{ref}: platform {arch}, expected {platform}']
    problems += [f'{ref}: {p}' for p in image_config_problems(info, service, revision)]
    name = f'cirrus-svc-{uuid.uuid4().hex[:10]}'
    # The chart's credential-file copy, then the probe, with this checker mounted read-only.
    init = 'set -eu; umask 0377; rm -f /tmp/copy; cat /etc/hostname > /tmp/copy; test -s /tmp/copy'
    result = docker('run', '--rm', '--name', f'{name}-init', '--platform', platform, *HARDENED, ref,
                    'sh', '-c', init, check=False, text=True, timeout=120)
    if result.returncode:
        problems.append(f'{ref}: the credential-file copy failed: {result.stderr.strip()[-300:]}')
    modules, third = module_names(root, service), third_party(root, service)
    result = docker('run', '--rm', '--name', f'{name}-probe', '--platform', platform, *HARDENED,
                    '-v', f'{root / "scripts/checks"}:/cirrus-check/scripts/checks:ro', ref,
                    'python3', '-I', '-B', '/cirrus-check/scripts/checks/service_images.py', '--inside',
                    json.dumps({'modules': modules, 'third': third}), check=False, text=True, timeout=300)
    lines = [line for line in result.stdout.splitlines() if line.startswith('{')]
    if not lines:
        problems.append(f'{ref}: the probe printed no result: {result.stdout[-1500:]}{result.stderr[-1500:]}')
    else:
        report = json.loads(lines[-1])
        problems += [f'{ref}: {p}' for p in inside_problems(report, root, service)]
        print(f'{ref}: uid {report["uid"]}, {len(report["files"])} files in {APP}, '
              f'{len(report["dists"])} distributions, {len(modules) + len(third)} imports, '
              f'loaded {report["loaded"]}')
    for command, expected in SERVICES[service]['refusals'].items():
        result = docker('run', '--rm', '--name', f'{name}-start', '--platform', platform, *HARDENED, ref,
                        *command, check=False, text=True, timeout=120)
        output = result.stdout + result.stderr
        problems += [f'{ref}: {p}' for p in refusal_problems(list(command), result.returncode, output, expected)]
        print(f'{ref}: {" ".join(command) or "default command"} -> exit {result.returncode}: '
              f'{(output.strip().splitlines() or [""])[-1][:160]}')
    problems += stop_check(ref, service, platform, root)
    return problems


# --- the migrations image (the chart's cirrus-migrations and cirrus-database-roles Jobs) --------

# Built and checked with the services only on request (--also migrations): one-shot Jobs, a
# different base (the pinned PostgreSQL image, for psql) and no package install at all.
JOBS = {
    'migrations': {
        'cmd': ['python3', '-B', 'database/migrate.py', '--help'],
        'sources': ('database/migrate.py', 'database/roles.py', 'database/migrations/', 'database/roles/'),
        'python': ('/usr/local/bin/python3.12', '/usr/local/lib/libpython3.12.so.1.0', '/usr/local/lib/python3.12'),
        'psql_major': '18',
    },
}
ALSO = tuple(JOBS)
MIGRATIONS_RUN = re.compile(r'RUN ln -s python3\.12 /usr/local/bin/python3 && rm -rf'
                            r'( /usr/local/lib/python3\.12/[A-Za-z0-9_./*-]+)+')


def migrations_needed(root):
    root = Path(root)
    out = set()
    for source in JOBS['migrations']['sources']:
        out |= {rel for rel in tree(root, source.rstrip('/')) if not re.search(r'(^|/)__pycache__/|\.py[co]$', rel)}
    return out


def git_ignored(root, files):
    """The files git ignores, or None when root is not a git work tree (a plain copy, as in tests)."""
    def git(*args, stdin=None):
        return subprocess.run(['git', '-c', f'safe.directory={root}', '-C', str(root), *args], input=stdin,
                              capture_output=True, text=True, check=False, timeout=60)
    inside = git('rev-parse', '--is-inside-work-tree')
    if inside.returncode or inside.stdout.strip() != 'true':
        return None
    result = git('check-ignore', '--stdin', stdin=''.join(f'{f}\n' for f in sorted(files)))
    if result.returncode not in (0, 1):   # 1: none of them is ignored
        raise RuntimeError(f'git check-ignore in {root} failed: {result.stderr.strip()[-300:]}')
    return set(result.stdout.splitlines())


def migrations_config_problems(root=ROOT):
    root = Path(root)
    spec = JOBS['migrations']
    dockerfile, ignore = f'{RECIPES}/migrations/Dockerfile', f'{RECIPES}/migrations/Dockerfile.dockerignore'
    for path in (dockerfile, ignore):
        if not (root / path).is_file():
            return [f'{path}: missing']
    images = tomllib.loads((root / MANIFEST).read_text(encoding='utf-8')).get('images', {})
    python, postgres = images['python']['target'], images['postgres']['target']
    found = web_image.stages((root / dockerfile).read_text(encoding='utf-8'))
    expected = [f'FROM {python} AS python', f'FROM {postgres}']
    if [s[0] for s in found] != expected:
        return [f'{dockerfile}: stages must be {expected}, found {[s[0] for s in found]}']
    problems = []
    if found[0][1]:
        problems.append(f'{dockerfile} (python): the interpreter stage only names the pinned image')
    final = found[1][1]
    for line in final:
        word = line.split()[0].upper()
        if word == 'ADD':
            problems.append(f'{dockerfile}: no ADD; every input comes from a pinned image')
        if word == 'RUN' and not MIGRATIONS_RUN.fullmatch(' '.join(line.split())):
            problems.append(f'{dockerfile}: the only RUN links python3 and removes pip and what a Job never runs '
                            '(no package manager, no download)')
    interpreter = sorted(copy_args(line)[1][0] for line in final if line.startswith('COPY --from=python '))
    if interpreter != sorted(spec['python']):
        problems.append(f'{dockerfile}: COPY --from=python exactly {", ".join(spec["python"])}')
    text = '\n'.join(final)
    for env in ('PYTHONDONTWRITEBYTECODE=1', 'PYTHONUNBUFFERED=1'):
        if not re.search(rf'^ENV\b.*\b{env}\b', text, re.M):
            problems.append(f'{dockerfile}: ENV {env}')
    if final.count(f'USER {USER}') != 1:
        problems.append(f'{dockerfile}: USER {USER} (charts/cirrus serviceSecurity)')
    if f'WORKDIR {APP}' not in final:
        problems.append(f'{dockerfile}: WORKDIR {APP} (the chart\'s migrations.workingDir)')
    if 'ENTRYPOINT []' not in final:
        problems.append(f'{dockerfile}: ENTRYPOINT [] (not the PostgreSQL server entrypoint)')
    if final[-1:] != [f'CMD {json.dumps(spec["cmd"])}']:
        problems.append(f'{dockerfile}: must end with CMD {json.dumps(spec["cmd"])}')
    app = [line for line in final if line.upper().startswith('COPY ') and '--from=' not in line]
    if app and f'WORKDIR {APP}' in final and final.index(f'WORKDIR {APP}') > final.index(app[0]):
        problems.append(f'{dockerfile}: WORKDIR {APP} comes before the COPY of the Jobs\' files')
    sources = []
    for line in app:
        flags, srcs, dest = copy_args(line)
        sources += srcs
        if flags != [CHMOD]:
            problems.append(f'{dockerfile}: "{line}" must be COPY {CHMOD} (root-owned, read-only, any umask)')
        for src in srcs:
            want = src if src.endswith('/') else str(PurePosixPath(src).parent) + '/'
            if dest != want:
                problems.append(f'{dockerfile}: "{line}" must keep the repository layout ({src} -> {want})')
    if sorted(sources) != sorted(spec['sources']):
        problems.append(f'{dockerfile}: must copy exactly {", ".join(spec["sources"])}')
    patterns = [line.strip() for line in (root / ignore).read_text(encoding='utf-8').splitlines()
                if line.strip() and not line.lstrip().startswith('#')]
    if not patterns or patterns[0] != '*':
        problems.append(f'{ignore}: must start with "*" and add back only what the image needs')
    for needed_pattern in ('**/__pycache__', '**/*.py[co]'):
        if needed_pattern not in patterns:
            problems.append(f'{ignore}: must exclude {needed_pattern}')
    sent, want = sent_files(root, 'migrations'), migrations_needed(root)
    problems += [f'{ignore}: {f} is run by the Jobs but not sent' for f in sorted(want - sent)]
    problems += [f'{ignore}: {f} is sent but the Jobs do not need it' for f in sorted(sent - want)]
    problems += [f'{ignore}: {f} must never be in an image' for f in sorted(sent) if FORBIDDEN.search(f)]
    # The context is the working tree: a file git ignores there (a local .sql, a dump) would be
    # sent, yet the clean-tree check before the build does not list it.
    problems += [f'{f}: ignored by git, but the migrations context would send it into the image; remove it'
                 for f in sorted(git_ignored(root, sent) or ())]
    return problems


MIGRATIONS_PROBE = r'''set -u
echo "uid=$(id -u)"; echo "gid=$(id -g)"
for tool in sh rm cat psql python3; do command -v "$tool" >/dev/null && echo "tool=$tool"; done
echo "psql=$(psql --version)"
echo "python=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
cd /opt/cirrus && find . -type f | sed 's|^\./|file=|' | sort
find /opt/cirrus -writable | sed 's|^|writable=|'
'''


def migrations_image_problems(info, report, expected_files, revision=None):
    config = info.get('Config') or {}
    problems = [f'image {p}' for p in revision_problems(config.get('Labels'), revision)]
    if config.get('User') != USER:
        problems.append(f'image user is {config.get("User")!r}, expected {USER!r}')
    if config.get('Cmd') != JOBS['migrations']['cmd'] or config.get('Entrypoint'):
        problems.append(f'image command {config.get("Entrypoint")} {config.get("Cmd")}, expected {JOBS["migrations"]["cmd"]}')
    if config.get('WorkingDir') != APP:
        problems.append(f'image working directory {config.get("WorkingDir")!r}, expected {APP}')
    env = set(config.get('Env') or [])
    problems += [f'image environment lacks {e}' for e in ('PYTHONDONTWRITEBYTECODE=1', 'PYTHONUNBUFFERED=1') if e not in env]
    if report.get('uid') != ['10001'] or report.get('gid') != ['10001']:
        problems.append(f'runs as uid {report.get("uid")} gid {report.get("gid")}, expected 10001')
    missing = {'sh', 'rm', 'cat', 'psql', 'python3'} - set(report.get('tool', []))
    if missing:
        problems.append(f'missing {", ".join(sorted(missing))} (the Jobs and the credential-file init container)')
    if not re.search(rf'\b{JOBS["migrations"]["psql_major"]}\.\d+', ' '.join(report.get('psql', []))):
        problems.append(f'psql {report.get("psql")}, expected major {JOBS["migrations"]["psql_major"]} (the server\'s)')
    if report.get('python') != ['3.12']:
        problems.append(f'python {report.get("python")}, expected 3.12')
    files = set(report.get('file', []))
    problems += [f'{APP}: {f} is missing' for f in sorted(expected_files - files)]
    problems += [f'{APP}: {f} is not from the recipe' for f in sorted(files - expected_files)]
    problems += [f'{APP}: {w} is writable by the Jobs\' user' for w in report.get('writable', [])]
    return problems


def key_values(text):
    out = {}
    for line in text.splitlines():
        key, sep, value = line.partition('=')
        if sep:
            out.setdefault(key, []).append(value)
    return out


def rendered_jobs(root):
    """The chart's two Jobs, rendered from the fixture values with the pinned helm (k8s_render)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('k8s_render', Path(root) / 'scripts/checks/k8s_render.py')
    k8s = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(k8s)
    status, out, err = k8s.helm(root)
    if status:
        raise RuntimeError(f'helm render failed: {err.strip()[-600:]}')
    docs = k8s.parse_converted(out)
    jobs = {d['metadata']['name']: d['spec']['template']['spec'] for d in docs
            if d.get('kind') == 'Job' and d['metadata']['name'] in ('cirrus-migrations', 'cirrus-database-roles')}
    if set(jobs) != {'cirrus-migrations', 'cirrus-database-roles'}:
        raise RuntimeError(f'the chart renders Jobs {sorted(jobs)}, expected cirrus-migrations and cirrus-database-roles')
    return jobs


def plain_env(container, host):
    """The container's literal env, PGHOST pointed at the local server; secret refs are left out
    (PGPASSWORD is passed from this process's environment, never on a command line)."""
    pairs = []
    for item in container.get('env', []):
        if 'value' in item:
            pairs.append(f'{item["name"]}={host if item["name"] == "PGHOST" else item["value"]}')
    return [w for p in pairs for w in ('-e', p)]


def jobs_check(ref, platform, root):
    """Run the rendered migrate Job, then the roles Job (its credential-file init container, then
    roles.py) against the pinned PostgreSQL, twice (the Jobs are post-upgrade hooks), and sign in
    as one of the created roles. Synthetic random passwords; every container and volume removed."""
    import secrets as random_source
    import time
    root = Path(root).resolve()
    jobs = rendered_jobs(root)
    migrate = jobs['cirrus-migrations']['containers'][0]
    roles_pod = jobs['cirrus-database-roles']
    init, roles = roles_pod['initContainers'][0], roles_pod['containers'][0]
    env = {item['name']: item.get('value') for item in migrate.get('env', [])}
    database = migrate['command'][migrate['command'].index('--database') + 1]
    tag = uuid.uuid4().hex[:10]
    server, volume = f'cirrus-svc-pg-{tag}', f'cirrus-svc-secrets-{tag}'
    work = root / OUT / f'jobs-{tag}'
    child = dict(os.environ, PGPASSWORD=random_source.token_urlsafe(24))
    child['POSTGRES_PASSWORD'] = child['PGPASSWORD']
    problems = []

    def run(*args, timeout=300):
        return subprocess.run(['docker', *args], capture_output=True, text=True, timeout=timeout, env=child, check=False)

    job_flags = ['--rm', '--platform', platform, '--network', f'container:{server}', '--read-only', '--cap-drop', 'ALL',
                 '--security-opt', 'no-new-privileges:true', '--user', USER, '--tmpfs', '/tmp:size=16m', '-e', 'PGPASSWORD']
    try:
        # scram-sha-256 everywhere, loopback included (the image's default trusts 127.0.0.1), so a
        # sign-in below proves the password.
        run('run', '-d', '--name', server, '--tmpfs', '/var/run/postgresql', '-e', 'POSTGRES_PASSWORD',
            '-e', 'POSTGRES_INITDB_ARGS=--auth=scram-sha-256', '-e', 'POSTGRES_HOST_AUTH_METHOD=scram-sha-256',
            '-e', f'POSTGRES_USER={env["PGUSER"]}', '-e', f'POSTGRES_DB={database}',
            web_image.pinned('postgres', root), timeout=120)
        for _ in range(120):
            ready = run('exec', server, 'pg_isready', '-h', '127.0.0.1', '-U', env['PGUSER'], timeout=30)
            if ready.returncode == 0:
                break
            time.sleep(1)
        else:
            return [f'{ref}: PostgreSQL did not start: {run("logs", server).stderr[-400:]}']
        # The credential sources the init container copies: one synthetic DSN per role, at the paths
        # its secret volumes give (key -> path), mounted where the pod mounts them.
        volumes = {v['name']: v for v in roles_pod.get('volumes', [])}
        source_mounts, logins = [], {}
        for mount in init.get('volumeMounts', []):
            volume_spec = volumes.get(mount['name'], {})
            if 'secret' not in volume_spec:
                continue
            role = mount['mountPath'].rstrip('/').rsplit('/', 1)[1]
            folder = work / 'sources' / role
            folder.mkdir(parents=True, exist_ok=True)
            items = volume_spec['secret'].get('items') or [{'key': 'dsn', 'path': 'dsn'}]
            login = random_source.token_urlsafe(24)
            logins[role] = login
            for item in items:
                (folder / item['path']).write_text(
                    f'host=127.0.0.1 port=5432 dbname={database} user={role} password={login} connect_timeout=5')
                (folder / item['path']).chmod(0o644)
            source_mounts += ['-v', f'{folder}:{mount["mountPath"]}:ro']
        credential_dir = next(m['mountPath'] for m in init['volumeMounts'] if volumes.get(m['name'], {}).get('emptyDir') is not None)
        run('volume', 'create', volume)
        run('run', '--rm', '--user', '0', '-v', f'{volume}:/v', '--entrypoint', 'sh', ref, '-c', 'chmod 1777 /v')
        for attempt in (1, 2):
            steps = (
                ('migrate', ['-w', migrate.get('workingDir', APP), *plain_env(migrate, '127.0.0.1')], migrate['command']),
                ('init', ['-v', f'{volume}:{credential_dir}', *source_mounts], init['command']),
                ('roles', ['-w', roles.get('workingDir', APP), '-v', f'{volume}:{credential_dir}:ro',
                           *plain_env(roles, '127.0.0.1')], roles['command']),
            )
            for (label, flags, command), container in zip(steps, (migrate, init, roles)):
                # The chart's memory limit for that container (the migrate Job has 128Mi).
                limit = ((container.get('resources') or {}).get('limits') or {}).get('memory', '')
                memory = ['--memory', re.sub(r'([KMG])i$', lambda m: m[1].lower(), limit)] if limit else []
                result = run('run', *job_flags, *memory, *flags, ref, *command)
                tail = (result.stdout + result.stderr).strip().splitlines()[-1:] or ['']
                print(f'{ref}: {label} (run {attempt}) -> exit {result.returncode}: {tail[0][:160]}')
                if result.returncode:
                    problems.append(f'{ref}: the {label} Job step failed (run {attempt}): '
                                    f'{(result.stdout + result.stderr).strip()[-600:]}')
                    return problems
        def sign_in(role, password):
            return subprocess.run(['docker', 'exec', '-e', 'PGPASSWORD', server, 'psql', '-h', '127.0.0.1', '-U', role,
                                   '-d', database, '-XAtc', 'SELECT current_user'], capture_output=True, text=True,
                                  env=dict(os.environ, PGPASSWORD=password), timeout=60, check=False)
        for role in sorted(logins):
            signed = sign_in(role, logins[role])
            if signed.stdout.strip() != role:
                problems.append(f'{ref}: the role {role} cannot sign in with its DSN password: '
                                f'{signed.stderr.strip()[-300:]}')
        wrong = sign_in(sorted(logins)[0], random_source.token_urlsafe(24))
        if wrong.returncode == 0:
            problems.append(f'{ref}: {sorted(logins)[0]} signs in with a wrong password (the server checks none)')
        if not problems:
            print(f'{ref}: all {len(logins)} roles sign in with the password of their DSN file; a wrong one is refused')
    finally:
        run('rm', '-f', '-v', server)
        run('volume', 'rm', '-f', volume)
        shutil.rmtree(work, ignore_errors=True)
    return problems


def check_migrations_image(ref, platform=PLATFORMS[0], root=ROOT, jobs=True, revision=None):
    root = Path(root).resolve()
    info = json.loads(docker('image', 'inspect', ref, text=True).stdout)[0]
    arch = f'{info.get("Os")}/{info.get("Architecture")}'
    problems = [] if arch == platform else [f'{ref}: platform {arch}, expected {platform}']
    name = f'cirrus-svc-{uuid.uuid4().hex[:10]}'
    init = 'set -eu; umask 0377; rm -f /tmp/copy; cat /etc/hostname > /tmp/copy; test -s /tmp/copy'
    result = docker('run', '--rm', '--name', f'{name}-init', '--platform', platform, *HARDENED, ref,
                    'sh', '-c', init, check=False, text=True, timeout=120)
    if result.returncode:
        problems.append(f'{ref}: the credential-file copy failed: {result.stderr.strip()[-300:]}')
    result = docker('run', '--rm', '--name', f'{name}-probe', '--platform', platform, *HARDENED, ref,
                    'sh', '-c', MIGRATIONS_PROBE, check=False, text=True, timeout=120)
    report = key_values(result.stdout)
    expected = migrations_needed(root)
    problems += [f'{ref}: {p}' for p in migrations_image_problems(info, report, expected, revision)]
    print(f'{ref}: uid {report.get("uid")}, {report.get("psql")}, python {report.get("python")}, '
          f'{len(report.get("file", []))} files in {APP}')
    for command in ([], ['python3', '-B', 'database/roles.py', '--help']):
        result = docker('run', '--rm', '--name', f'{name}-help', '--platform', platform, *HARDENED, ref, *command,
                        check=False, text=True, timeout=120)
        shown = ' '.join(command) or 'default command'
        print(f'{ref}: {shown} -> exit {result.returncode}')
        if result.returncode or 'usage:' not in result.stdout:
            problems.append(f'{ref}: {shown} exit {result.returncode}: {(result.stdout + result.stderr).strip()[-300:]}')
    if jobs:
        problems += jobs_check(ref, platform, root)
    return problems


# --- build ---------------------------------------------------------------------------------

def oci_digests(archive):
    """(top digest, {platform: (manifest digest, config digest)}) of a buildctl OCI tar. One
    platform gives a single manifest; several give an index of manifests."""
    import tarfile
    with tarfile.open(archive) as tar:
        def blob(digest):
            return json.load(tar.extractfile(f'blobs/sha256/{digest.removeprefix("sha256:")}'))
        top = json.load(tar.extractfile('index.json'))['manifests'][0]['digest']
        document = blob(top)
        entries = document['manifests'] if 'manifests' in document else [{'digest': top}]
        out = {}
        for entry in entries:
            config_digest = blob(entry['digest'])['config']['digest']
            config = blob(config_digest)
            out[f'{config.get("os")}/{config.get("architecture")}'] = (entry['digest'], config_digest)
        return top, out


class Builder:
    """A throwaway buildkitd from the pinned BuildKit image, driven with its own buildctl."""

    def __init__(self, root):
        self.root, self.out = Path(root).resolve(), Path(root).resolve() / OUT
        self.name = f'cirrus-svc-buildkit-{uuid.uuid4().hex[:10]}'
        self.image = web_image.pinned('buildkit', root)

    def __enter__(self):
        self.out.mkdir(parents=True, exist_ok=True)
        docker('run', '-d', '--name', self.name, '--privileged', '-v', f'{self.root}:/src:ro',
               '-v', f'{self.out}:/out', self.image)
        for _ in range(60):
            if not docker('exec', self.name, 'buildctl', 'debug', 'workers', check=False).returncode:
                return self
            subprocess.run(['sleep', '1'], check=False)
        raise RuntimeError('buildkitd did not start')

    def __exit__(self, *_):
        docker('rm', '-f', '-v', self.name, check=False)

    def build(self, service, platforms, output, revision, no_cache=False):
        if not COMMIT.fullmatch(revision or ''):
            raise RuntimeError(f'{service}: revision {revision!r} is not a full commit')
        args = ['exec', self.name, 'buildctl', 'build', '--frontend', 'dockerfile.v0',
                '--local', 'context=/src', '--local', f'dockerfile=/src/{RECIPES}/{service}',
                '--opt', 'filename=Dockerfile', '--opt', f'platform={",".join(platforms)}',
                '--opt', f'build-arg:SOURCE_DATE_EPOCH={SOURCE_DATE_EPOCH}',
                '--opt', f'label:{REVISION_LABEL}={revision}', '--output', output]
        result = docker(*args, *(['--no-cache'] if no_cache else []), check=False, text=True)
        if result.returncode:
            raise RuntimeError(f'buildctl build {service} failed:\n{result.stderr[-6000:]}')


source_state, file_sha256 = web_image.source_state, web_image.file_sha256
REVISION_LABEL, COMMIT = web_image.REVISION_LABEL, web_image.COMMIT
revision_problems, oci_labels, source_revision = (web_image.revision_problems, web_image.oci_labels,
                                                  web_image.source_revision)


def write_record(root, out, start, end, platforms, buildkit, digests, also=()):
    """build.json for the publish step. Written only after a full, passing --build --rebuild;
    `also` (--also migrations) adds those images under "also", each built and checked the same way."""
    record = {
        'commit': start[0], 'clean': start[1] and end[1] and start[0] == end[0],
        'platforms': list(platforms), 'rebuild': True, 'buildkit': buildkit,
        'source_date_epoch': SOURCE_DATE_EPOCH,
        'services': {service: {'archive': f'{service}.tar', 'sha256': file_sha256(out / f'{service}.tar'),
                               'index': index, 'manifests': {p: m for p, (m, _) in manifests.items()}}
                     for service, (index, manifests) in digests.items() if service not in also},
    }
    if also:
        record['also'] = {name: {'archive': f'{name}.tar', 'sha256': file_sha256(out / f'{name}.tar'),
                                 'index': digests[name][0], 'manifests': {p: m for p, (m, _) in digests[name][1].items()}}
                          for name in also}
    (out / RECORD).write_text(json.dumps(record, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    print(f'record {OUT}/{RECORD}: commit {record["commit"]}, clean {record["clean"]}')


def build(root=ROOT, services=tuple(SERVICES), platforms=PLATFORMS, rebuild=False, also=()):
    root = Path(root).resolve()
    also = tuple(also)
    problems = migrations_config_problems(root) if 'migrations' in also else []
    (root / OUT / RECORD).unlink(missing_ok=True)
    digests = {}
    for service in services:
        problems += config_problems(root, service)
    if problems:
        return problems
    revision = source_revision(root)  # Before the builder starts: a changed tree builds nothing.
    start = (revision, True)
    with Builder(root) as builder:
        print(f'buildkit={builder.image}\nplatforms={",".join(platforms)}\nSOURCE_DATE_EPOCH={SOURCE_DATE_EPOCH}\n'
              f'{REVISION_LABEL}={revision}')
        for service in (*services, *also):
            builder.build(service, platforms, f'type=oci,dest=/out/{service}.tar,rewrite-timestamp=true', revision)
            for platform, labels in sorted(oci_labels(builder.out / f'{service}.tar').items()):
                problems += [f'{service} {platform} (OCI index): {p}' for p in revision_problems(labels, revision)]
            index, manifests = oci_digests(builder.out / f'{service}.tar')
            digests[service] = (index, manifests)
            print(f'{service}: index digest {index}')
            for platform in platforms:
                if platform not in manifests:
                    problems.append(f'{service} {platform}: not in the image index')
                    continue
                arch = platform.split('/')[1]
                tag = f'cirrus-{service}:local-{arch}'
                builder.build(service, [platform], f'type=docker,name={tag},dest=/out/{service}-{arch}.tar,'
                                                   'rewrite-timestamp=true', revision)
                docker('load', '-i', str(builder.out / f'{service}-{arch}.tar'))
                (builder.out / f'{service}-{arch}.tar').unlink()
                info = json.loads(docker('image', 'inspect', tag, text=True).stdout)[0]
                manifest, config = manifests[platform]
                print(f'{service} {platform}: manifest {manifest} config {config} loaded as {tag}, '
                      f'{info["Size"]} bytes')
                if not web_image.loaded_image_matches(info['Id'], manifest, config):
                    problems.append(f'{service} {platform}: loaded image {info["Id"]} is not the indexed one '
                                    f'({manifest} or {config})')
                problems += (check_migrations_image(tag, platform, root, revision=revision) if service in JOBS
                             else check_image(tag, service, platform, root, revision))
            if rebuild:
                builder.build(service, platforms, f'type=oci,dest=/out/{service}-rebuild.tar,rewrite-timestamp=true',
                              revision, no_cache=True)
                again, again_manifests = oci_digests(builder.out / f'{service}-rebuild.tar')
                print(f'{service}: rebuild index digest {again}')
                if again != index or again_manifests != manifests:
                    problems.append(f'{service}: rebuild without cache gave {again} {again_manifests}, '
                                    f'first build {index} {manifests}')
        if not problems and rebuild and set(services) == set(SERVICES) and tuple(platforms) == PLATFORMS:
            write_record(root, builder.out, start, source_state(root), platforms, builder.image, digests, also)
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--config', action='store_true', help='check the recipes only')
    mode.add_argument('--image', help='check an image (local reference); needs --service')
    mode.add_argument('--build', action='store_true', help='build and check')
    mode.add_argument('--inside', help=argparse.SUPPRESS)
    parser.add_argument('--service', action='append', choices=sorted(SERVICES))
    parser.add_argument('--also', action='append', choices=ALSO, default=[],
                        help='with --build: also build and check this image (the chart\'s Jobs); '
                             'with --image: the image is this one, not a service')
    parser.add_argument('--platform', action='append', help=f'default {",".join(PLATFORMS)}')
    parser.add_argument('--rebuild', action='store_true', help='with --build: rebuild without cache, compare')
    parser.add_argument('--revision', help=f'with --image: the commit its {REVISION_LABEL} label must name')
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args(argv)
    if args.inside:
        spec = json.loads(args.inside)
        inside(spec['modules'], spec['third'])
        return 0
    if args.rebuild and not args.build:
        parser.error('--rebuild goes with --build')
    if args.revision is not None and not args.image:
        parser.error('--revision goes with --image (--build labels with the checkout\'s HEAD)')
    if args.revision is not None and not COMMIT.fullmatch(args.revision):
        parser.error('--revision must be a full 40-character lowercase commit')
    if args.image and len(args.service or []) + len(args.also) != 1:
        parser.error('--image needs exactly one --service or --also')
    services = tuple(args.service or SERVICES)
    platforms = tuple(args.platform or PLATFORMS)
    try:
        if args.config:
            found = []
            for service in services:
                found += config_problems(args.root, service)
            if not args.service:
                found += migrations_config_problems(args.root)
        elif args.image and args.also:
            found = migrations_config_problems(args.root) + check_migrations_image(args.image, platforms[0], args.root,
                                                                                   revision=args.revision)
        elif args.image:
            found = config_problems(args.root, services[0]) + check_image(args.image, services[0], platforms[0],
                                                                         args.root, args.revision)
        else:
            found = build(args.root, services, platforms, args.rebuild, args.also)
    except (OSError, RuntimeError, subprocess.TimeoutExpired, KeyError) as error:
        print(f'FAIL: {error}')
        return 2
    for problem in found:
        print(f'FAIL: {problem}')
    if not found:
        shown = [*services, *args.also] if not args.image else ([*args.also] or [*services])
        if args.config and not args.service:
            shown.append('migrations')
        print(f'PASS: {", ".join(shown)} ' + ('recipes' if args.config else 'images: recipe, configuration and start'))
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
