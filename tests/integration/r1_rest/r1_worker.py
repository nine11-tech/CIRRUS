"""Synthetic rehearsal only. STAND-IN broker: local HTTP hand-off of photo.stored to the real worker.

Attendance's own photo dispatcher (started by its factory HTTP mode) produces through
r1_identity.HandOffProducer, which POSTs each record here. A 204 reply is the stand-in
delivery acknowledgement. No Kafka, partitions, consumer offsets or lag exist here.
POST /control/hold and /control/release let the walkthrough delay delivery (503 while held),
so the dispatcher keeps the outbox row unpublished and retries, as with a broker outage.
"""
import argparse
import base64
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Lock

import psycopg

from infrastructure.swift.http_adapter import SwiftObjectAdapter
from r1_identity import run_config
from scripts.checks import contracts
from services.recognition.read_store import PostgresResults
from services.recognition.worker import RecognitionOutput, RecognitionWorker, WORKER_ACTOR


def build_worker(config):
    swift = config['swift']
    reader = SwiftObjectAdapter.from_credential_file(
        swift['reader_file'], container=swift['container'], actor=WORKER_ACTOR,
        max_photo_bytes=10 * 1024 * 1024, storage_url=swift['storage_url'],
        project_id=config['project_id'], cafile=swift['ca_file'], allow_tempauth=True,
    )
    spec = contracts.http_spec('recognition')
    response = spec['paths']['/results/{result_id}']['get']['responses']['200']['content']['application/json']
    # STAND-IN inference only. The worker still retrieves, verifies and decodes the synthetic PNG.
    detections = next(e['value']['detections'] for e in response['examples'].values()
                      if e['value']['outcome'] == 'completed')
    # A 64-pixel-wide photo gets what the real worker returns today for two faces (services/recognition/runtime.py).
    unknown = [{'detection_id': f'face-{i}', 'assessment': 'unknown', 'candidates': []} for i in range(2)]
    return RecognitionWorker(reader, lambda frame: RecognitionOutput(
        'completed', unknown if frame.shape[1] == 64 else detections),
                             result_store=PostgresResults(lambda: psycopg.connect(config['worker_dsn'])))


def broker_server(port, worker):
    held, lock, seen = Event(), Lock(), set()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            return

        def reply(self, status):
            self.send_response(status)
            self.send_header('Content-Length', '0')
            self.end_headers()

        def do_POST(self):
            length = int(self.headers.get('Content-Length') or 0)
            body = self.rfile.read(min(length, 1 << 20))
            if self.path in ('/control/hold', '/control/release'):
                (held.set if self.path == '/control/hold' else held.clear)()
                return self.reply(204)
            if self.path != '/deliver':
                return self.reply(404)
            if held.is_set():
                return self.reply(503)
            try:
                record = json.loads(body)
                if record['topic'] != 'photo.stored':
                    return self.reply(400)
                key, value = base64.b64decode(record['key']), base64.b64decode(record['value'])
                event_id = json.loads(value)['event_id']
            except (ValueError, KeyError, TypeError):
                return self.reply(400)
            with lock:  # one consumer, in delivery order
                if event_id not in seen:
                    decision = worker.handle(key, value, partition=0, offset=len(seen))
                    if decision.kind not in ('completed', 'duplicate'):
                        print(f'worker rejected synthetic upload: {decision.failure_code}', flush=True)
                        return self.reply(500)
                    seen.add(event_id)
            self.reply(204)

    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--port', type=int, required=True)
    args = parser.parse_args()
    if (os.environ.get('CIRRUS_ENV'), os.environ.get('CIRRUS_DATA_MODE')) != ('development', 'synthetic'):
        raise RuntimeError('Synthetic development only')
    with broker_server(args.port, build_worker(run_config())) as server:
        try:
            server.serve_forever(poll_interval=0.25)
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
