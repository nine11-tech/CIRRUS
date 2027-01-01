"""TEST STAND-INS for the S02-19 checkpoint runner. Not the services, not evidence.

    python3 tests/integration/checkpoint1_standins.py objectstore --port N
    python3 tests/integration/checkpoint1_standins.py uploader --port N
    python3 tests/integration/checkpoint1_standins.py worker
    python3 tests/integration/checkpoint1_standins.py references SESSION_ID

They let checkpoint1.py run end to end as separate processes before the real pieces exist:

- objectstore: a Swift-shaped private object store over HTTP: v1 auth, container read and
  write ACLs, an account admin, MD5 ETags, 401 without a token. It stands in for Swift when
  the pinned Swift container is not used (storage kind "standin"). The uploader and worker
  stand-ins talk to either one through the Swift API.
- uploader: POST /sessions/{session_id}/photos per the S01-08 contract (bearer token,
  X-Correlation-ID, Idempotency-Key, multipart "file"). It reuses the S02-14 upload stand-in:
  write, confirm by read-back, then announce photo.stored. The reference row goes to a JSON
  lines file (CIRRUS_STANDIN_REFERENCES) instead of PostgreSQL, in a folder whose group is the
  reference probe's UID alone, so only that probe can read it back. It stands in for
  S02-08/#23 (Hamza).
- worker: a consumer loop around the S02-12 RecognitionWorker and process_message with a
  stub recognizer (no model). It stands in for the runnable worker (S02-12/#30, Anass).
- references: prints the reference rows of a session, as the PostgreSQL probe will.

Each stand-in reads only its own credential file, CIRRUS_SWIFT_CREDENTIAL_FILE (the object store:
the user table in CIRRUS_STANDIN_SWIFT_USERS), and verifies HTTPS against CIRRUS_SWIFT_CA_FILE. The
uploader checks the bearer against CIRRUS_CHECKPOINT_BEARER_SHA256. The broker address comes
only from KAFKA_BOOTSTRAP_SERVERS.
"""
import argparse
from email.parser import BytesParser
from email.policy import HTTP
from hashlib import md5, sha256
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import signal
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent))
import storage_kafka_ai as s14  # noqa: E402
import events  # noqa: E402
import checkpoint1_swift as cswift  # noqa: E402

from infrastructure.swift import local_adapter  # noqa: E402

swift = s14.swift


def _bases(name):
    """The S02-14 upload stand-in catches the errors of the local Swift adapter it imports and
    the S02-12 worker those of infrastructure.swift.local_adapter, so a storage error is both.
    Since S04-03 they are the same module (one copy, so the worker knows the stub's errors);
    a class cannot list one base twice."""
    first, second = getattr(swift, name), getattr(local_adapter, name)
    return (first,) if first is second else (first, second)


class Denied(*_bases('AccessDenied')):
    pass


class NotFound(*_bases('ObjectNotFound')):
    pass


class Conflict(*_bases('ObjectConflict')):
    pass

OBJECT_PATH = re.compile(r'^/v1/AUTH_[A-Za-z0-9_]+/([A-Za-z0-9][A-Za-z0-9._-]{0,127})(?:/([A-Za-z0-9][A-Za-z0-9._-]{0,127}))?$')
UPLOAD_PATH = re.compile(r'^/sessions/([^/]+)/photos$')
RETENTION_SECONDS = 3600


def swift_client():
    return cswift.SwiftClient.from_file(os.environ['CIRRUS_SWIFT_CREDENTIAL_FILE'],
                                        cafile=os.environ.get('CIRRUS_SWIFT_CA_FILE') or None)


def references_file():
    return Path(os.environ['CIRRUS_STANDIN_REFERENCES'])


class Quiet(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, body=b'', headers=None):
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)


# ------------------------------------------------------------------ object store

def objectstore(port):
    """Swift v1 auth (GET /auth/v1.0) and objects under /v1/AUTH_<account>/<container>/<object>.
    The admin creates containers and may do anything; other users read containers whose read
    ACL names them and write or delete objects in containers whose write ACL names them; no
    token is 401. PUT with If-None-Match: * refuses to overwrite (412)."""
    users = json.loads(Path(os.environ['CIRRUS_STANDIN_SWIFT_USERS']).read_text())
    sessions, containers, objects, lock = {}, {}, {}, threading.Lock()

    def acl(value):
        return {name.strip() for name in value.split(',') if name.strip()}

    class Handler(Quiet):
        def handle_one(self):
            if self.path == '/healthz':
                return self.reply(200, b'ok')
            if self.path == '/auth/v1.0':
                user = users.get(self.headers.get('X-Auth-User', ''))
                if not user or not hmac.compare_digest(self.headers.get('X-Auth-Key', ''), user['key']):
                    return self.reply(401)
                issued = 'standin-' + os.urandom(16).hex()
                sessions[issued] = (self.headers['X-Auth-User'], user['admin'])
                account = self.headers['X-Auth-User'].split(':', 1)[0]
                return self.reply(200, headers={'X-Auth-Token': issued, 'X-Storage-Url':
                                                f'http://127.0.0.1:{port}/v1/AUTH_{account}'})
            match = OBJECT_PATH.match(self.path)
            if not match:
                return self.reply(404)
            session = sessions.get(self.headers.get('X-Auth-Token', ''))
            if session is None:
                return self.reply(401)
            user, admin = session
            container, object_id = match.groups()
            with lock:
                if object_id is None:
                    if self.command != 'PUT' or not admin:
                        return self.reply(403)
                    containers[container] = {'read': acl(self.headers.get('X-Container-Read', '')),
                                             'write': acl(self.headers.get('X-Container-Write', ''))}
                    return self.reply(201)
                if container not in containers:
                    return self.reply(404)
                allowed = containers[container]['read' if self.command in ('GET', 'HEAD') else 'write']
                if not admin and user not in allowed:
                    return self.reply(403)
                name = (container, object_id)
                if self.command == 'PUT':
                    content = self.rfile.read(int(self.headers.get('Content-Length', 0)))
                    if self.headers.get('If-None-Match') == '*' and name in objects:
                        return self.reply(412)
                    objects[name] = content
                    return self.reply(201, headers={'ETag': md5(content, usedforsecurity=False).hexdigest()})
                if name not in objects:
                    return self.reply(404)
                if self.command == 'DELETE':
                    del objects[name]
                    return self.reply(204)
                content = objects[name]
                return self.reply(200, content, {'ETag': md5(content, usedforsecurity=False).hexdigest()})

        do_GET = do_HEAD = do_PUT = do_DELETE = handle_one

    serve(port, Handler)


class SwiftObjectStore:
    """The S02-14 storage interface (upload, fetch, resolve) over the Swift API, one client per
    actor. Works against the stand-in object store and the pinned Swift container alike."""

    def __init__(self, clients):
        self.clients = clients

    def _call(self, actor, method, container, object_id, data=None, headers=None):
        status, sent_back, body = self.clients[actor].request(method, container, object_id, data=data,
                                                              headers=headers)
        if status in (401, 403):
            raise Denied('storage denied the request')
        if status == 404:
            raise NotFound('object not found')
        if status == 412:
            raise Conflict('object already exists')
        if status >= 300:
            raise cswift.SwiftError(f'storage returned HTTP {status}')
        etag = {key.lower(): value for key, value in sent_back.items()}.get('etag', '').strip('"')
        return etag, body

    def upload(self, *, container, object_id, content, actor, retention_seconds, readers=()):
        etag, _ = self._call(actor, 'PUT', container, object_id, content,
                             {'If-None-Match': '*', 'X-Delete-After': str(retention_seconds)})
        return swift.ObjectRef(container, object_id, etag, 0)

    def fetch(self, ref, *, actor):
        return self._call(actor, 'GET', ref.container, ref.object_id)[1]

    def resolve(self, object_ref):
        return swift.ObjectRef(object_ref['container'], object_ref['object_id'], object_ref['etag'], 0)


# ------------------------------------------------------------------ uploader

def uploader(port):
    import confluent_kafka as kafka
    bearer_sha256 = os.environ['CIRRUS_CHECKPOINT_BEARER_SHA256']
    binding = json.loads(os.environ['CIRRUS_CHECKPOINT_BINDING'])
    storage = SwiftObjectStore({s14.UPLOADER: swift_client()})
    broker = s14.ConfluentBroker(kafka, os.environ['KAFKA_BOOTSTRAP_SERVERS'])
    references = references_file()
    done, lock = {}, threading.Lock()

    class Handler(Quiet):
        def send_json(self, status, body, correlation_id):
            self.reply(status, json.dumps(body).encode(),
                       {'Content-Type': 'application/json', 'X-Correlation-ID': correlation_id})

        def do_GET(self):
            self.reply(200 if self.path == '/healthz' else 404, b'ok')

        def do_POST(self):
            correlation_id = self.headers.get('X-Correlation-ID', '')
            if not events._valid_id(correlation_id):
                correlation_id = events.new_id()
            match = UPLOAD_PATH.match(self.path)
            if not match:
                return self.send_json(404, {'error': 'not_found'}, correlation_id)
            presented = self.headers.get('Authorization', '').removeprefix('Bearer ')
            if not hmac.compare_digest(sha256(presented.encode()).hexdigest(), bearer_sha256):
                return self.send_json(401, {'error': 'unauthenticated'}, correlation_id)
            if match.group(1) != binding['session_id']:
                return self.send_json(404, {'error': 'session_not_found'}, correlation_id)
            key = self.headers.get('Idempotency-Key', '')
            if not key:
                return self.send_json(400, {'error': 'idempotency_key_required'}, correlation_id)
            body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            message = BytesParser(policy=HTTP).parsebytes(
                f'Content-Type: {self.headers.get("Content-Type", "")}\r\n\r\n'.encode() + body)
            files = [part for part in message.iter_parts()
                     if part.get_param('name', header='content-disposition') == 'file'] \
                if message.is_multipart() else []
            if len(files) != 1 or not files[0].get_payload(decode=True):
                return self.send_json(400, {'error': 'file_required'}, correlation_id)
            content = files[0].get_payload(decode=True)
            with lock:
                if key in done:
                    return self.send_json(*done[key], correlation_id)
                photo_id = 'photo-' + sha256(f'{binding["session_id"]}:{key}'.encode()).hexdigest()[:24]
                outbox = s14.Outbox()
                result = s14.UploadCoordinator(storage, outbox).upload(binding, photo_id, content,
                                                                       correlation_id=correlation_id)
                if result.state != 'stored':
                    return self.send_json(503, {'error': result.failure}, correlation_id)
                # Group-readable: the folder's group is the reference probe's alone (setgid).
                fd = os.open(references, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o640)
                os.fchmod(fd, 0o640)
                with os.fdopen(fd, 'a', encoding='utf-8') as rows:
                    rows.write(json.dumps({'photo_id': photo_id, 'session_id': binding['session_id'],
                                           'container': s14.CONTAINER, 'object_id': photo_id,
                                           'etag': md5(content, usedforsecurity=False).hexdigest(),
                                           'correlation_id': correlation_id}) + '\n')
                if outbox.publish(broker) != 1:
                    return self.send_json(503, {'error': 'event_not_confirmed'}, correlation_id)
                done[key] = (201, {'photo_id': photo_id, 'state': 'stored', 'session_id': binding['session_id'],
                                   'correlation_id': correlation_id})
                return self.send_json(*done[key], correlation_id)

    serve(port, Handler)


# ------------------------------------------------------------------ worker

def worker():
    import confluent_kafka as kafka
    from services.recognition.image_policy import encoded_dimensions
    from services.recognition.worker import RecognitionWorker
    storage = SwiftObjectStore({s14.RECOGNIZER: swift_client()})

    def headers_only(image):
        # Stand-in: the header and size bounds of the real decoder (pure Python, raises
        # InvalidPhoto), without OpenCV, which only the real-services rehearsal installs.
        encoded_dimensions(image)
        return image
    recognizer = RecognitionWorker(storage, lambda _image: 'completed', actor=s14.RECOGNIZER,
                                   decoder=headers_only)
    broker = s14.ConfluentBroker(kafka, os.environ['KAFKA_BOOTSTRAP_SERVERS'], idle_seconds=2)
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    while not stopping.is_set():
        s14.run_worker(broker, recognizer, log=lambda line: print(line, flush=True))
    broker.close()


# ------------------------------------------------------------------ helpers

def references(session_id):
    path = references_file()
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    print(json.dumps([row for row in rows if row['session_id'] == session_id]))


def serve(port, handler):
    server = ThreadingHTTPServer(('127.0.0.1', port), handler)
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    server.serve_forever()
    server.server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='role', required=True)
    sub.add_parser('objectstore').add_argument('--port', type=int, required=True)
    sub.add_parser('uploader').add_argument('--port', type=int, required=True)
    sub.add_parser('worker')
    sub.add_parser('references').add_argument('session_id')
    args = parser.parse_args(argv)
    if args.role == 'objectstore':
        objectstore(args.port)
    elif args.role == 'uploader':
        uploader(args.port)
    elif args.role == 'worker':
        worker()
    else:
        references(args.session_id)


if __name__ == '__main__':
    main()
