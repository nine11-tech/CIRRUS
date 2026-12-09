"""S02-19 integration checkpoint 1 runner: upload -> Swift -> Kafka -> recognition worker.

    python3 tests/integration/checkpoint1.py --config tests/integration/checkpoint1.standins.json
    make checkpoint1                       # the same, with the stand-in configuration

One run, in this order:

1. Preflight: the configuration names every service, the storage and reference probes, and
   whether the run can count as evidence. An evidence run needs a clean commit and refuses
   stand-ins.
2. A throwaway broker from the pinned image (the S02-11 helper) with the catalogue topics.
   A topic that already holds records stops the run. The broker is removed afterwards, so a
   run can never write into shared topics. Services get its address only as
   KAFKA_BOOTSTRAP_SERVERS.
3. The configured uploader and worker start as separate processes, each under its own
   run-unique UID and GID with no supplementary groups, so the operating system keeps them
   apart (this needs root: run it with sudo or in a container). Each gets only its own storage
   credential (the uploader its writer, the worker its reader), in a file readable only by
   that UID inside a folder only it can enter. The cleanup identity is never written to disk.
   The runner checks the isolation: no service UID can read another's credential, folder or
   process environment. One synthetic photo is sent to POST /sessions/{session_id}/photos (S01-08 contract)
   with a run-unique session.
4. The run's evidence is checked: the object is in private storage with the uploaded bytes
   and refuses anonymous reads; the reference store holds the object reference and not the
   bytes; exactly one contract-valid photo.stored and one recognition.completed carry the
   upload's correlation ID and binding; the DLQ is empty; the worker's group has committed
   photo.stored to the end.
5. Cleanup always runs. Every resource is registered for removal as soon as it is acquired
   (containers under a name chosen before they start), and each step runs and is verified
   on its own: a step that raises or leaves its resource behind is FAILED and fails the run,
   and the remaining steps still run.
6. A sanitized JSON record (no identities, no image bytes) is written for the #37 acceptance
   record. Diagnostics (problems, exception messages, service log tails) pass through a
   redactor holding every key and token of the run; exception messages never include
   command arguments, and no secret may appear in a command line.

The stand-in configuration (checkpoint1.standins.json, checkpoint1_standins.py) exercises
this runner before the real upload endpoint, Swift adapter and worker entry point exist. Its
record is labelled as a stand-in rehearsal and is not S02-19 evidence.
"""
import argparse
import base64
from hashlib import md5, sha256
import json
import os
from pathlib import Path
import platform
import pwd
import secrets
import signal
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import storage_kafka_ai as s14  # noqa: E402  (also puts ROOT and scripts/kafka on sys.path)
import events  # noqa: E402
import checkpoint1_swift as swift  # noqa: E402

PHOTO, RESULT = s14.PHOTO, s14.RESULT
DLQ = events.topic_entry(PHOTO)['dlq']
GROUP = s14.GROUP
STANDIN_LABEL = 'stand-in rehearsal: NOT S02-19 evidence'
COMPLETION_SECONDS = 120
READY_SECONDS = 60
STOP_SECONDS = 10
CONFIG_KEYS = {'evidence', 'description', 'ports', 'identities', 'services', 'storage',
               'reference_probe', 'reference_cleanup', 'photo'}
# standin: the TEST STAND-IN object store (a configured service); saio: the pinned Swift
# all-in-one container, started and removed by the runner. Keystone-authenticated DevStack
# Swift for the evidence run is added in phase C.
STORAGE_KINDS = {'standin', 'saio'}
# The storage identity each service gets. "users" is the stand-in object store's user table:
# it is the auth server, as the pinned Swift container's own configuration is.
SERVICE_IDENTITIES = {'uploader': 'uploader', 'worker': 'reader'}
IDENTITY_KINDS = {'uploader', 'reader', 'users'}
# Each service runs under UID = GID = UID_BASE + random offset + index; no account has these.
UID_BASE, UID_SPAN = 2_000_000_000, 100_000_000


class ConfigError(ValueError):
    pass


# ------------------------------------------------------------------ configuration

def load_config(path):
    config = json.loads(Path(path).read_text(encoding='utf-8'))
    problems = []
    if not isinstance(config, dict) or set(config) - CONFIG_KEYS:
        raise ConfigError(f'unknown configuration keys: {sorted(set(config) - CONFIG_KEYS)}')
    if not isinstance(config.get('evidence'), bool):
        problems.append('"evidence" must be true or false')
    services = config.get('services')
    if not isinstance(services, list) or not services:
        problems.append('"services" must list the processes to start')
    else:
        names = [s.get('name') for s in services if isinstance(s, dict)]
        for required in ('uploader', 'worker'):
            if required not in names:
                problems.append(f'no "{required}" service configured')
        for service in services:
            if not isinstance(service, dict) or not isinstance(service.get('command'), list):
                problems.append(f'service {service!r} needs a command list')
        uploader = next((s for s in services if isinstance(s, dict) and s.get('name') == 'uploader'), {})
        if not uploader.get('base_url'):
            problems.append('the uploader needs a base_url')
        for service in (s for s in services if isinstance(s, dict)):
            wanted, given = SERVICE_IDENTITIES.get(service.get('name')), service.get('swift_identity')
            if given is not None and given not in IDENTITY_KINDS:
                problems.append(f'{service.get("name")}: swift_identity must be one of {sorted(IDENTITY_KINDS)}')
            elif wanted and given != wanted:
                problems.append(f'{service.get("name")} must get the {wanted} storage identity, not {given}')
            elif given == 'users' and not service.get('standin'):
                problems.append(f'{service.get("name")}: only the stand-in object store gets the user table')
    storage = config.get('storage') if isinstance(config.get('storage'), dict) else {}
    if storage.get('kind') not in STORAGE_KINDS:
        problems.append(f'storage kind must be one of {sorted(STORAGE_KINDS)}')
    if not storage.get('container'):
        problems.append('storage needs the container the uploader writes to')
    if storage.get('kind') == 'standin' and (not storage.get('auth_url') or 'objectstore' not in
                                             [s.get('name') for s in services or [] if isinstance(s, dict)]):
        problems.append('standin storage needs an auth_url and an "objectstore" service')
    if not isinstance(config.get('reference_probe'), list):
        problems.append('"reference_probe" must be a command list')
    if config.get('identities') not in ('generate', 'external'):
        problems.append('"identities" must be "generate" (stand-ins) or "external"')
    if config.get('evidence') is True:
        standins = [s['name'] for s in services or [] if isinstance(s, dict) and s.get('standin')]
        if standins or config.get('identities') == 'generate' or storage.get('kind') in ('standin', 'saio'):
            problems.append(f'an evidence run cannot use stand-ins ({", ".join(standins) or "storage"})')
    if problems:
        raise ConfigError('; '.join(problems))
    return config


def expand(value, values):
    """Placeholders like {python}, {root}, {run_dir}, {bootstrap} and {port_uploader}."""
    if isinstance(value, list):
        return [expand(item, values) for item in value]
    if isinstance(value, dict):
        return {key: expand(item, values) for key, item in value.items()}
    return value.format(**values) if isinstance(value, str) else value


def make_binding(run_id):
    """A run-unique synthetic binding; IDs match the common contract's Id pattern."""
    return {'session_id': f's0219-{run_id}', 'module_id': 'synthetic-module',
            'snapshot_id': f's0219-roster-{run_id}', 'roster_version': 1}


def synthetic_png(seed):
    """A small valid PNG with no faces; deterministic for a seed."""
    import struct
    import zlib
    width = height = 16
    shade = sha256(seed.encode()).digest()
    rows = b''.join(b'\x00' + bytes(shade[(x + y) % 32] for x in range(width) for _ in range(3))
                    for y in range(height))

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(rows))
            + chunk(b'IEND', b''))


# ------------------------------------------------------------------ evidence checks

def check_upload_response(status, body, *, binding, correlation_id):
    """The S01-08 201 response for the upload. Returns (photo_id or None, problems)."""
    if status != 201:
        return None, [f'upload returned HTTP {status}, expected 201']
    if not isinstance(body, dict) or set(body) != {'photo_id', 'state', 'session_id', 'correlation_id'}:
        return None, ['upload response is not the contract body (photo_id, state, session_id, correlation_id)']
    problems = []
    if body['state'] != 'stored':
        problems.append(f'upload state {body["state"]!r}, expected "stored"')
    if body['session_id'] != binding['session_id']:
        problems.append('upload response names another session')
    if body['correlation_id'] != correlation_id:
        problems.append('upload response lost the correlation ID')
    if not events._valid_id(body['photo_id']):
        problems.append('upload response photo_id is not a valid ID')
    return (body['photo_id'] if not problems else None), problems


def check_storage(observed, content):
    """observed: {exists, etag, reader_bytes, anonymous_status} for the event's object."""
    if not observed.get('exists'):
        return ['the object named by photo.stored is not in storage']
    problems = []
    if observed.get('etag') != md5(content, usedforsecurity=False).hexdigest():
        problems.append('stored object ETag is not the MD5 of the uploaded bytes')
    if observed.get('reader_bytes') != content:
        problems.append('the reader identity did not read back the uploaded bytes')
    if observed.get('anonymous_status') not in (401, 403):
        problems.append(f'anonymous read returned {observed.get("anonymous_status")}, expected 401 or 403')
    return problems


def _encodings(content):
    return (content, content.hex().encode(), base64.b64encode(content), base64.urlsafe_b64encode(content))


def _holds_bytes(value, content):
    if isinstance(value, dict):
        return any(_holds_bytes(item, content) for item in value.values())
    if isinstance(value, list):
        return any(_holds_bytes(item, content) for item in value)
    raw = value if isinstance(value, bytes) else str(value).encode('utf-8', 'surrogateescape')
    return any(form in raw for form in _encodings(content))


def check_references(rows, *, photo_id, session_id, object_ref, content):
    """rows: the reference probe's rows for the session, normalized to photo_id, session_id,
    container, object_id and etag plus any other columns. Exactly one row, holding the event's
    object reference and none of the photo bytes in any encoding."""
    if not isinstance(rows, list):
        return ['the reference probe did not return a list of rows']
    mine = [row for row in rows if isinstance(row, dict) and row.get('photo_id') == photo_id]
    if len(mine) != 1:
        return [f'{len(mine)} reference rows for the photo, expected 1']
    row, problems = mine[0], []
    if row.get('session_id') != session_id:
        problems.append('the reference row names another session')
    for field in ('container', 'object_id', 'etag'):
        if row.get(field) != object_ref.get(field):
            problems.append(f'the reference row {field} differs from photo.stored')
    if any(_holds_bytes(row, content) for row in rows):
        problems.append('the reference store holds the photo bytes')
    return problems


def check_events(stored, results, dlq, *, photo_id, correlation_id, binding, content):
    """Exactly one photo.stored for the upload and one recognition.completed for it, both with
    the upload's correlation ID and binding, no bytes, no DLQ record. Returns (object_ref,
    problems)."""
    problems = []
    if dlq:
        problems.append(f'{len(dlq)} DLQ records, expected none')
    if len(stored) != 1:
        return None, problems + [f'{len(stored)} photo.stored records, expected 1']
    key, value = stored[0]
    if key != photo_id.encode():
        problems.append('photo.stored is not keyed by the photo ID')
    # Checked before the schema, which would also reject the record, so the cause is named.
    if any(form in value for form in _encodings(content)):
        problems.append('photo.stored carries the photo bytes')
    checked = events.check_record(PHOTO, key, value, partition=0, offset=0)
    if not isinstance(checked, events.Accepted):
        return None, problems + ['photo.stored does not pass the S02-11 consumer check']
    event, payload = checked.event, checked.event['payload']
    if event['correlation_id'] != correlation_id:
        problems.append('photo.stored lost the upload correlation ID')
    for field, expected in {**binding, 'photo_id': photo_id}.items():
        if payload.get(field) != expected:
            problems.append(f'photo.stored {field} differs from the upload')
    if payload['object_ref'].get('etag') != md5(content, usedforsecurity=False).hexdigest():
        problems.append('photo.stored ETag is not the MD5 of the uploaded bytes')
    if len(results) != 1:
        return payload['object_ref'], problems + [f'{len(results)} recognition.completed records, expected 1']
    done = events.check_record(RESULT, *results[0], partition=0, offset=0)
    if not isinstance(done, events.Accepted):
        return payload['object_ref'], problems + ['recognition.completed does not pass the consumer check']
    if done.event['correlation_id'] != correlation_id:
        problems.append('recognition.completed lost the upload correlation ID')
    for field in ('session_id', 'snapshot_id', 'roster_version'):
        if done.event['payload'].get(field) != binding[field]:
            problems.append(f'recognition.completed {field} differs from the upload')
    return payload['object_ref'], problems


def check_offsets(committed, high):
    """{partition: offset}. Every photo.stored partition with records is committed to its end."""
    problems = []
    for partition, end in sorted(high.items()):
        if end and committed.get(partition) != end:
            problems.append(f'{GROUP} committed {committed.get(partition)} on photo.stored partition '
                            f'{partition}, expected {end}')
    return problems


# ------------------------------------------------------------------ probes and processes

class StorageProbe:
    """Reads the object over the Swift API as the reader identity and anonymously, and
    deletes it as the cleanup identity. The runner's own client, not the adapter under check."""

    def __init__(self, auth_url, identities, cafile=None, redactor=None):
        self.reader = swift.SwiftClient(auth_url, identities['reader'], cafile=cafile, redactor=redactor)
        self.owner = swift.SwiftClient(auth_url, identities['cleanup'], cafile=cafile, redactor=redactor)

    def observe(self, ref):
        status, headers, _ = self.reader.request('HEAD', ref['container'], ref['object_id'])
        if status != 200:
            return {'exists': False}
        _, _, body = self.reader.request('GET', ref['container'], ref['object_id'])
        anonymous, _, _ = self.reader.request('GET', ref['container'], ref['object_id'], anonymous=True)
        etag = {key.lower(): value for key, value in headers.items()}.get('etag', '').strip('"')
        return {'exists': True, 'etag': etag, 'reader_bytes': body, 'anonymous_status': anonymous}

    def delete(self, ref):
        status, _, _ = self.owner.request('DELETE', ref['container'], ref['object_id'])
        return status in (204, 404)


def http_ready(url, deadline):
    opener = swift.no_redirect_opener()
    while time.monotonic() < deadline:
        try:
            with opener.open(url, timeout=2) as response:
                if response.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(0.5)
    return False


def post_photo(base_url, binding, content, *, bearer, correlation_id, idempotency_key):
    """The bearer goes to `base_url` only: a redirect is not followed."""
    boundary = uuid.uuid4().hex
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="photo.png"\r\n'
            'Content-Type: image/png\r\n\r\n').encode() + content + f'\r\n--{boundary}--\r\n'.encode()
    request = urllib.request.Request(
        f'{base_url.rstrip("/")}/sessions/{binding["session_id"]}/photos', data=body, method='POST',
        headers={'Authorization': f'Bearer {bearer}', 'X-Correlation-ID': correlation_id,
                 'Idempotency-Key': idempotency_key,
                 'Content-Type': f'multipart/form-data; boundary={boundary}'})
    try:
        with swift.no_redirect_opener().open(request, timeout=30) as response:
            return response.status, json.loads(response.read() or b'null')
    except urllib.error.HTTPError as error:
        error.close()
        return error.code, None


def committed_offsets(kafka, bootstrap):
    """photo.stored committed offsets of the worker's group and the high watermarks."""
    c = kafka.Consumer({'bootstrap.servers': bootstrap, 'group.id': GROUP,
                        'enable.auto.commit': False, **s14.ConfluentBroker.QUIET})
    try:
        partitions = c.list_topics(PHOTO, timeout=10).topics[PHOTO].partitions
        tps = [kafka.TopicPartition(PHOTO, p) for p in partitions]
        committed = {tp.partition: (tp.offset if tp.offset >= 0 else None)
                     for tp in c.committed(tps, timeout=10)}
        high = {p: c.get_watermark_offsets(kafka.TopicPartition(PHOTO, p), timeout=10)[1] for p in partitions}
        return committed, high
    finally:
        c.close()


# ------------------------------------------------------------------ diagnostics

def describe(error, redact):
    """An exception as text with no command arguments or output and no known secret."""
    if isinstance(error, subprocess.CalledProcessError):
        program = Path(str(error.cmd[0] if isinstance(error.cmd, (list, tuple)) else error.cmd).split()[0]).name
        return f'{program} exited with status {error.returncode}'
    if isinstance(error, subprocess.TimeoutExpired):
        return 'a command timed out'
    return f'{type(error).__name__}: {redact(error)}'


def guard_argv(argv, redact):
    """No secret may appear on a command line (visible to every process on the host)."""
    if any(redact.leaks(arg) for arg in argv):
        raise ConfigError('a command line would carry a run secret; pass it in a file instead')
    return argv


def log_tail(path, redact, size=2000):
    return redact(path.read_bytes()[-size:].decode('utf-8', 'replace'))


# ------------------------------------------------------------------ isolation

def require_isolation():
    """Running each service under its own UID needs root on Linux."""
    if platform.system() != 'Linux' or os.geteuid() != 0:
        raise ConfigError('service isolation runs each service under its own UID, which needs root on Linux; '
                          'run the checkpoint with sudo or in a container')


def service_uids(names):
    """A run-unique UID (= GID) per service, none of them an existing account."""
    base = UID_BASE + secrets.randbelow(UID_SPAN - len(names))
    uids = {name: base + index for index, name in enumerate(names)}
    for uid in uids.values():
        try:
            pwd.getpwuid(uid)
        except KeyError:
            continue
        raise ConfigError(f'UID {uid} belongs to an existing account')
    return uids


def _private_file(path, content, uid):
    """Created exclusively, mode 0400, owned by `uid`; never readable by anyone else."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
    try:
        os.fchown(fd, uid, uid)
        os.write(fd, content.encode() if isinstance(content, str) else content)
    finally:
        os.close(fd)
    return path


def prepare_services(run_dir, services, uids, identities, auth_url, ca_file):
    """One folder per service (mode 0700, owned by its UID) holding only that service's
    credential and a copy of the CA. Returns {name: {uid, home, env}}; the env names the files."""
    base = run_dir / 'services'
    base.mkdir(mode=0o711)
    os.chmod(base, 0o711)
    prepared = {}
    for service in services:
        name, uid = service['name'], uids[service['name']]
        home = base / name
        home.mkdir(mode=0o700)
        os.chown(home, uid, uid)
        env = {'HOME': str(home), 'CIRRUS_SERVICE_DIR': str(home)}
        if ca_file:
            env['CIRRUS_SWIFT_CA_FILE'] = str(_private_file(home / 'ca.crt', Path(ca_file).read_bytes(), uid))
        kind = service.get('swift_identity')
        if kind == 'users':
            table = {i['user']: {'key': i['key'], 'admin': role == swift.ADMIN_ROLE} for role, i in identities.items()}
            env['CIRRUS_STANDIN_SWIFT_USERS'] = str(_private_file(home / 'users.json', json.dumps(table), uid))
        elif kind:
            credential = swift.credential(identities[kind], auth_url)
            env['CIRRUS_SWIFT_CREDENTIAL_FILE'] = str(_private_file(home / 'credential.json',
                                                                    json.dumps(credential), uid))
        prepared[name] = {'uid': uid, 'home': home, 'env': env}
    return prepared


ISOLATION_PROBE = r'''
import json, sys
seen = {}
for path in json.loads(sys.argv[1]):
    try:
        with open(path, 'rb') as handle:
            handle.read(1)
        seen[path] = 'readable'
    except PermissionError:
        seen[path] = 'denied'
    except OSError as error:
        seen[path] = type(error).__name__
print(json.dumps(seen))
'''


def check_isolation(prepared, pids, run_dir):
    """As each service UID, try to read every other service's files and process environment
    and the runner's own files. Everything must be denied; its own credential readable."""
    problems = []
    runner_files = [str(p) for p in run_dir.rglob('*')
                    if p.is_file() and 'services' not in p.relative_to(run_dir).parts]
    for name, mine in prepared.items():
        others = [str(p) for other, info in prepared.items() if other != name
                  for p in [info['home'], *info['home'].iterdir()]]
        others += [f'/proc/{pid}/environ' for other, pid in pids.items() if other != name]
        own = [value for key, value in mine['env'].items() if key.endswith(('_FILE', '_USERS'))]
        result = subprocess.run([sys.executable, '-I', '-c', ISOLATION_PROBE, json.dumps(others + runner_files + own)],
                                user=mine['uid'], group=mine['uid'], extra_groups=[], capture_output=True,
                                text=True, timeout=30)
        if result.returncode != 0:
            problems.append(f'isolation probe as {name} failed')
            continue
        seen = json.loads(result.stdout)
        for path in others + runner_files:
            if seen.get(path) not in ('denied', 'FileNotFoundError', 'ProcessLookupError'):
                problems.append(f'{name} can read {Path(path).relative_to(run_dir) if path.startswith(str(run_dir)) else path}')
        for path in own:
            if seen.get(path) != 'readable':
                problems.append(f'{name} cannot read its own {Path(path).name}')
    return problems


# ------------------------------------------------------------------ processes and cleanup

def start_service(service, env, run_dir, uid, redact):
    # Root-only: a service's output may hold its own credentials or tokens.
    log = os.fdopen(os.open(run_dir / f'{service["name"]}.log', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb')
    try:
        process = subprocess.Popen(guard_argv(service['command'], redact), cwd=ROOT, env=env, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True, user=uid, group=uid,
                                   extra_groups=[], umask=0o077)
    except BaseException:
        log.close()
        raise
    process.log_file = log
    return process


def _group_alive(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    return True


def stop_service(process):
    """Stop the service's whole process group. True once the group is gone."""
    try:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if _group_alive(process.pid):
                os.killpg(process.pid, sig)
            try:
                process.wait(STOP_SECONDS)
            except subprocess.TimeoutExpired:
                continue
            deadline = time.monotonic() + STOP_SECONDS
            while _group_alive(process.pid) and time.monotonic() < deadline:
                time.sleep(0.1)
            if not _group_alive(process.pid):
                break
        return process.poll() is not None and not _group_alive(process.pid)
    finally:
        process.log_file.close()


def docker_absent(name):
    """True if no container `name` exists; raises if Docker cannot answer."""
    result = subprocess.run(['docker', 'ps', '-a', '--filter', f'name=^{name}$', '--format', '{{.Names}}'],
                            capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise RuntimeError('docker ps failed')
    return name not in result.stdout.split()


def remove_container(name):
    result = subprocess.run(['docker', 'rm', '-f', name], capture_output=True, text=True, timeout=120)
    if result.returncode != 0 and 'no such container' not in result.stderr.lower():
        raise RuntimeError('docker rm failed')


class Cleanup:
    """Steps registered as resources are acquired; run in reverse, each on its own. A step is
    (name, action, verify): `action` removes the resource, `verify` returns True once it is gone
    (None: the action's own result decides). Results go to record['cleanup']."""

    def __init__(self, results, redact):
        self.steps, self.results, self.redact = [], results, redact

    def add(self, name, action, verify=None):
        self.steps.append((name, action, verify))

    def run(self):
        for name, action, verify in reversed(self.steps):
            try:
                outcome = action()
                if outcome == 'not needed':
                    self.results[name] = 'not needed'
                    continue
                gone = verify() if verify else outcome is not False
                self.results[name] = 'ok' if gone else 'FAILED: still present'
            except Exception as error:   # every step runs, whatever the others do
                self.results[name] = f'FAILED: {describe(error, self.redact)}'
        self.steps = []
        return [f'cleanup {name} {state}' for name, state in self.results.items() if state.startswith('FAILED')]


def commit_state():
    try:
        sha = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, capture_output=True, text=True,
                             check=True).stdout.strip()
        dirty = bool(subprocess.run(['git', 'status', '--porcelain'], cwd=ROOT, capture_output=True,
                                    text=True, check=True).stdout.strip())
        return sha, dirty
    except (OSError, subprocess.CalledProcessError):
        return 'unavailable', True


def collect_evidence(record, kafka, bootstrap, reader, uploader, probe, bearer, config, values, env,
                     binding, correlation_id, content, run_id, uploaded):
    """Upload once, wait for the worker, then check every source. `uploaded` receives the
    photo ID and the object reference named by photo.stored as soon as each is known, so the
    registered cleanup can remove the object."""
    problems = record['problems']
    status, body = post_photo(uploader['base_url'], binding, content, bearer=bearer,
                              correlation_id=correlation_id, idempotency_key=f's0219-idem-{run_id}')
    photo_id, upload_problems = check_upload_response(status, body, binding=binding, correlation_id=correlation_id)
    record['checks']['upload'] = upload_problems or 'ok'
    problems += upload_problems
    if photo_id is None:
        return
    record['photo_id'] = uploaded['photo_id'] = photo_id
    deadline, committed, high = time.monotonic() + COMPLETION_SECONDS, {}, {}
    while time.monotonic() < deadline:
        done = reader.records(RESULT) or reader.records(DLQ)
        committed, high = committed_offsets(kafka, bootstrap)
        if done and not check_offsets(committed, high):
            break
        time.sleep(2)
    stored, results, dlq = reader.records(PHOTO), reader.records(RESULT), reader.records(DLQ)
    record['records'] = {PHOTO: len(stored), RESULT: len(results), DLQ: len(dlq)}
    record['event_ids'] = [json.loads(value)['event_id'] for _, value in stored + results]
    object_ref, event_problems = check_events(stored, results, dlq, photo_id=photo_id,
                                              correlation_id=correlation_id, binding=binding, content=content)
    record['object_ref'] = uploaded['object_ref'] = object_ref
    offset_problems = check_offsets(committed, high)
    storage_problems = (check_storage(probe.observe(object_ref), content)
                        if object_ref else ['no object reference to look up'])
    rows = json.loads(subprocess.run(expand(config['reference_probe'], values) + [binding['session_id']],
                                     cwd=ROOT, env=env, capture_output=True, check=True, timeout=60).stdout)
    reference_problems = check_references(rows, photo_id=photo_id, session_id=binding['session_id'],
                                          object_ref=object_ref or {}, content=content)
    for name, found in (('kafka', event_problems), ('offsets', offset_problems),
                        ('storage', storage_problems), ('references', reference_problems)):
        record['checks'][name] = found or 'ok'
        problems += found


# ------------------------------------------------------------------ the run

def run(config, *, kafka, record_path, log=print):
    sha, dirty = commit_state()
    if config['evidence'] and (dirty or sha == 'unavailable'):
        raise ConfigError('an evidence run needs a clean, identifiable commit')
    if config['identities'] != 'generate':
        raise ConfigError('external identities (Keystone application-credential files, one per role, '
                          'delivered outside GitHub) are added in phase C')
    require_isolation()
    run_id = uuid.uuid4().hex[:12]
    binding = make_binding(run_id)
    correlation_id = f's0219-corr-{run_id}'
    content = synthetic_png(run_id)
    storage = config['storage']
    record = {'issue': 'S02-19', 'kind': 'evidence run' if config['evidence'] else STANDIN_LABEL,
              'run_id': run_id, 'started_at': events.utc_now(), 'commit': sha, 'dirty_tree': dirty,
              'host': {'architecture': platform.machine(), 'python': platform.python_version()},
              'kafka_image': None, 'binding': binding, 'correlation_id': correlation_id,
              'photo_sha256': sha256(content).hexdigest(), 'photo_bytes': len(content),
              'commands': {s['name']: s['command'] for s in config['services']},
              'storage': {'kind': storage['kind'], 'container': storage['container']},
              'checks': {}, 'cleanup': {}, 'problems': []}
    problems = record['problems']
    redact = swift.Redactor()
    say = lambda line: log(redact(line))  # noqa: E731
    cleanup = Cleanup(record['cleanup'], redact)
    run_dir = Path(tempfile.mkdtemp(prefix=f'cirrus-s0219-{run_id}-'))
    cleanup.add('run_dir', lambda: shutil.rmtree(run_dir), lambda: not run_dir.exists())
    processes, uploaded = {}, {'photo_id': None, 'object_ref': None}
    try:
        os.chmod(run_dir, 0o711)   # services traverse to their own folder; nothing here is listable
        new_key = lambda: redact.add(secrets.token_urlsafe(24))  # noqa: E731
        bearer, account = new_key(), swift.new_account()
        identities = swift.make_identities(new_key, account)
        import broker_check
        record['storage']['image'] = swift.image() if storage['kind'] == 'saio' else None
        record['kafka_image'] = broker_check.kafka_image()
        broker_name = broker_check.broker_name()
        cleanup.add('broker', lambda: remove_container(broker_name), lambda: docker_absent(broker_name))
        _, bootstrap = broker_check.start_broker(broker_name)
        say(f'run={run_id} broker={bootstrap} storage={storage["kind"]} kind={record["kind"]}')
        values = {'python': sys.executable, 'root': str(ROOT), 'run_dir': str(run_dir), 'bootstrap': bootstrap,
                  **{f'port_{name}': str(broker_check.free_port()) for name in config.get('ports', [])}}
        if storage['kind'] == 'saio':
            swift_name = swift.container_name()
            cleanup.add('swift', lambda: remove_container(swift_name), lambda: docker_absent(swift_name))
            auth_url, ca_file = swift.start(run_dir, identities, broker_check.free_port(), swift_name)
            say(f'swift={auth_url}')
        else:
            auth_url, ca_file = expand(storage['auth_url'], values), None
        record['storage']['tls'] = auth_url.startswith('https:')
        values['swift_auth_url'] = auth_url
        services = expand(config['services'], values)
        prepared = prepare_services(run_dir, services, service_uids([s['name'] for s in services]),
                                    identities, auth_url, ca_file)
        probe = StorageProbe(auth_url, identities, ca_file, redact)
        broker_check.wait_for_broker(kafka, bootstrap)
        broker_check.apply_topics(kafka, kafka.admin.AdminClient({'bootstrap.servers': bootstrap,
                                                                  **broker_check.QUIET}))
        reader = s14.ConfluentBroker(kafka, bootstrap)
        used = s14.used_topics(reader)
        if used:
            raise ConfigError('; '.join(used))
        references = prepared['uploader']['home'] / 'references.jsonl'
        env = {'PATH': os.environ.get('PATH', ''), 'PYTHONDONTWRITEBYTECODE': '1',
               'KAFKA_BOOTSTRAP_SERVERS': bootstrap, 'CIRRUS_CHECKPOINT_BINDING': json.dumps(binding),
               # What the #135 reader interface also takes: the account and its HTTPS storage URL.
               'CIRRUS_SWIFT_PROJECT_ID': account, 'CIRRUS_SWIFT_STORAGE_URL': f'{auth_url}/v1/AUTH_{account}',
               'CIRRUS_SWIFT_CA_FILE': '',
               # Stand-ins only: the uploader's reference rows (read back by the runner's probe),
               # and the bearer's hash, which the uploader checks; never the value.
               'CIRRUS_STANDIN_REFERENCES': str(references),
               'CIRRUS_CHECKPOINT_BEARER_SHA256': sha256(bearer.encode()).hexdigest()}
        for service in services:
            mine = prepared[service['name']]
            process = start_service(service, {**env, **mine['env'], **service.get('env', {})}, run_dir,
                                    mine['uid'], redact)
            processes[service['name']] = process
            cleanup.add(f'stop_{service["name"]}', lambda process=process: stop_service(process))
            if service.get('ready_url') and not http_ready(service['ready_url'], time.monotonic() + READY_SECONDS):
                raise RuntimeError(f'{service["name"]} was not ready within {READY_SECONDS} s')
            say(f'started {service["name"]} as UID {mine["uid"]}')
        isolation = check_isolation(prepared, {name: p.pid for name, p in processes.items()}, run_dir)
        record['checks']['isolation'] = isolation or 'ok'
        problems += isolation
        if isolation:
            raise RuntimeError('service isolation failed')
        # The uploader reads its write back to confirm it (S02-14), so it is a reader too.
        swift.ensure_container(probe.owner, storage['container'],
                               readers=[identities['reader']['user'], identities['uploader']['user']],
                               writers=[identities['uploader']['user']])

        def remove_object():
            if uploaded['object_ref']:
                if not probe.delete(uploaded['object_ref']):
                    raise RuntimeError('the storage object could not be deleted')
                return True
            # No reference: nothing was announced. Throwaway storage goes with its container.
            return 'not needed' if uploaded['photo_id'] is None or storage['kind'] in ('standin', 'saio') else False
        cleanup.add('storage_object', remove_object)
        if config.get('reference_cleanup'):
            command = expand(config['reference_cleanup'], values) + [binding['session_id']]
            cleanup.add('reference_rows', lambda: subprocess.run(command, cwd=ROOT, env=env, capture_output=True,
                                                                 timeout=60).returncode == 0)
        uploader = next(s for s in services if s['name'] == 'uploader')
        collect_evidence(record, kafka, bootstrap, reader, uploader, probe, bearer, config, values, env,
                         binding, correlation_id, content, run_id, uploaded)
    except Exception as error:   # any failure is recorded; cleanup still runs below
        problems.append(f'run stopped: {describe(error, redact)}')
    finally:
        if problems:
            for name in processes:
                try:
                    say(f'--- {name} log (tail, redacted)\n{log_tail(run_dir / f"{name}.log", redact)}')
                except OSError:
                    pass
        problems += cleanup.run()
        finish(record, record_path, redact)
    return record


def finish(record, record_path, redact):
    record['finished_at'] = events.utc_now()
    record['problems'] = [redact(problem) for problem in record['problems']]
    record['status'] = 'FAIL' if record['problems'] else 'PASS'
    text = json.dumps(record, indent=1, sort_keys=True) + '\n'
    if redact.leaks(text):   # a last guard: the record never carries a run secret
        record['problems'].append('the record held a run secret; it was redacted')
        record['status'] = 'FAIL'
        text = redact(json.dumps(record, indent=1, sort_keys=True)) + '\n'
    record_path.parent.mkdir(parents=True, exist_ok=True)
    record_path.write_text(text, encoding='utf-8')
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--config', type=Path, default=ROOT / 'tests/integration/checkpoint1.standins.json')
    parser.add_argument('--record', type=Path, help='where to write the JSON record '
                        '(default .local/s02-19/checkpoint1-<run>.json)')
    args = parser.parse_args(argv)
    try:
        import confluent_kafka as kafka
        import confluent_kafka.admin  # noqa: F401
    except ImportError:
        raise SystemExit('FAIL: confluent-kafka is not installed; run: python3 -m pip install '
                         '--require-hashes -r tests/contracts/requirements.lock -r tests/kafka/requirements.lock')
    try:
        config = load_config(args.config)
    except (ConfigError, OSError, ValueError) as error:
        raise SystemExit(f'FAIL: configuration: {error}')
    record_path = args.record or ROOT / '.local/s02-19' / f'checkpoint1-{time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())}.json'
    try:
        record = run(config, kafka=kafka, record_path=record_path)
    except ConfigError as error:
        raise SystemExit(f'FAIL: {error}')
    for problem in record['problems']:
        print(f'FAIL: {problem}', file=sys.stderr)
    print(f'checkpoint1: {record["status"]} ({record["kind"]}); record in {record_path}')
    return 0 if record['status'] == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
