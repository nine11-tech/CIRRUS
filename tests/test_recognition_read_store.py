"""Durability/conflicts on a disposable pinned PostgreSQL; explicit integration opt-in."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import time
import tomllib
import unittest
from uuid import uuid4

from services.recognition.api import APIError
from services.recognition.read_store import PostgresResults
from services.recognition.worker import RecognitionOutput
from test_recognition_worker import photo_event

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.environ.get('CIRRUS_RECOGNITION_POSTGRES_TESTS') == '1', 'disposable Docker PostgreSQL opt-in')
class RecognitionPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        cls.name = 'cirrus-recognition-test-' + uuid4().hex[:10]
        image = tomllib.loads((ROOT / 'infrastructure/versions.toml').read_text())['images']['postgres']['current']
        subprocess.run(['docker', 'run', '-d', '--rm', '--name', cls.name,
                        '--memory', '512m', '--cpus', '1', '-e', 'POSTGRES_HOST_AUTH_METHOD=trust',
                        '-p', '127.0.0.1::5432', image], check=True, capture_output=True)
        cls.addClassCleanup(lambda: subprocess.run(['docker', 'rm', '-f', cls.name], capture_output=True))
        address = json.loads(subprocess.check_output(['docker', 'inspect', cls.name]))[0]
        port = address['NetworkSettings']['Ports']['5432/tcp'][0]['HostPort']
        cls.dsn = f'host=127.0.0.1 port={port} user=postgres dbname=postgres connect_timeout=2'
        for _ in range(60):
            try:
                with psycopg.connect(cls.dsn) as db:
                    db.execute((ROOT / 'database/migrations/recognition/001_results.sql').read_text())
                    db.execute('CREATE ROLE recognition_reader; GRANT USAGE ON SCHEMA recognition TO recognition_reader; '
                               'GRANT SELECT ON recognition.results TO recognition_reader; '
                               'CREATE ROLE recognition_writer; GRANT USAGE ON SCHEMA recognition TO recognition_writer; '
                               'GRANT SELECT, INSERT ON recognition.results TO recognition_writer')
                break
            except psycopg.OperationalError:
                time.sleep(0.25)
        else:
            raise RuntimeError('Disposable PostgreSQL did not become ready')

    def setUp(self):
        import psycopg
        self.connect = lambda: psycopg.connect(self.dsn)
        with self.connect() as db:
            db.execute('TRUNCATE recognition.results')
        self.store = PostgresResults(self.connect)
        self.source = photo_event()
        self.output = RecognitionOutput('incomplete', [{'detection_id': 'face-0', 'assessment': 'unknown', 'candidates': []}])

    def test_restart_idempotency_and_immutable_binding(self):
        self.store.save(self.source, self.output)
        restarted = PostgresResults(self.connect)
        job = restarted.discover('synthetic-session', 'synthetic-photo')
        self.assertEqual(job['status'], 'incomplete')
        self.assertEqual(restarted.get('/results/{result_id}', job['result_id'])['detections'], self.output.detections)
        restarted.save(self.source, self.output)
        forged = deepcopy(self.source)
        forged['payload']['snapshot_id'] = 'different-snapshot'
        with self.assertRaises(APIError):
            restarted.save(forged, self.output)
        self.assertEqual(restarted.discover('synthetic-session', 'synthetic-photo'), job)
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM recognition.results').fetchone()[0], 1)

    def test_malformed_or_sensitive_documents_never_persist(self):
        for output in (RecognitionOutput('failed', []), RecognitionOutput('completed', [{'embedding': [0.1]}]),
                       RecognitionOutput('completed', [{'detection_id': 'd', 'assessment': 'unknown', 'candidates': []}] * 2)):
            with self.subTest(output=output), self.assertRaises(APIError):
                self.store.save(self.source, output)
        self.assertIsNone(self.store.discover('synthetic-session', 'synthetic-photo'))

    def test_reader_role_cannot_write_but_can_fetch_terminal_result(self):
        import psycopg
        self.store.save(self.source, self.output)
        reader = PostgresResults(lambda: psycopg.connect(self.dsn, options='-c role=recognition_reader'))
        self.assertEqual(reader.discover('synthetic-session', 'synthetic-photo')['status'], 'incomplete')
        with self.assertRaises(APIError) as error:
            reader.save(self.source, self.output)
        self.assertEqual(error.exception.status, 503)

    def test_worker_requires_only_select_and_insert(self):
        import psycopg
        writer = PostgresResults(lambda: psycopg.connect(self.dsn, options='-c role=recognition_writer'))
        writer.save(self.source, self.output)
        writer.save(self.source, self.output)
        self.assertEqual(writer.discover('synthetic-session', 'synthetic-photo')['status'], 'incomplete')
        with self.connect() as db:
            db.execute('SET ROLE recognition_writer')
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                db.execute('UPDATE recognition.results SET session_id=session_id')
