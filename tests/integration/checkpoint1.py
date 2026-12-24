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
   process environment. The reference probe and cleanup commands run under a UID of their own
   too, never as root. One synthetic photo is sent to POST /sessions/{session_id}/photos (S01-08 contract)
   with a run-unique session.
   As root, the runner itself runs only trusted code: PATH is reset to the system folders
   (docker, openssl and git must be root-owned there), the interpreter and every loaded module
   must belong to root or the checkout's owner and be writable by no one else, and git runs as
   the checkout's owner.
4. The run's evidence is checked: the object is in private storage with the uploaded bytes
   and refuses anonymous reads; the reference store holds the object reference and not the
   bytes; exactly one contract-valid photo.stored and one recognition.completed carry the
   upload's correlation ID and binding; the DLQ is empty; the worker's group has committed
   photo.stored to the end.
5. Cleanup always runs. Every resource is registered for removal as soon as it is acquired
   (containers under a name chosen before they start), and each step runs and is verified
   on its own: a step that raises or leaves its resource behind is FAILED and fails the run,
   and the remaining steps still run. A service is stopped through its process group and then
   every process still running under its UID is killed, so a child that left the group cannot
   outlive the run; the run fails if any process of a run UID remains.
6. A sanitized JSON record (no identities, no image bytes) is written for the #37 acceptance
   record. Every string in it (and the log tails and messages printed) passes through a
   redactor holding every key and token of the run; exception messages never include
   command arguments, and no secret may appear in a command line. A record that held a secret
   fails; if one would survive redaction, only a bare failure is written. The file is
   owner-only (0600), belongs to the checkout's owner and is never written through a link.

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
import re
import grp
import pwd
import secrets
import signal
import shutil
import stat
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
import checkpoint1_postgres as pg  # noqa: E402
import checkpoint1_devstack as devstack  # noqa: E402
import broker_check  # noqa: E402  (loaded before harden_root checks every loaded module)

PHOTO, RESULT = s14.PHOTO, s14.RESULT
DLQ = events.topic_entry(PHOTO)['dlq']
DLQ_FAILURE_CODES = {'malformed', 'schema_invalid', 'unsupported_version', 'dependency_unavailable',
                     'retry_exhausted'}   # contracts/kafka/v1/delivery.failed.schema.json
GROUP = s14.GROUP
STANDIN_LABEL = 'stand-in rehearsal: NOT S02-19 evidence'
REHEARSAL_LABEL = 'SAIO rehearsal with the real services: NOT S02-19 evidence'
DEVSTACK_TRIAL_LABEL = 'DevStack trial run: NOT S02-19 evidence'
COMPLETION_SECONDS = 120
READY_SECONDS = 60
STOP_SECONDS = 10
CONFIG_KEYS = {'evidence', 'description', 'ports', 'identities', 'services', 'storage',
               'reference_probe', 'reference_cleanup', 'photo', 'database', 'teacher', 'keystone_validator'}
# The run's synthetic module (make_binding). In a DevStack run the "teacher" block maps it to the
# literal teacher role, held through the synthetic teacher group on the CIRRUS project (#37).
MODULE_ID = 'synthetic-module'
FACTORY = re.compile(r'^[A-Za-z_][A-Za-z0-9_.]{0,120}:[A-Za-z_][A-Za-z0-9_]{0,60}$')
# The validator factory the uploader must use in phase C (#168; #169 replaces it).
FACTORY_NAME = 'services.auth.keystone:live_attendance_validator'
# What the runner itself gives the uploader in a DevStack run; a config may not set these.
RUNNER_OWNED_ENV = ('CIRRUS_ATTENDANCE_AUTH_FACTORY', 'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE',
                    'CIRRUS_KEYSTONE_CA_FILE', 'CIRRUS_KEYSTONE_SERVICE_PROJECT_ID',
                    'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE')
# standin: the TEST STAND-IN object store (a configured service); saio: the pinned Swift
# all-in-one container, started and removed by the runner; devstack: the real DevStack Swift
# behind Keystone, with application credentials delivered outside GitHub (phase C, the only kind
# an evidence run accepts).
STORAGE_KINDS = {'standin', 'saio', 'devstack'}
ROLE_NAME = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
# Rehearsal-only settings an evidence (DevStack) run refuses in any service environment.
REHEARSAL_ONLY = ('CIRRUS_SAIO_REHEARSAL', 'checkpoint1_identity', 'REPLACE_WITH')
# The storage identity each service gets. "users" is the stand-in object store's user table:
# it is the auth server, as the pinned Swift container's own configuration is.
SERVICE_IDENTITIES = {'uploader': 'uploader', 'worker': 'reader'}
IDENTITY_KINDS = {'uploader', 'reader', 'users'}
# Each service runs under UID = GID = UID_BASE + random offset + index; no account has these.
UID_BASE, UID_SPAN = 2_000_000_000, 100_000_000
# The reference probe and cleanup commands run under their own UID too, never as root; the
# stand-in uploader shares its reference rows with that UID only, through REFERENCE_STORE.
REFERENCE_PROBE, REFERENCE_STORE = 'reference_probe', 'reference-store'
# A service's read-only copy of a folder of non-secret files (the model cache), by variable name.
PRIVATE_COPY_NAME = re.compile(r'^CIRRUS_[A-Z0-9_]{1,60}$')
PRIVATE_COPY_LIMIT = 256 * 1024 * 1024
# Root runs programs only from these folders, whatever PATH the caller had.
SAFE_PATH = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'
ROOT_PROGRAMS = ('docker', 'openssl', 'git', 'prlimit')
# Per-service process limit (threads count: librdkafka starts several per client).
SERVICE_NPROC = 512
# Shared scratch folders a service UID can write to; swept for its leftovers at cleanup.
SCRATCH_DIRS = ('/tmp', '/var/tmp', '/dev/shm')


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
        for reserved in (REFERENCE_PROBE, REFERENCE_STORE):
            if reserved in names:
                problems.append(f'"{reserved}" is reserved for the runner')
        if len(set(names)) != len(names) or not all(isinstance(n, str) and swift.NAME.fullmatch(n) for n in names):
            problems.append('service names must be distinct plain names')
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
    if 'database' in config and config['database'] != {'kind': 'postgres'}:
        problems.append('"database" must be {"kind": "postgres"} (the pinned throwaway PostgreSQL)')
    for service in (s for s in services or [] if isinstance(s, dict)):
        copies = service.get('private_copy', {})
        if not isinstance(copies, dict) or not all(
                isinstance(k, str) and PRIVATE_COPY_NAME.fullmatch(k) and isinstance(v, str) and v
                for k, v in copies.items()):
            problems.append(f'{service.get("name")}: private_copy maps CIRRUS_* variable names to folders')
    if config.get('identities') not in ('generate', 'external'):
        problems.append('"identities" must be "generate" (stand-ins) or "external"')
    if (storage.get('kind') == 'devstack') != (config.get('identities') == 'external'):
        problems.append('devstack storage takes external identities (delivered credentials), and only it does')
    if storage.get('kind') == 'devstack':
        roles = storage.get('roles')
        if not isinstance(roles, dict) or set(roles) != set(devstack.ROLES) or not all(
                isinstance(v, str) and ROLE_NAME.fullmatch(v) for v in roles.values()):
            problems.append('devstack storage needs "roles": the Keystone role of uploader, reader and cleanup')
        if storage.get('enforcement') not in devstack.ENFORCEMENT:
            problems.append('devstack storage needs "enforcement": "access_rules" or "acl" (how Swift limits each credential)')
        elif config.get('evidence') is True and storage['enforcement'] != 'access_rules':
            problems.append('an evidence run needs "enforcement": "access_rules" (container ACLs alone cannot refuse '
                            'the uploader DELETE or the cleanup PUT)')
        for service in (s for s in services or [] if isinstance(s, dict)):
            text = json.dumps(service.get('env', {}))
            found = [marker for marker in REHEARSAL_ONLY if marker in text]
            if found:
                problems.append(f'{service.get("name")}: rehearsal-only setting in a DevStack run ({", ".join(found)})')
            owned = sorted(set(service.get('env', {})) & set(RUNNER_OWNED_ENV)) \
                if isinstance(service.get('env'), dict) else []
            if owned:
                problems.append(f'{service.get("name")}: the runner sets {", ".join(owned)} in a DevStack run')
        problems += devstack_identity_problems(config)
    elif 'teacher' in config or 'keystone_validator' in config:
        problems.append('"teacher" and "keystone_validator" belong to a DevStack run only')
    if config.get('evidence') is True:
        standins = [s['name'] for s in services or [] if isinstance(s, dict) and s.get('standin')]
        if standins or config.get('identities') == 'generate' or storage.get('kind') in ('standin', 'saio'):
            problems.append(f'an evidence run cannot use stand-ins ({", ".join(standins) or "storage"})')
    if problems:
        raise ConfigError('; '.join(problems))
    return config


def devstack_identity_problems(config):
    """The reviewed module scope and the uploader's Keystone validator in a DevStack config."""
    problems = []
    teacher, validator = config.get('teacher'), config.get('keystone_validator')
    if 'REPLACE_WITH' in json.dumps([teacher, validator]):
        return ['"teacher" and "keystone_validator" still hold REPLACE_WITH placeholders']
    if not isinstance(teacher, dict) or set(teacher) != {'module_id', 'role'} \
            or teacher.get('module_id') != MODULE_ID \
            or teacher.get('role') != 'teacher':
        problems.append(f'"teacher" must be {{"module_id": "{MODULE_ID}", "role": "teacher"}}')
    if not isinstance(validator, dict) or set(validator) != {'factory', 'service_project_id'} \
            or not (isinstance(validator.get('factory'), str) and FACTORY.fullmatch(validator['factory'])) \
            or not (isinstance(validator.get('service_project_id'), str)
                    and devstack.PROJECT.fullmatch(validator['service_project_id'])):
        problems.append('"keystone_validator" must be {"factory": "<module>:<function>", "service_project_id": '
                        '<32 hex: the validation credential\'s project>}')
    elif 'checkpoint1_identity' in validator['factory']:
        problems.append('"keystone_validator": the checkpoint bearer check is for the SAIO rehearsal only')
    elif validator['factory'] != FACTORY_NAME:
        problems.append(f'"keystone_validator" must use {FACTORY_NAME}')
    return problems


def expand(value, values):
    """Placeholders like {python}, {root}, {run_dir}, {bootstrap} and {port_uploader}."""
    if isinstance(value, list):
        return [expand(item, values) for item in value]
    if isinstance(value, dict):
        return {key: expand(item, values) for key, item in value.items()}
    return value.format(**values) if isinstance(value, str) else value


def make_binding(run_id):
    """A run-unique synthetic binding; IDs match the common contract's Id pattern."""
    return {'session_id': f's0219-{run_id}', 'module_id': MODULE_ID,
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


def dlq_failure_code(value):
    """The delivery.failed failure_code if it is one of the contract's codes, else 'unreadable'."""
    try:
        code = json.loads(value)['payload']['failure_code']
    except (ValueError, TypeError, KeyError):
        return 'unreadable'
    return code if code in DLQ_FAILURE_CODES else 'unreadable'


def check_events(stored, results, dlq, *, photo_id, correlation_id, binding, content, container=None):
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
    if container is not None and payload['object_ref'].get('container') != container:
        # Not returned: the runner never reads or deletes outside the configured container.
        return None, problems + ['photo.stored names an object outside the configured container']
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

    def __init__(self, auth_url=None, identities=None, cafile=None, redactor=None, *, reader=None, owner=None):
        # Rehearsals: TempAuth identities against auth_url. DevStack: ready Keystone clients.
        self.reader = reader or swift.SwiftClient(auth_url, identities['reader'], cafile=cafile, redactor=redactor)
        self.owner = owner or swift.SwiftClient(auth_url, identities['cleanup'], cafile=cafile, redactor=redactor)

    def observe(self, ref):
        status, headers, _ = self.reader.request('HEAD', ref['container'], ref['object_id'])
        if status != 200:
            return {'exists': False}
        _, _, body = self.reader.request('GET', ref['container'], ref['object_id'])
        anonymous, _, _ = self.reader.request('GET', ref['container'], ref['object_id'], anonymous=True)
        etag = {key.lower(): value for key, value in headers.items()}.get('etag', '').strip('"')
        return {'exists': True, 'etag': etag, 'reader_bytes': body, 'anonymous_status': anonymous}

    def delete(self, ref, *, container, etag):
        """Delete the run's own object only: it must be in the configured `container` and still
        hold the run's bytes (`etag`, the MD5 of the run-unique synthetic photo). Names are
        immutable (create-only uploads), so the HEAD then DELETE pair cannot hit another
        object. Returns True once the object is gone."""
        if ref.get('container') != container:
            raise RuntimeError('refused to delete an object outside the configured container')
        status, headers, _ = self.owner.request('HEAD', ref['container'], ref['object_id'])
        if status == 404:
            return True
        found = {key.lower(): value for key, value in headers.items()}.get('etag', '').strip('"')
        if status != 200 or found != etag:
            raise RuntimeError('refused to delete an object that does not hold this run\'s photo')
        status, _, _ = self.owner.request('DELETE', ref['container'], ref['object_id'])
        if status not in (204, 404):
            return False
        return self.owner.request('HEAD', ref['container'], ref['object_id'])[0] == 404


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


LOG_MARGIN = 4096   # longer than any secret in any encoding


def log_tail(path, redact, size=2000):
    """The last `size` characters of a service log, redacted before it is cut: the window read
    is LOG_MARGIN larger, and unless it starts the file, everything up to the first line break
    after that margin is dropped, so a secret cut by the window is never shown in part."""
    with open(path, 'rb') as handle:
        handle.seek(0, os.SEEK_END)
        start = max(0, handle.tell() - size - LOG_MARGIN)
        handle.seek(start)
        window = handle.read()
    if start:
        cut = window.find(b'\n', LOG_MARGIN)
        window = window[cut + 1:] if cut >= 0 else b''
    return redact(window.decode('utf-8', 'replace'))[-size:]


# ------------------------------------------------------------------ isolation

def repository_owner():
    """(uid, gid) of the account that invoked the runner through sudo (SUDO_UID/SUDO_GID),
    or root's. The checkout must belong to this account or to root (require_isolation)."""
    uid, gid = os.environ.get('SUDO_UID', ''), os.environ.get('SUDO_GID', '')
    if uid.isdigit():
        return int(uid), int(gid) if gid.isdigit() else int(uid)
    return 0, 0


def as_owner():
    """subprocess arguments that run a command as the invoking account rather than root."""
    uid, gid = repository_owner()
    if os.geteuid() != 0 or uid == 0:
        return {}
    return {'user': uid, 'group': gid, 'extra_groups': []}


def untrusted(path, owners):
    """Why root must not run or load `path`, or None. The path (as given and resolved) and every
    folder above it must belong to one of `owners` and be writable by no one else; a sticky
    folder such as /tmp may be world-writable, since others cannot replace what is in it."""
    for candidate in dict.fromkeys((Path(os.path.abspath(path)), Path(os.path.realpath(path)))):
        for part in (candidate, *candidate.parents):
            info = part.lstat()
            if info.st_uid not in owners:
                return f'{part} belongs to UID {info.st_uid}'
            sticky = stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX
            if info.st_mode & 0o022 and not stat.S_ISLNK(info.st_mode) and not sticky:
                return f'{part} is writable by group or others'
    return None


def harden_root():
    """As root, run only trusted code. PATH becomes SAFE_PATH, so docker, openssl and git are
    root-owned programs and never ones the caller's PATH chose; the interpreter and every module
    already loaded must belong to root or the checkout's owner (who already has sudo)."""
    os.environ['PATH'] = SAFE_PATH
    problems = []
    owners = {0, repository_owner()[0]}
    if ROOT.stat().st_uid not in owners:
        problems.append(f'the checkout belongs to UID {ROOT.stat().st_uid}, not root or the account that ran sudo')
    for program in ROOT_PROGRAMS:
        found = shutil.which(program, path=SAFE_PATH)
        reason = untrusted(found, {0}) if found else 'not found'
        if reason:
            problems.append(f'{program}: {reason}')
    loaded = [sys.executable] + [m.__file__ for m in list(sys.modules.values())
                                 if isinstance(getattr(m, '__file__', None), str) and os.path.exists(m.__file__)]
    for path in dict.fromkeys(loaded):
        reason = untrusted(path, owners)
        if reason:
            problems.append(f'{Path(path).name}: {reason}')
    if problems:
        raise ConfigError('root would run untrusted code: ' + '; '.join(problems[:5]))


def require_isolation():
    """Running each service under its own UID needs root on Linux; root then runs only
    trusted code (harden_root)."""
    if platform.system() != 'Linux' or os.geteuid() != 0:
        raise ConfigError('service isolation runs each service under its own UID, which needs root on Linux; '
                          'run the checkpoint with sudo or in a container')
    harden_root()


def service_uids(names):
    """A run-unique UID (= GID) per service: no account or group has it, and no process runs
    under it (a group with that GID would hand its files to the service)."""
    base = UID_BASE + secrets.randbelow(UID_SPAN - len(names))
    uids = {name: base + index for index, name in enumerate(names)}
    for uid in uids.values():
        for lookup, what in ((pwd.getpwuid, 'an existing account'), (grp.getgrgid, 'an existing group')):
            try:
                lookup(uid)
            except KeyError:
                continue
            raise ConfigError(f'ID {uid} belongs to {what}')
        if uid_processes(uid):
            raise ConfigError(f'processes already run as UID {uid}')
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


def private_copy(source, destination, uid):
    """A read-only copy of a folder of plain files for one service UID. Runs as root, so every
    check is made on what is actually opened: the folder and each file are opened without
    following links, then fstat'd (regular file, one hard link, size), and only the checked
    size is read. At most PRIVATE_COPY_LIMIT bytes. Folder 0500, files 0400."""
    try:
        folder = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as error:
        raise ConfigError(f'{source} must be a folder, not a link: {error.strerror}') from None
    opened = []
    try:
        total = 0
        for name in sorted(os.listdir(folder)):
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
            except OSError:
                raise ConfigError(f'{source} may hold only regular files, not {name}') from None
            info = os.fstat(fd)
            opened.append((name, fd, info.st_size))   # the checked size is the one copied
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ConfigError(f'{source} may hold only regular files, not {name}')
            total += info.st_size
            if total > PRIVATE_COPY_LIMIT:
                break
        if not opened or total > PRIVATE_COPY_LIMIT:
            raise ConfigError(f'{source} is empty or larger than {PRIVATE_COPY_LIMIT} bytes')
        destination.mkdir(mode=0o700)
        for name, fd, size in opened:
            content = _read_exactly(fd, size)
            if len(content) != size:
                raise ConfigError(f'{source}/{name} changed while it was copied')
            _private_file(destination / name, content, uid)
    finally:
        for _name, fd, _size in opened:
            os.close(fd)
        os.close(folder)
    os.chown(destination, uid, uid)
    os.chmod(destination, 0o500)
    return destination


def _read_exactly(fd, size):
    """At most `size` bytes, plus one more if the file grew, so a change is detected."""
    chunks, left = [], size + 1
    while left:
        chunk = os.read(fd, min(left, 1 << 20))
        if not chunk:
            break
        chunks.append(chunk)
        left -= len(chunk)
    return b''.join(chunks)


def prepare_services(run_dir, services, uids, identities, auth_url, ca_file, databases=None, credentials=None,
                     keystone=None):
    """One folder per service (mode 0700, owned by its UID) holding only that service's
    credential and a copy of the CA, its database DSN (from `databases`, by service name) and
    its private copies. `credentials` (DevStack) maps a role to its delivered application
    credential, passed on unchanged; otherwise the run's TempAuth identity is written.
    `keystone` (DevStack) gives the uploader alone its Keystone token validator: the factory,
    the validation credential and the module-to-project map as its own 0400 files, the CA copy
    and the service project (uploader_keystone_env). Returns {name: {uid, home, env}}; the env
    names the files."""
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
            credential = credentials[kind] if credentials else swift.credential(identities[kind], auth_url)
            env['CIRRUS_SWIFT_CREDENTIAL_FILE'] = str(_private_file(home / 'credential.json',
                                                                    json.dumps(credential), uid))
        if (databases or {}).get(name):
            env['CIRRUS_DATABASE_DSN_FILE'] = str(_private_file(home / 'database.dsn', databases[name], uid))
        for variable, source in service.get('private_copy', {}).items():
            env[variable] = str(private_copy(source, home / variable.lower(), uid))
        if keystone and name == 'uploader':
            env.update(uploader_keystone_env(keystone, home, uid, env['CIRRUS_SWIFT_CA_FILE']))
        prepared[name] = {'uid': uid, 'home': home, 'env': env}
    return prepared


def module_scopes(config, project_id):
    """The module-to-project map for the uploader, in the shape of #168's ModuleMapping
    (project_id, required_role): the reviewed "teacher" block applied to the delivered project."""
    return {config['teacher']['module_id']: {'project_id': project_id, 'required_role': config['teacher']['role']}}


def uploader_keystone_env(keystone, home, uid, ca_copy):
    """The settings services.auth.keystone (#168) reads, with the files only the uploader's UID
    can read. The module-to-project map is the reviewed "teacher" block applied to the delivered
    project: the teacher's grant itself is the Keystone role assignment, never this file."""
    credential = _private_file(home / 'keystone-validation.json', json.dumps(keystone['credential']), uid)
    scopes = _private_file(home / 'module-scopes.json', json.dumps(keystone['module_scopes']), uid)
    return {'CIRRUS_ATTENDANCE_AUTH_FACTORY': keystone['factory'],
            'CIRRUS_KEYSTONE_VALIDATION_CREDENTIAL_FILE': str(credential),
            'CIRRUS_KEYSTONE_CA_FILE': ca_copy,
            'CIRRUS_KEYSTONE_SERVICE_PROJECT_ID': keystone['service_project_id'],
            'CIRRUS_ATTENDANCE_MODULE_SCOPES_FILE': str(scopes)}


ISOLATION_PROBE = r'''
import json, socket, stat, sys
seen = {}
for path in json.loads(sys.argv[1]):
    try:
        if path.endswith('.sock'):
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(path)
        else:
            with open(path, 'rb') as handle:
                handle.read(1)
        seen[path] = 'readable'
    except PermissionError:
        seen[path] = 'denied'
    except OSError as error:
        seen[path] = type(error).__name__
print(json.dumps(seen))
'''
# Sockets no service UID may connect to: the Docker daemon would make it root on the host.
PRIVILEGED_SOCKETS = ('/var/run/docker.sock', '/run/docker.sock', '/run/containerd/containerd.sock')


def check_isolation(prepared, pids, run_dir, shared=None):
    """As each service UID, try to read every other service's files and process environment
    and the runner's own files. Everything must be denied; its own credential readable.
    `shared` maps a path to the names that may read it (the reference store); everyone else
    must be denied."""
    problems = []
    runner_files = [str(p) for p in run_dir.rglob('*')
                    if p.is_file() and 'services' not in p.relative_to(run_dir).parts]
    for name, mine in prepared.items():
        others = [str(p) for other, info in prepared.items() if other != name
                  for p in [info['home'], *info['home'].iterdir()]]
        others += [f'/proc/{pid}/environ' for other, pid in pids.items() if other != name]
        others += [str(path) for path, readers in (shared or {}).items() if name not in readers]
        others += [socket for socket in PRIVILEGED_SOCKETS if os.path.exists(socket)]
        own = [value for key, value in mine['env'].items() if key.endswith(('_FILE', '_USERS'))]
        result = subprocess.run([sys.executable, '-I', '-c', ISOLATION_PROBE, json.dumps(others + runner_files + own)],
                                user=mine['uid'], group=mine['uid'], extra_groups=[], capture_output=True,
                                text=True, timeout=30)
        if result.returncode != 0:
            problems.append(f'isolation probe as {name} failed')
            continue
        seen = json.loads(result.stdout)
        for path in others + runner_files:
            if seen.get(path) not in ('denied', 'FileNotFoundError', 'ProcessLookupError', 'ConnectionRefusedError'):
                problems.append(f'{name} can read {Path(path).relative_to(run_dir) if path.startswith(str(run_dir)) else path}')
        for path in own:
            if seen.get(path) != 'readable':
                problems.append(f'{name} cannot read its own {Path(path).name}')
    return problems


# ------------------------------------------------------------------ processes and cleanup

def scratch_leftovers(uids, skip, folders=SCRATCH_DIRS):
    """Entries in the shared scratch folders owned by a run UID (the run folder excepted).
    A matching folder is reported once, not descended into. Links are never followed."""
    found, skip = [], os.path.abspath(skip)
    for folder in folders:
        if not os.path.isdir(folder):
            continue
        for base, folders_here, files in os.walk(folder, followlinks=False):
            keep = []
            for name in folders_here + files:
                path = os.path.join(base, name)
                if path == skip:
                    continue
                try:
                    owner = os.lstat(path).st_uid
                except OSError:
                    continue
                if owner in uids:
                    found.append(path)
                elif name in folders_here:
                    keep.append(name)
            folders_here[:] = keep
    return found


def sweep_scratch(uids, skip, folders=SCRATCH_DIRS):
    """Remove what the run UIDs left in the shared scratch folders. Runs after every process
    of those UIDs is gone; rmtree does not follow links."""
    for path in scratch_leftovers(uids, skip, folders):
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.unlink(path)
    return True

def start_service(service, env, run_dir, uid, redact):
    # Root-only: a service's output may hold its own credentials or tokens.
    log = os.fdopen(os.open(run_dir / f'{service["name"]}.log', os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb')
    # prlimit (root-owned, checked by harden_root) caps the processes and threads of the
    # service's UID before the service starts, so a fork loop cannot exhaust the host.
    limit = [shutil.which('prlimit', path=SAFE_PATH), f'--nproc={SERVICE_NPROC}:{SERVICE_NPROC}', '--']
    try:
        process = subprocess.Popen(limit + guard_argv(service['command'], redact), cwd=ROOT, env=env, stdout=log,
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


def uid_processes(uid):
    """PIDs of live (not zombie) processes with `uid` as any of their real, effective, saved or
    file-system UIDs."""
    found = []
    for entry in os.scandir('/proc'):
        if not entry.name.isdigit():
            continue
        try:
            status = Path(entry.path, 'status').read_text()
        except OSError:   # the process ended meanwhile
            continue
        fields = dict(line.split(':', 1) for line in status.splitlines() if ':' in line)
        if fields.get('State', '').strip().startswith(('Z', 'X')):
            continue
        if str(uid) in fields.get('Uid', '').split():
            found.append(int(entry.name))
    return found


# kill(-1) from a process running as the UID reaches every process of that UID (and no other)
# in one kernel pass, including ones that left the session or keep forking; it skips the caller.
KILL_UID = 'import os, signal\nos.kill(-1, signal.SIGKILL)\n'


def kill_uid(uid):
    """SIGKILL every process of `uid`, wherever it moved. True once none is left."""
    deadline = time.monotonic() + STOP_SECONDS
    while uid_processes(uid):
        if time.monotonic() > deadline:
            return False
        subprocess.run([sys.executable, '-I', '-c', KILL_UID], user=uid, group=uid, extra_groups=[],
                       env={}, capture_output=True, timeout=30)
        time.sleep(0.1)
    return True


def stop_service(process, uid):
    """Ask the service's process group to stop, then kill whatever still runs under its UID
    (a child that started its own session or group included). True once nothing is left."""
    try:
        if _group_alive(process.pid):
            os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(STOP_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        gone = kill_uid(uid)
        try:
            process.wait(STOP_SECONDS)
        except subprocess.TimeoutExpired:
            return False
        return gone
    finally:
        process.log_file.close()


def reference_store(run_dir, writer_uid, reader_uid):
    """services/reference-store: owned by the writer (the stand-in uploader), group the reference
    probe's GID with setgid, mode 2750, so rows the writer makes group-readable reach the probe
    and no other service."""
    store = run_dir / 'services' / REFERENCE_STORE
    store.mkdir(mode=0o700)
    os.chown(store, writer_uid, reader_uid)
    os.chmod(store, 0o2750)
    return store


def run_reference(command, env, uid, redact):
    """A reference probe or cleanup command, under the probe's own UID with no other groups."""
    return subprocess.run(guard_argv(command, redact), cwd=ROOT, env=env, capture_output=True, timeout=60,
                          user=uid, group=uid, extra_groups=[], umask=0o077)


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
    """Git reads the checkout's own configuration (hooks, fsmonitor, filters), so it runs as the
    checkout's owner, never as root."""
    owner = as_owner()
    try:
        home = pwd.getpwuid(owner['user']).pw_dir if owner else os.environ.get('HOME', '/nonexistent')
    except KeyError:
        home = '/nonexistent'
    git = {'cwd': ROOT, 'capture_output': True, 'text': True, 'check': True, 'timeout': 60,
           'env': {'PATH': os.environ.get('PATH', SAFE_PATH), 'HOME': home}, **owner}
    try:
        sha = subprocess.run(['git', 'rev-parse', 'HEAD'], **git).stdout.strip()
        dirty = bool(subprocess.run(['git', 'status', '--porcelain'], **git).stdout.strip())
        return sha, dirty
    except (OSError, subprocess.SubprocessError):
        return 'unavailable', True


def collect_evidence(record, kafka, bootstrap, reader, uploader, probe, bearer, config, values, env,
                     binding, correlation_id, content, run_id, uploaded, reference_uid, redact):
    """Upload once, wait for the worker, then check every source. `uploaded` receives the
    photo ID and the object reference named by photo.stored as soon as each is known, so the
    registered cleanup can remove the object. The reference probe runs as `reference_uid`."""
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
    # The job outcome only (completed/incomplete/failed); a result never carries identities.
    record['recognition_outcomes'] = [json.loads(value).get('payload', {}).get('outcome') for _, value in results]
    # Why the worker rejected a photo: the contract failure code only, never a message or data.
    record['dlq_failure_codes'] = [dlq_failure_code(value) for _, value in dlq]
    object_ref, event_problems = check_events(stored, results, dlq, photo_id=photo_id,
                                              correlation_id=correlation_id, binding=binding, content=content,
                                              container=config['storage']['container'])
    record['object_ref'] = uploaded['object_ref'] = object_ref
    offset_problems = check_offsets(committed, high)
    storage_problems = (check_storage(probe.observe(object_ref), content)
                        if object_ref else ['no object reference to look up'])
    command = expand(config['reference_probe'], values) + [binding['session_id']]
    answer = run_reference(command, env, reference_uid, redact)
    if answer.returncode != 0:
        raise subprocess.CalledProcessError(answer.returncode, command)
    rows = json.loads(answer.stdout)
    reference_problems = check_references(rows, photo_id=photo_id, session_id=binding['session_id'],
                                          object_ref=object_ref or {}, content=content)
    for name, found in (('kafka', event_problems), ('offsets', offset_problems),
                        ('storage', storage_problems), ('references', reference_problems)):
        record['checks'][name] = found or 'ok'
        problems += found


# ------------------------------------------------------------------ the run

def start_database(run_dir, binding, record, cleanup, new_key, say, teacher=pg.TEACHER):
    """The pinned throwaway PostgreSQL: migrations, least-privilege roles and the run's seeded
    session. Returns the DSN for the uploader and for the reference probe, by service name."""
    name = pg.container_name()
    cleanup.add('database', lambda: remove_container(name), lambda: docker_absent(name))
    keys = {'superuser': new_key(), 'uploader': new_key(), 'reference': new_key()}
    address = pg.start(run_dir, name, broker_check.free_port(), keys['superuser'])
    if not pg.wait_ready(name):
        raise RuntimeError(f'PostgreSQL was not ready within {pg.READY_SECONDS} s')
    migrations = pg.prepare(pg.psql_wrapper(run_dir, name), binding,
                            uploader_key=keys['uploader'],
                            reference_key=keys['reference'], teacher=teacher)
    record['database'] = {'kind': 'postgres', 'image': pg.image(), 'migrations': migrations,
                          'roles': [pg.UPLOADER_ROLE, pg.REFERENCE_ROLE]}
    say(f'database={address} migrations={len(migrations)}')
    return {'uploader': pg.dsn(address, pg.UPLOADER_ROLE, keys['uploader']),
            REFERENCE_PROBE: pg.dsn(address, pg.REFERENCE_ROLE, keys['reference'])}


def devstack_preflight(delivery, config, record, cleanup, run_id, redact, say, *, validator):
    """Points 1-4 of the #148 checklist, before anything starts: plain HTTP refused, both HTTPS
    endpoints verified with the delivered CA only, each role's token checked (project,
    application-credential method, its one role) and the access matrix on throwaway objects.
    Then the teacher's password login (scoped to the module's project, with the module role) and
    the uploader's validation credential (devstack.check_validator).
    Returns (clients by role, the synthetic teacher's token for the upload, the project ID)."""
    results, problems = devstack.check_endpoints(delivery)
    record['preflight'] = results
    if problems:
        record['problems'] += problems
        raise RuntimeError('preflight: the endpoints are not ready')
    roles, container, ca_file = config['storage']['roles'], config['storage']['container'], str(delivery.ca_file)
    clients = {role: swift.KeystoneSwiftClient(delivery.credentials[role], storage_url=delivery.storage_url,
                                               project_id=delivery.project_id, role=roles[role], cafile=ca_file,
                                               redactor=redact)
               for role in devstack.ROLES}
    for client in clients.values():
        client.authenticate()
    results['tokens'] = 'ok'
    names = devstack.preflight_objects(run_id)
    owner = clients['cleanup']

    def remove_probes():
        return all(owner.request('DELETE', container, name)[0] in (204, 404) for name in names)
    cleanup.add('preflight_objects', remove_probes,
                lambda: all(owner.request('HEAD', container, name)[0] == 404 for name in names))
    statuses, controls, gaps, found = devstack.run_matrix(clients, container, run_id,
                                                          config['storage']['enforcement'])
    results.update(enforcement=config['storage']['enforcement'], access_matrix=statuses,
                   controls=controls, known_gaps=gaps)
    if found:
        record['problems'] += found
        raise RuntimeError('preflight: the access matrix failed')
    # The module maps to the delivered project: the uploader authorizes a session's module in
    # the project it is configured with (CIRRUS_ATTENDANCE_PROJECT_ID), so for this checkpoint
    # the teacher's project-scoped role assignment is on that same project.
    try:
        bearer = swift.teacher_token(delivery.credentials['teacher'], project_id=delivery.project_id,
                                     role=config['teacher']['role'], context=swift.tls_context(ca_file),
                                     redactor=redact)
    except swift.SwiftError as error:
        results['teacher'] = 'FAILED'
        record['problems'].append(f'teacher login: {redact(str(error))}')
        raise RuntimeError('preflight: the teacher login failed') from None
    results['teacher'] = 'ok'
    results['validator'], found = devstack.check_validator(delivery, validator,
                                                           config['keystone_validator']['service_project_id'],
                                                           bearer, redact)
    if found:
        record['problems'] += found
        raise RuntimeError('preflight: the validation credential failed')
    say(f'preflight ok: endpoints, tokens, access matrix ({len(gaps)} known gaps), teacher and validator')
    return clients, bearer, delivery.project_id


def run(config, *, kafka, record_path, log=print, credentials_dir=None, validator_dir=None):
    if config['identities'] == 'external' and credentials_dir is None:
        raise ConfigError('a DevStack run needs the delivered credentials folder: --credentials DIR')
    if config['identities'] == 'external' and validator_dir is None:
        raise ConfigError('a DevStack run needs the uploader\'s validation credential folder: --validator DIR')
    require_isolation()
    sha, dirty = commit_state()
    if config['evidence'] and (dirty or sha == 'unavailable'):
        raise ConfigError('an evidence run needs a clean, identifiable commit')
    run_id = uuid.uuid4().hex[:12]
    binding = make_binding(run_id)
    correlation_id = f's0219-corr-{run_id}'
    content = synthetic_png(run_id)
    storage = config['storage']
    standins = any(service.get('standin') for service in config['services'])
    kind = ('evidence run' if config['evidence'] else STANDIN_LABEL if standins
            else DEVSTACK_TRIAL_LABEL if storage['kind'] == 'devstack' else REHEARSAL_LABEL)
    record = {'issue': 'S02-19', 'kind': kind,
              'run_id': run_id, 'started_at': events.utc_now(), 'commit': sha, 'dirty_tree': dirty,
              'host': {'architecture': platform.machine(), 'python': platform.python_version()},
              'kafka_image': None, 'binding': binding, 'correlation_id': correlation_id,
              'photo_sha256': sha256(content).hexdigest(), 'photo_bytes': len(content),
              'commands': {s['name']: s['command'] for s in config['services']},
              'storage': {'kind': storage['kind'], 'container': storage['container']},
              'database': None,
              'identities': config['identities'], 'preflight': None,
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
        delivery = clients = identities = keystone = None
        if storage['kind'] == 'devstack':
            # Read and checked before anything starts; every secret is redacted from then on.
            owner = repository_owner()[0] if os.geteuid() == 0 else os.geteuid()
            delivery = devstack.read_delivery(credentials_dir, owner)
            validator = devstack.read_validator(validator_dir, owner, delivery)
            service_project = config['keystone_validator']['service_project_id']
            # Secrets, the project IDs, the teacher's user ID and the hosts never reach the log
            # or the record.
            for value in (*delivery.secrets(), validator['application_credential_secret'], delivery.project_id,
                          service_project, delivery.credentials['teacher']['user_id'], *delivery.hosts()):
                redact.add(value)
            clients, bearer, account = devstack_preflight(delivery, config, record, cleanup, run_id, redact, say,
                                                          validator=validator)
            keystone = {'factory': config['keystone_validator']['factory'], 'service_project_id': service_project,
                        'credential': validator,
                        'module_scopes': module_scopes(config, delivery.project_id)}
        else:
            bearer, account = new_key(), swift.new_account()
            identities = swift.make_identities(new_key, account)
        record['storage']['image'] = swift.image() if storage['kind'] == 'saio' else None
        record['kafka_image'] = broker_check.kafka_image()
        broker_name = broker_check.broker_name()
        cleanup.add('broker', lambda: remove_container(broker_name), lambda: docker_absent(broker_name))
        _, bootstrap = broker_check.start_broker(broker_name)
        say(f'run={run_id} broker={bootstrap} storage={storage["kind"]} kind={record["kind"]}')
        values = {'python': sys.executable, 'root': str(ROOT), 'run_dir': str(run_dir), 'bootstrap': bootstrap,
                  'swift_account': account, 'container': storage['container'],
                  **{f'port_{name}': str(broker_check.free_port()) for name in config.get('ports', [])}}
        if storage['kind'] == 'saio':
            swift_name = swift.container_name()
            cleanup.add('swift', lambda: remove_container(swift_name), lambda: docker_absent(swift_name))
            auth_url, ca_file = swift.start(run_dir, identities, broker_check.free_port(), swift_name)
            say(f'swift={auth_url}')
        elif delivery:
            auth_url, ca_file = delivery.auth_url, str(delivery.ca_file)
        else:
            auth_url, ca_file = expand(storage['auth_url'], values), None
        record['storage']['tls'] = auth_url.startswith('https:')
        values['swift_auth_url'] = auth_url
        databases = {}
        if config.get('database'):
            teacher = delivery.credentials['teacher']['user_id'] if delivery else pg.TEACHER
            databases = start_database(run_dir, binding, record, cleanup, new_key, say, teacher)
        services = expand(config['services'], values)
        uids = service_uids([s['name'] for s in services] + [REFERENCE_PROBE])
        # Registered before any process starts, so they run after the stop_* steps: first every
        # process of a run UID, then whatever those UIDs left in /tmp, /var/tmp and /dev/shm.
        cleanup.add('scratch_files', lambda: sweep_scratch(set(uids.values()), run_dir),
                    lambda: not scratch_leftovers(set(uids.values()), run_dir))
        cleanup.add('service_processes', lambda: [kill_uid(uid) for uid in uids.values()],
                    lambda: not any(uid_processes(uid) for uid in uids.values()))
        prepared = prepare_services(run_dir, services + [{'name': REFERENCE_PROBE}], uids,
                                    identities, auth_url, ca_file, databases, delivery.credentials if delivery else None,
                                    keystone=keystone)
        store = reference_store(run_dir, uids['uploader'], uids[REFERENCE_PROBE])
        # Checked before any service starts, and again once they run (their environments).
        isolation = check_isolation(prepared, {}, run_dir, shared={store: {'uploader', REFERENCE_PROBE}})
        if isolation:
            record['checks']['isolation'] = isolation
            problems += isolation
            raise RuntimeError('service isolation failed before start')
        probe = (StorageProbe(reader=clients['reader'], owner=clients['cleanup']) if clients
                 else StorageProbe(auth_url, identities, ca_file, redact))
        broker_check.wait_for_broker(kafka, bootstrap)
        broker_check.apply_topics(kafka, kafka.admin.AdminClient({'bootstrap.servers': bootstrap,
                                                                  **broker_check.QUIET}))
        reader = s14.ConfluentBroker(kafka, bootstrap)
        used = s14.used_topics(reader)
        if used:
            raise ConfigError('; '.join(used))
        references = store / 'references.jsonl'
        env = {'PATH': SAFE_PATH, 'PYTHONDONTWRITEBYTECODE': '1',
               'KAFKA_BOOTSTRAP_SERVERS': bootstrap, 'CIRRUS_CHECKPOINT_BINDING': json.dumps(binding),
               # What the #135 reader interface also takes: the account and its HTTPS storage URL.
               'CIRRUS_SWIFT_PROJECT_ID': account,
               'CIRRUS_SWIFT_STORAGE_URL': delivery.storage_url if delivery else f'{auth_url}/v1/AUTH_{account}',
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
            cleanup.add(f'stop_{service["name"]}', lambda process=process, uid=mine['uid']: stop_service(process, uid))
            if service.get('ready_url') and not http_ready(service['ready_url'], time.monotonic() + READY_SECONDS):
                raise RuntimeError(f'{service["name"]} was not ready within {READY_SECONDS} s')
            say(f'started {service["name"]} as UID {mine["uid"]}')
        isolation = check_isolation(prepared, {name: p.pid for name, p in processes.items()}, run_dir,
                                    shared={store: {'uploader', REFERENCE_PROBE}})
        record['checks']['isolation'] = isolation or 'ok'
        problems += isolation
        if isolation:
            raise RuntimeError('service isolation failed')
        # The uploader reads its write back to confirm it (S02-14), so it is a reader too. On
        # DevStack the container comes from Terraform (#36); the preflight already wrote to it.
        if not delivery:
            swift.ensure_container(probe.owner, storage['container'],
                                   readers=[identities['reader']['user'], identities['uploader']['user']],
                                   writers=[identities['uploader']['user']])

        def remove_object():
            if uploaded['object_ref']:
                if not probe.delete(uploaded['object_ref'], container=storage['container'],
                                    etag=md5(content, usedforsecurity=False).hexdigest()):
                    raise RuntimeError('the storage object could not be deleted')
                return True
            # No reference: nothing was announced. Throwaway storage goes with its container.
            return 'not needed' if uploaded['photo_id'] is None or storage['kind'] in ('standin', 'saio') else False
        cleanup.add('storage_object', remove_object)
        probe_env = {**env, **prepared[REFERENCE_PROBE]['env']}
        if config.get('reference_cleanup'):
            command = expand(config['reference_cleanup'], values) + [binding['session_id']]
            cleanup.add('reference_rows', lambda: run_reference(command, probe_env, uids[REFERENCE_PROBE],
                                                                redact).returncode == 0)
        uploader = next(s for s in services if s['name'] == 'uploader')
        collect_evidence(record, kafka, bootstrap, reader, uploader, probe, bearer, config, values, probe_env,
                         binding, correlation_id, content, run_id, uploaded, uids[REFERENCE_PROBE], redact)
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
        finish(record, record_path, redact, owner=repository_owner() if os.geteuid() == 0 else None)
    return record


def scrub(value, redact):
    """Every string in a JSON value (keys included) through the redactor."""
    if isinstance(value, dict):
        return {scrub(key, redact): scrub(item, redact) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub(item, redact) for item in value]
    return redact(value) if isinstance(value, str) else value


def _dirty(text, redact):
    """True if `text` still holds a known secret or a token-shaped value."""
    return redact.leaks(text) or redact(text) != text


def write_private(path, text, owner=None):
    """Written to a new file (mode 0600, never through a link at `path`), then renamed into
    place; `owner` (uid, gid) gets the file and any folder created for it."""
    path = Path(os.path.abspath(path))
    missing = [folder for folder in (path.parent, *path.parent.parents) if not os.path.lexists(folder)]
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix='.checkpoint1-')   # O_EXCL | O_NOFOLLOW, 0600
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            if owner:
                os.fchown(handle.fileno(), *owner)
            handle.write(text)
        os.replace(temporary, path)
    except BaseException:
        os.unlink(temporary)
        raise
    for folder in missing if owner else ():
        os.chown(folder, *owner, follow_symlinks=False)


def finish(record, record_path, redact, owner=None):
    """Every field of the record is redacted, not only the problems. A record that held a secret
    fails; one that still would after redaction is replaced by a bare failure."""
    record['finished_at'] = events.utc_now()
    held = _dirty(json.dumps(record, sort_keys=True), redact)
    cleaned = scrub(record, redact)
    if held:
        cleaned['problems'].append('the record held a run secret; it was redacted')
    cleaned['status'] = 'FAIL' if cleaned['problems'] else 'PASS'
    text = json.dumps(cleaned, indent=1, sort_keys=True) + '\n'
    if _dirty(text, redact):
        cleaned = {'issue': record.get('issue'), 'run_id': record.get('run_id'), 'status': 'FAIL',
                   'finished_at': record['finished_at'],
                   'problems': ['the record could not be cleaned of run secrets; its diagnostics were withheld']}
        text = json.dumps(cleaned, indent=1, sort_keys=True) + '\n'
    write_private(record_path, text, owner)
    record.clear()
    record.update(cleaned)
    return record


def record_folder_problem(record_path):
    """Root writes the record: every existing folder above it must belong to root or the
    invoking account and be writable by no one else (a sticky folder such as /tmp excepted)."""
    folder = Path(os.path.abspath(record_path)).parent
    while not os.path.lexists(folder):
        folder = folder.parent
    return untrusted(folder, {0, repository_owner()[0]})


def guarded(guard):
    """True if the root launcher's import guard is in front of every other finder and the
    interpreter runs isolated and without site processing."""
    return (guard is not None and sys.meta_path and sys.meta_path[0] is guard
            and sys.flags.isolated and sys.flags.no_site)


def main(argv=None, guard=None):
    if os.geteuid() == 0 and not guarded(guard):
        raise SystemExit('FAIL: as root, start the runner through checkpoint1_launch.py with -I -S '
                         '(sudo make checkpoint1 PYTHON=...)')
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--config', type=Path, default=ROOT / 'tests/integration/checkpoint1.standins.json')
    parser.add_argument('--record', type=Path, help='where to write the JSON record '
                        '(default .local/s02-19/checkpoint1-<run>.json)')
    parser.add_argument('--credentials', type=Path, help='DevStack runs: the folder delivered outside '
                        'GitHub (endpoint.json, ca.pem, one application credential per role, teacher.json)')
    parser.add_argument('--validator', type=Path, help='DevStack runs: the folder holding only validator.json, '
                        'the application credential of the uploader\'s Keystone token validator')
    args = parser.parse_args(argv)
    record_path = args.record or ROOT / '.local/s02-19' / f'checkpoint1-{time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())}.json'
    if os.geteuid() == 0 and record_folder_problem(record_path):   # before anything else is loaded
        raise SystemExit(f'FAIL: root will not write the record there: {record_folder_problem(record_path)}')
    try:
        import confluent_kafka as kafka
        import confluent_kafka.admin  # noqa: F401
    except ImportError as error:
        if type(error).__name__ == 'Untrusted':   # refused by the launcher's import guard
            raise SystemExit(f'FAIL: {error}')
        raise SystemExit('FAIL: confluent-kafka is not installed; run: python3 -m pip install '
                         '--require-hashes -r tests/contracts/requirements.lock -r tests/kafka/requirements.lock')
    try:
        config = load_config(args.config)
    except (ConfigError, OSError, ValueError) as error:
        raise SystemExit(f'FAIL: configuration: {error}')
    try:
        record = run(config, kafka=kafka, record_path=record_path, credentials_dir=args.credentials,
                     validator_dir=args.validator)
    except ConfigError as error:
        raise SystemExit(f'FAIL: {error}')
    for problem in record['problems']:
        print(f'FAIL: {problem}', file=sys.stderr)
    print(f'checkpoint1: {record["status"]} ({record["kind"]}); record in {record_path}')
    return 0 if record['status'] == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
