"""TEST STAND-INS for the S02-19 checkpoint runner. Not the services, not evidence.

    python3 tests/integration/checkpoint1_standins.py objectstore --port N
    python3 tests/integration/checkpoint1_standins.py uploader --port N --objectstore URL
    python3 tests/integration/checkpoint1_standins.py worker --objectstore URL
    python3 tests/integration/checkpoint1_standins.py references SESSION_ID

They let checkpoint1.py run end to end as separate processes before the real pieces exist:

- objectstore: a Swift-shaped private object store over HTTP (PUT/GET/HEAD/DELETE under
  /v1/AUTH_standin/<container>/<object>, MD5 ETags, X-Auth-Token per identity, 401 without
  a token). It stands in for real Swift (S02-02/S02-08, Khalid).
- uploader: POST /sessions/{session_id}/photos per the S01-08 contract (bearer token,
  X-Correlation-ID, Idempotency-Key, multipart "file"). It reuses the S02-14 upload stand-in:
  write, confirm by read-back, then announce photo.stored. The reference row goes to a JSON
  lines file in the run folder instead of PostgreSQL. It stands in for S02-08/#23 (Hamza).
- worker: a consumer loop around the S02-12 RecognitionWorker and process_message with a
  stub recognizer (no model). It stands in for the runnable worker (S02-12/#30, Anass).
- references: prints the reference rows of a session, as the PostgreSQL probe will.

The identities come from the run's owner-only file named by CIRRUS_CHECKPOINT_IDENTITIES. The
broker address comes only from KAFKA_BOOTSTRAP_SERVERS.
"""
import argparse
from email.parser import BytesParser
from email.policy import HTTP
from hashlib import md5, sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import signal
import sys
import threading
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import storage_kafka_ai as s14  # noqa: E402
import events  # noqa: E402

from infrastructure.swift import local_adapter  # noqa: E402

swift = s14.swift


# The S02-14 upload stand-in catches the errors of its own copy of the local Swift adapter and
# the S02-12 worker those of infrastructure.swift.local_adapter, so storage errors are both.
class Denied(swift.AccessDenied, local_adapter.AccessDenied):
    pass


class NotFound(swift.ObjectNotFound, local_adapter.ObjectNotFound):
    pass


class Conflict(swift.ObjectConflict, local_adapter.ObjectConflict):
    pass

OBJECT_PATH = re.compile(r'^/v1/AUTH_standin/([A-Za-z0-9][A-Za-z0-9._-]{0,127})/([A-Za-z0-9][A-Za-z0-9._-]{0,127})$')
UPLOAD_PATH = re.compile(r'^/sessions/([^/]+)/photos$')
RETENTION_SECONDS = 3600


def identities():
    return json.loads(Path(os.environ['CIRRUS_CHECKPOINT_IDENTITIES']).read_text())


def run_dir():
    return Path(os.environ['CIRRUS_RUN_DIR'])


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
    ids = identities()
    roles = {ids['uploader']: {'PUT', 'GET', 'HEAD', 'DELETE'}, ids['worker']: {'GET', 'HEAD'},
             ids['reader']: {'GET', 'HEAD'}}
    objects, lock = {}, threading.Lock()

    class Handler(Quiet):
        def handle_one(self):
            if self.path == '/healthz':
                return self.reply(200, b'ok')
            match = OBJECT_PATH.match(self.path)
            if not match:
                return self.reply(404)
            key = self.headers.get('X-Auth-Token')
            if not key or key not in roles:
                return self.reply(401)
            if self.command not in roles[key]:
                return self.reply(403)
            name = match.groups()
            with lock:
                if self.command == 'PUT':
                    content = self.rfile.read(int(self.headers.get('Content-Length', 0)))
                    if not content:
                        return self.reply(400)
                    if name in objects:
                        return self.reply(409)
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


class HttpObjectStore:
    """The S02-14 storage interface (upload, fetch, resolve) over the stand-in object store."""

    def __init__(self, url, keys):
        self.url, self.keys = url.rstrip('/'), keys

    def _call(self, method, container, object_id, actor, data=None):
        request = urllib.request.Request(f'{self.url}/v1/AUTH_standin/{container}/{object_id}', data=data,
                                         method=method, headers={'X-Auth-Token': self.keys[actor]})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.headers.get('ETag', ''), response.read()
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                raise Denied('stand-in storage denied the request') from None
            if error.code == 404:
                raise NotFound('object not found') from None
            if error.code == 409:
                raise Conflict('object already exists') from None
            raise

    def upload(self, *, container, object_id, content, actor, retention_seconds, readers=()):
        _, etag, _ = self._call('PUT', container, object_id, actor, content)
        return swift.ObjectRef(container, object_id, etag, 0)

    def fetch(self, ref, *, actor):
        return self._call('GET', ref.container, ref.object_id, actor)[2]

    def resolve(self, object_ref):
        return swift.ObjectRef(object_ref['container'], object_ref['object_id'], object_ref['etag'], 0)


# ------------------------------------------------------------------ uploader

def uploader(port, objectstore_url):
    import confluent_kafka as kafka
    ids = identities()
    binding = json.loads(os.environ['CIRRUS_CHECKPOINT_BINDING'])
    storage = HttpObjectStore(objectstore_url, {s14.UPLOADER: ids['uploader']})
    broker = s14.ConfluentBroker(kafka, os.environ['KAFKA_BOOTSTRAP_SERVERS'])
    references = run_dir() / 'references.jsonl'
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
            if self.headers.get('Authorization') != f'Bearer {ids["bearer"]}':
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
                with references.open('a', encoding='utf-8') as rows:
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

def worker(objectstore_url):
    import confluent_kafka as kafka
    from services.recognition.worker import RecognitionWorker
    storage = HttpObjectStore(objectstore_url, {s14.RECOGNIZER: identities()['worker']})
    recognizer = RecognitionWorker(storage, lambda _image: 'completed', actor=s14.RECOGNIZER)
    broker = s14.ConfluentBroker(kafka, os.environ['KAFKA_BOOTSTRAP_SERVERS'], idle_seconds=2)
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    while not stopping.is_set():
        s14.run_worker(broker, recognizer, log=lambda line: print(line, flush=True))
    broker.close()


# ------------------------------------------------------------------ helpers

def references(session_id):
    path = run_dir() / 'references.jsonl'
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
    up = sub.add_parser('uploader')
    up.add_argument('--port', type=int, required=True)
    up.add_argument('--objectstore', required=True)
    sub.add_parser('worker').add_argument('--objectstore', required=True)
    sub.add_parser('references').add_argument('session_id')
    args = parser.parse_args(argv)
    if args.role == 'objectstore':
        objectstore(args.port)
    elif args.role == 'uploader':
        uploader(args.port, args.objectstore)
    elif args.role == 'worker':
        worker(args.objectstore)
    else:
        references(args.session_id)


if __name__ == '__main__':
    main()
