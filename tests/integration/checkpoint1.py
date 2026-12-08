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
3. The configured uploader and worker start as separate processes. Each gets only its own
   storage credential (the uploader its writer, the worker its reader), in an owner-only
   file. One synthetic photo is sent to POST /sessions/{session_id}/photos (S01-08 contract)
   with a run-unique session.
4. The run's evidence is checked: the object is in private storage with the uploaded bytes
   and refuses anonymous reads; the reference store holds the object reference and not the
   bytes; exactly one contract-valid photo.stored and one recognition.completed carry the
   upload's correlation ID and binding; the DLQ is empty; the worker's group has committed
   photo.stored to the end.
5. Cleanup always runs: the synthetic object and reference rows are removed, the services
   stopped, the broker removed and the run folder deleted. A failed step fails the run.
6. A sanitized JSON record (no identities, no image bytes) is written for the #37 acceptance
   record.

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
import secrets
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

    def __init__(self, auth_url, identities, cafile=None):
        self.reader = swift.SwiftClient(auth_url, identities['reader'], cafile=cafile)
        self.owner = swift.SwiftClient(auth_url, identities['cleanup'], cafile=cafile)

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
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(0.5)
    return False


def post_photo(base_url, binding, content, *, bearer, correlation_id, idempotency_key):
    boundary = uuid.uuid4().hex
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="photo.png"\r\n'
            'Content-Type: image/png\r\n\r\n').encode() + content + f'\r\n--{boundary}--\r\n'.encode()
    request = urllib.request.Request(
        f'{base_url.rstrip("/")}/sessions/{binding["session_id"]}/photos', data=body, method='POST',
        headers={'Authorization': f'Bearer {bearer}', 'X-Correlation-ID': correlation_id,
                 'Idempotency-Key': idempotency_key,
                 'Content-Type': f'multipart/form-data; boundary={boundary}'})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read() or b'null')
    except urllib.error.HTTPError as error:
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


def start_service(service, env, run_dir):
    log = open(run_dir / f'{service["name"]}.log', 'wb')
    process = subprocess.Popen(service['command'], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                               start_new_session=True)
    process.log_file = log
    return process


def stop_service(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(STOP_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(STOP_SECONDS)
    process.log_file.close()
    return process.poll() is not None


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
                     binding, correlation_id, content, run_id):
    """Upload once, wait for the worker, then check every source. Returns the object reference
    named by photo.stored (None if there is none), so cleanup can remove the object."""
    problems = record['problems']
    status, body = post_photo(uploader['base_url'], binding, content, bearer=bearer,
                              correlation_id=correlation_id, idempotency_key=f's0219-idem-{run_id}')
    photo_id, upload_problems = check_upload_response(status, body, binding=binding, correlation_id=correlation_id)
    record['checks']['upload'] = upload_problems or 'ok'
    problems += upload_problems
    if photo_id is None:
        return None
    record['photo_id'] = photo_id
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
    record['object_ref'] = object_ref
    offset_problems = check_offsets(committed, high)
    storage_problems = (check_storage(probe.observe(object_ref), content)
                        if object_ref else ['no object reference to look up'])
    rows = json.loads(subprocess.run(expand(config['reference_probe'], values) + [binding['session_id']],
                                     cwd=ROOT, env=env, capture_output=True, check=True).stdout)
    reference_problems = check_references(rows, photo_id=photo_id, session_id=binding['session_id'],
                                          object_ref=object_ref or {}, content=content)
    for name, found in (('kafka', event_problems), ('offsets', offset_problems),
                        ('storage', storage_problems), ('references', reference_problems)):
        record['checks'][name] = found or 'ok'
        problems += found
    return object_ref


# ------------------------------------------------------------------ the run

def run(config, *, kafka, record_path, log=print):
    sha, dirty = commit_state()
    if config['evidence'] and (dirty or sha == 'unavailable'):
        raise ConfigError('an evidence run needs a clean, identifiable commit')
    run_id = uuid.uuid4().hex[:12]
    run_dir = Path(tempfile.mkdtemp(prefix=f'cirrus-s0219-{run_id}-'))
    os.chmod(run_dir, 0o700)
    binding = make_binding(run_id)
    correlation_id = f's0219-corr-{run_id}'
    content = synthetic_png(run_id)
    record = {'issue': 'S02-19', 'kind': 'evidence run' if config['evidence'] else STANDIN_LABEL,
              'run_id': run_id, 'started_at': events.utc_now(), 'commit': sha, 'dirty_tree': dirty,
              'host': {'architecture': platform.machine(), 'python': platform.python_version()},
              'kafka_image': None, 'binding': binding, 'correlation_id': correlation_id,
              'photo_sha256': sha256(content).hexdigest(), 'photo_bytes': len(content),
              'commands': {s['name']: s['command'] for s in config['services']},
              'checks': {}, 'cleanup': {}, 'problems': []}
    if config['identities'] != 'generate':
        shutil.rmtree(run_dir, ignore_errors=True)
        raise ConfigError('external identities (Keystone application-credential files, one per role, '
                          'delivered outside GitHub) are added in phase C')
    new_key = lambda: secrets.token_urlsafe(24)  # noqa: E731
    bearer, account = new_key(), swift.new_account()
    identities = swift.make_identities(new_key, account)
    import broker_check
    storage = config['storage']
    record['storage'] = {'kind': storage['kind'], 'container': storage['container'],
                         'image': swift.image() if storage['kind'] == 'saio' else None}
    record['kafka_image'] = broker_check.kafka_image()
    broker_name, bootstrap = broker_check.start_broker()
    swift_name = None
    log(f'run={run_id} broker={bootstrap} storage={storage["kind"]} kind={record["kind"]}')
    values = {'python': sys.executable, 'root': str(ROOT), 'run_dir': str(run_dir), 'bootstrap': bootstrap,
              **{f'port_{name}': str(broker_check.free_port()) for name in config.get('ports', [])}}
    processes, object_ref, auth_url, probe = {}, None, None, None
    problems = record['problems']
    try:
        if storage['kind'] == 'saio':
            swift_name, auth_url, ca_file = swift.start(run_dir, identities, broker_check.free_port())
            log(f'swift={auth_url}')
        else:
            auth_url, ca_file = expand(storage['auth_url'], values), None
        record['storage']['tls'] = auth_url.startswith('https:')
        values['swift_auth_url'] = auth_url
        files = write_credentials(run_dir, identities, auth_url)
        probe = StorageProbe(auth_url, identities, ca_file)
        broker_check.wait_for_broker(kafka, bootstrap)
        broker_check.apply_topics(kafka, kafka.admin.AdminClient({'bootstrap.servers': bootstrap,
                                                                  **broker_check.QUIET}))
        reader = s14.ConfluentBroker(kafka, bootstrap)
        used = s14.used_topics(reader)
        if used:
            raise ConfigError('; '.join(used))
        env = {'PATH': os.environ.get('PATH', ''), 'HOME': os.environ.get('HOME', str(run_dir)),
               'PYTHONDONTWRITEBYTECODE': '1', 'KAFKA_BOOTSTRAP_SERVERS': bootstrap,
               'CIRRUS_RUN_DIR': str(run_dir), 'CIRRUS_CHECKPOINT_BINDING': json.dumps(binding),
               # What the #135 reader interface also takes: the account, its HTTPS storage URL
               # and the CA to verify it with ('' for the system store).
               'CIRRUS_SWIFT_PROJECT_ID': account, 'CIRRUS_SWIFT_STORAGE_URL': f'{auth_url}/v1/AUTH_{account}',
               'CIRRUS_SWIFT_CA_FILE': str(ca_file or ''),
               # Stand-ins only: the uploader checks the bearer against its hash, never the value.
               'CIRRUS_CHECKPOINT_BEARER_SHA256': sha256(bearer.encode()).hexdigest()}
        services = expand(config['services'], values)
        for service in services:
            processes[service['name']] = start_service(
                service, {**env, **service_credential(service, files), **service.get('env', {})}, run_dir)
            if service.get('ready_url') and not http_ready(service['ready_url'], time.monotonic() + READY_SECONDS):
                raise RuntimeError(f'{service["name"]} was not ready within {READY_SECONDS} s')
            log(f'started {service["name"]}')
        # The uploader reads its write back to confirm it (S02-14), so it is a reader too.
        swift.ensure_container(probe.owner, storage['container'],
                               readers=[identities['reader']['user'], identities['uploader']['user']],
                               writers=[identities['uploader']['user']])
        uploader = next(s for s in services if s['name'] == 'uploader')
        object_ref = collect_evidence(record, kafka, bootstrap, reader, uploader, probe, bearer,
                                      config, values, env, binding, correlation_id, content, run_id)
    except (ConfigError, RuntimeError, OSError, subprocess.CalledProcessError, ValueError) as error:
        problems.append(f'run stopped: {error}')
    finally:
        cleanup = record['cleanup']
        if object_ref and probe:
            try:
                deleted = probe.delete(object_ref)
            except OSError:
                deleted = False
            cleanup['storage_object'] = 'ok' if deleted else 'FAILED'
        if config.get('reference_cleanup'):
            result = subprocess.run(expand(config['reference_cleanup'], values) + [binding['session_id']],
                                    cwd=ROOT, capture_output=True)
            cleanup['reference_rows'] = 'ok' if result.returncode == 0 else 'FAILED'
        for name, process in reversed(list(processes.items())):
            cleanup[f'stop_{name}'] = 'ok' if stop_service(process) else 'FAILED'
        if problems:
            for name in processes:
                tail = (run_dir / f'{name}.log').read_bytes()[-2000:].decode('utf-8', 'replace')
                log(f'--- {name} log (tail)\n{tail}')
        if swift_name:
            swift.stop(swift_name)
            cleanup['swift'] = 'ok' if not swift.running(swift_name) else 'FAILED'
        broker_check.stop_broker(broker_name)
        cleanup['broker'] = 'ok' if not broker_running(broker_name) else 'FAILED'
        shutil.rmtree(run_dir, ignore_errors=True)
        cleanup['run_dir'] = 'ok' if not run_dir.exists() else 'FAILED'
        problems += [f'cleanup {step} failed' for step, state in cleanup.items() if state != 'ok']
    return finish(record, record_path)


def write_credentials(run_dir, identities, auth_url):
    """One owner-only file per storage identity, plus the stand-in object store's user table."""
    folder = run_dir / 'credentials'
    folder.mkdir(mode=0o700)
    files = {}
    for kind, content in ({role: swift.credential(identity, auth_url) for role, identity in identities.items()}
                          | {'users': {i['user']: {'key': i['key'], 'admin': role == swift.ADMIN_ROLE}
                                       for role, i in identities.items()}}).items():
        path = folder / f'{kind}.json'
        path.touch(mode=0o600)
        path.write_text(json.dumps(content))
        files[kind] = path
    return files


def service_credential(service, files):
    """The environment naming the one credential file a service may read."""
    kind = service.get('swift_identity')
    if kind is None:
        return {}
    name = 'CIRRUS_STANDIN_SWIFT_USERS' if kind == 'users' else 'CIRRUS_SWIFT_CREDENTIAL_FILE'
    return {name: str(files[kind])}


def broker_running(name):
    result = subprocess.run(['docker', 'ps', '-q', '--filter', f'name=^{name}$'], capture_output=True, text=True)
    return bool(result.stdout.strip())


def finish(record, record_path):
    record['finished_at'] = events.utc_now()
    record['status'] = 'FAIL' if record['problems'] else 'PASS'
    record_path.parent.mkdir(parents=True, exist_ok=True)
    record_path.write_text(json.dumps(record, indent=1, sort_keys=True) + '\n', encoding='utf-8')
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
