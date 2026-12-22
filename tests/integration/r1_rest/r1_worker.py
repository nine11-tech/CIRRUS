"""Synthetic rehearsal only. Relay unpublished photo.stored records without broker ACKs."""
import os
import time

import psycopg

from infrastructure.swift.http_adapter import SwiftObjectAdapter
from r1_identity import run_config
from scripts.checks import contracts
from services.attendance import store
from services.recognition.read_store import PostgresResults
from services.recognition.worker import RecognitionOutput, RecognitionWorker, WORKER_ACTOR


def main():
    if (os.environ.get('CIRRUS_ENV'), os.environ.get('CIRRUS_DATA_MODE')) != ('development', 'synthetic'):
        raise RuntimeError('Synthetic development only')
    config = run_config()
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
    worker = RecognitionWorker(reader, lambda frame: RecognitionOutput('completed', detections),
                               result_store=PostgresResults(lambda: psycopg.connect(config['worker_dsn'])))
    connect = store.postgres_connector(config['dsn'])
    seen = set()
    while True:
        for record in store.unpublished(connect):
            if record['event_id'] in seen:
                continue
            decision = worker.handle(record['record_key'], record['value'], partition=0, offset=len(seen))
            if decision.kind != 'completed':
                raise RuntimeError(f'Worker rejected synthetic upload: {decision.failure_code}')
            seen.add(record['event_id'])
        time.sleep(0.25)


if __name__ == '__main__':
    main()
