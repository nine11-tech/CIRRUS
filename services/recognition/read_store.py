"""Recognition-owned PostgreSQL terminal jobs; no access to another service schema."""
import json
from hashlib import sha256
from .api import APIError, validate_document
from .worker import _stable_id
from scripts.kafka import events


class PostgresResults:
    def __init__(self, connect):
        self.connect = connect

    def healthy(self):
        with self.connect() as db:
            db.execute('SELECT 1').fetchone()

    def get(self, kind, key):
        column = 'job' if kind == '/jobs/{job_id}' else 'result'
        identifier = 'job_id' if column == 'job' else 'result_id'
        with self.connect() as db:
            row = db.execute(f'SELECT {column} FROM recognition.results WHERE {identifier}=%s', (key,)).fetchone()
        return row[0] if row else None

    def discover(self, session, photo):
        with self.connect() as db:
            row = db.execute('SELECT job FROM recognition.results WHERE session_id=%s AND photo_id=%s',
                             (session, photo)).fetchone()
        return row[0] if row else None

    def save(self, source, output):
        payload = source['payload']
        payload_digest = sha256(events.compact(payload)).hexdigest()
        binding = {k: payload[k] for k in ('session_id', 'photo_id', 'snapshot_id', 'roster_version')}
        binding['correlation_id'] = source['correlation_id']
        job_id, result_id = (_stable_id(k, payload['photo_id']) for k in ('job', 'result'))
        result = dict(binding, job_id=job_id, result_id=result_id,
                      outcome=output.outcome, detections=output.detections)
        if output.error_code is not None:
            result['error_code'] = output.error_code
        job = dict(binding, job_id=job_id, result_id=result_id, status=output.outcome)
        validate_document('/jobs/{job_id}', job)
        validate_document('/results/{result_id}', result)
        try:
            with self.connect() as db:
                inserted = db.execute('INSERT INTO recognition.results(photo_id,payload_digest,session_id,job_id,result_id,job,result) '
                           'VALUES (%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb) ON CONFLICT (photo_id) DO NOTHING RETURNING photo_id',
                           (payload['photo_id'], payload_digest, payload['session_id'], job_id, result_id,
                            json.dumps(job), json.dumps(result)))
                was_inserted = inserted.fetchone() is not None
                row = db.execute('SELECT payload_digest,result FROM recognition.results WHERE photo_id=%s',
                                 (payload['photo_id'],)).fetchone()
                if row is None or row[0] != payload_digest:
                    raise APIError(409)
                return was_inserted, row[1]
        except APIError:
            raise
        except Exception:
            raise APIError(503) from None
